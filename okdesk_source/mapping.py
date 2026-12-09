"""Map Okdesk API v1 fields → TaskManager draft values."""

from __future__ import annotations

import html as _html
import logging
import re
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


def map_priorities_from_catalog(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Map catalog order: first position → 10, last → 0 (company codes are not low/normal/high)."""
    items: list[tuple[float, str]] = []
    for row in rows:
        code = str(row.get("code") or row.get("id") or "").strip()
        if not code:
            continue
        pos = row.get("position")
        try:
            order = float(pos)
        except (TypeError, ValueError):
            order = float(len(items))
        items.append((order, code))
    items.sort(key=lambda item: (item[0], item[1]))
    n = len(items)
    mapped: dict[str, int] = {}
    for index, (_order, code) in enumerate(items):
        if n == 1:
            mapped[code] = 10
        else:
            mapped[code] = int(round(10 * (n - 1 - index) / (n - 1)))
    return mapped


def priority_code(raw: Any) -> str:
    if isinstance(raw, dict):
        return str(raw.get("code") or raw.get("id") or "").strip()
    return str(raw or "").strip()


def issue_link(base_url: str, issue_id: str | int) -> tuple[str, str]:
    return SOURCE_LINK_NAME, f"{base_url.rstrip('/')}/issues/{issue_id}"


_BR_RE = re.compile(r"<br\s*/?>", re.I)
_BLOCK_RE = re.compile(r"</(p|div|li|tr|h[1-6]|section|article|table|ul|ol)>", re.I)
_TAG_RE = re.compile(r"<[^>]+>")


def html_to_plain(value: Any) -> str:
    """Best-effort HTML → plain text with line breaks (no external deps)."""
    if not value:
        return ""
    text = str(value)
    text = _BR_RE.sub("\n", text)
    text = _BLOCK_RE.sub("\n\n", text)
    text = _TAG_RE.sub("", text)
    text = _html.unescape(text)
    out: list[str] = []
    blank = 0
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            blank += 1
            if blank > 1:
                continue
        else:
            blank = 0
        out.append(line.rstrip())
    return "\n".join(out).strip()


def description_from_issue(issue: dict[str, Any]) -> str:
    title = str(issue.get("title") or "").strip()
    body = html_to_plain(issue.get("description"))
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
    for key in (
        "attachment_file_name",
        "attachmentFileName",
        "fileName",
        "file_name",
        "filename",
        "name",
    ):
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
