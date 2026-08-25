"""Map Okdesk cabinet fields → TaskManager draft values."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# Okdesk priority code → TaskManager priority (0 critical … 10 calm)
PRIORITY_MAP = {
    "low": 10,
    "normal": 5,
    "high": 2,
    "critical": 0,
}

SOURCE_LINK_NAME = "Okdesk"


def normalize_base_url(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        raise ValueError("Укажите URL")
    if "://" not in text:
        text = "https://" + text
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Некорректный URL")
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def map_priority(raw: Any) -> int:
    if isinstance(raw, dict):
        raw = raw.get("code") or raw.get("name") or raw.get("id")
    try:
        code = str(raw or "").strip().lower()
    except Exception:
        logger.warning("Unknown Okdesk priority %r — using 5", raw)
        return 5
    if not code:
        logger.warning("Unknown Okdesk priority %r — using 5", raw)
        return 5
    if code in PRIORITY_MAP:
        return PRIORITY_MAP[code]
    logger.warning("Unmapped Okdesk priority %s — using 5", code)
    return 5


def issue_link(base_url: str, issue_id: str | int) -> tuple[str, str]:
    return SOURCE_LINK_NAME, f"{base_url.rstrip('/')}/issues/{issue_id}"


def description_from_issue(issue: dict[str, Any]) -> str:
    title = str(issue.get("title") or issue.get("subject") or "").strip()
    body = str(issue.get("description") or issue.get("body") or "").strip()
    if title and body:
        return f"{title}\n\n{body}"
    return title or body


def status_id_and_label(issue: dict[str, Any]) -> tuple[str, str]:
    status = issue.get("status")
    if isinstance(status, dict):
        sid = str(status.get("code") or status.get("id") or "").strip()
        label = str(status.get("name") or sid).strip()
        return sid, label
    if status is None:
        return "", ""
    text = str(status).strip()
    return text, text


def default_selected_for_statuses(
    rows: list[dict[str, Any]],
) -> dict[str, bool]:
    """If any row has a boolean `final`, select non-final; else select none."""
    has_final = any(isinstance(row.get("final"), bool) for row in rows)
    selected: dict[str, bool] = {}
    for row in rows:
        code = str(row.get("code") or row.get("id") or "").strip()
        if not code:
            continue
        if not has_final:
            selected[code] = False
            continue
        selected[code] = row.get("final") is False
    return selected


def summary_title(item: dict[str, Any]) -> str:
    for key in ("title", "subject", "name"):
        val = item.get(key)
        if val:
            text = str(val).strip().replace("\r\n", " ").replace("\n", " ")
            if len(text) > 120:
                return text[:117] + "…"
            return text
    return str(item.get("id", ""))


def attachment_name(meta: dict[str, Any], fallback_id: str) -> str:
    for key in ("attachment_file_name", "file_name", "filename", "name"):
        val = meta.get(key)
        if val:
            return str(val)
    return f"file_{fallback_id}"


def iter_attachments(*groups: Any) -> list[tuple[str, str]]:
    """Return (file_id, name) from issue/comment attachment lists; skip blanks."""
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for group in groups:
        if group is None:
            continue
        if isinstance(group, dict):
            group = group.get("attachments") or group.get("files") or []
        if not isinstance(group, list):
            continue
        for meta in group:
            if not isinstance(meta, dict):
                continue
            raw_id = meta.get("id") or meta.get("attachment_id") or meta.get("file_id")
            if raw_id is None:
                continue
            fid = str(raw_id)
            if fid in seen:
                continue
            seen.add(fid)
            found.append((fid, attachment_name(meta, fid)))
    return found
