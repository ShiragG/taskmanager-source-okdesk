"""Source module entry for TaskManager host (api_version 1)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from okdesk_source.client import PAGE_SIZE, OkdeskApiError, OkdeskClient
from okdesk_source.manifest import load_manifest
from okdesk_source.mapping import (
    comment_history_and_inline_images,
    default_selected_for_statuses,
    description_from_issue,
    issue_link,
    iter_attachments,
    map_priorities_from_catalog,
    map_priority,
    status_id_and_label,
    summary_title,
)

logger = logging.getLogger(__name__)

_MANIFEST = load_manifest()
DEFAULT_BASE_URL = "https://pkz.okdesk.ru"


@dataclass
class SourceItemSummary:
    external_id: str
    title: str
    status: str = ""
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class SourceFileMeta:
    file_id: str
    name: str


@dataclass
class SourceHistoryEntry:
    date: str
    user_name: str
    status_label: str
    comment: str


@dataclass
class SourceDraft:
    external_id: str
    number: str
    description: str
    priority: int
    links: list[tuple[str, str]] = field(default_factory=list)
    files: list[SourceFileMeta] = field(default_factory=list)
    history: list[SourceHistoryEntry] = field(default_factory=list)
    source_label: str = ""
    source_status_id: str = ""
    source_status_label: str = ""


@dataclass
class SourceListPage:
    items: list[SourceItemSummary]
    page: int
    has_more: bool = False
    total: int | None = None


@dataclass(frozen=True)
class SourceStatusOption:
    id: str
    label: str
    default_selected: bool = False


@dataclass(frozen=True)
class SourcePriorityOption:
    id: str
    label: str
    mapped_priority: int


class SourceModuleError(Exception):
    def __init__(self, message: str, *, cause: BaseException | None = None) -> None:
        super().__init__(message)
        self.cause = cause


class Plugin:
    """Okdesk Source module — no dependency on taskmanager package."""

    def __init__(self) -> None:
        self.id = str(_MANIFEST.get("id", "okdesk"))
        self.display_name = str(_MANIFEST.get("display_name", "Okdesk"))
        self.version = str(_MANIFEST.get("version", "0.0.0"))
        self.api_version = str(_MANIFEST.get("api_version", "1"))
        self._token: str | None = None
        self._client: OkdeskClient | None = None
        self._priority_map: dict[str, int] = {}

    def configure(
        self,
        *,
        login: str = "",
        password: str = "",
        auth_method: str = "password",
    ) -> None:
        if auth_method != "token":
            raise SourceModuleError(
                f"Модуль okdesk поддерживает только вход по токену, "
                f"не «{auth_method}»"
            )
        token = str(password or "").strip()
        if not token:
            raise SourceModuleError("Укажите api-токен")
        self._token = token
        self._client = OkdeskClient(token, base_url=DEFAULT_BASE_URL)
        self._priority_map = {}

    def _ensure(self) -> OkdeskClient:
        if self._client is None:
            raise SourceModuleError("Модуль не сконфигурирован (токен)")
        return self._client

    def list_statuses(self) -> list[SourceStatusOption]:
        client = self._ensure()
        try:
            rows = client.list_statuses()
        except OkdeskApiError as exc:
            raise SourceModuleError(str(exc), cause=exc) from exc
        selected = default_selected_for_statuses(rows)
        options: list[SourceStatusOption] = []
        for row in rows:
            code = str(row.get("code") or "").strip()
            if not code:
                continue
            label = str(row.get("name") or code)
            options.append(
                SourceStatusOption(
                    id=code,
                    label=label,
                    default_selected=selected.get(code, False),
                )
            )
        return options

    def list_priorities(self) -> list[SourcePriorityOption]:
        client = self._ensure()
        try:
            rows = client.list_priorities()
        except OkdeskApiError as exc:
            raise SourceModuleError(str(exc), cause=exc) from exc
        self._priority_map = map_priorities_from_catalog(rows)
        options: list[SourcePriorityOption] = []
        for row in rows:
            code = str(row.get("code") or "").strip()
            if not code:
                continue
            label = str(row.get("name") or code)
            options.append(
                SourcePriorityOption(
                    id=code,
                    label=label,
                    mapped_priority=self._priority_map.get(code, map_priority(code)),
                )
            )
        return options

    def _mapped_priority(self, client: OkdeskClient, raw: Any) -> int:
        if not self._priority_map:
            try:
                rows = client.list_priorities()
            except OkdeskApiError as exc:
                logger.warning("list_priorities failed: %s", exc)
            else:
                self._priority_map = map_priorities_from_catalog(rows)
        code = str(raw.get("code") or raw.get("id") or "").strip() if isinstance(raw, dict) else str(raw or "").strip()
        if code and code in self._priority_map:
            return self._priority_map[code]
        return map_priority(raw)

    def _row_to_summary(self, row: dict[str, Any]) -> SourceItemSummary | None:
        raw_id = row.get("id")
        if raw_id is None:
            return None
        status = row.get("status")
        if isinstance(status, dict):
            status_label = str(status.get("name") or status.get("code") or "")
        else:
            status_label = str(status or "")
        return SourceItemSummary(
            external_id=str(raw_id),
            title=summary_title(row),
            status=status_label,
        )

    def list_items(
        self,
        page: int = 1,
        status_filters: list[str] | None = None,
    ) -> SourceListPage:
        client = self._ensure()
        ok_page = max(1, int(page))
        try:
            rows = client.list_issues(page=ok_page, status_filters=status_filters)
        except OkdeskApiError as exc:
            raise SourceModuleError(str(exc), cause=exc) from exc
        items: list[SourceItemSummary] = []
        for row in rows:
            summary = self._row_to_summary(row)
            if summary is not None:
                items.append(summary)
        has_more = len(rows) >= PAGE_SIZE
        logger.debug(
            "list_items page=%s items=%s has_more=%s filters=%s",
            ok_page,
            len(items),
            has_more,
            status_filters if status_filters else [],
        )
        return SourceListPage(items=items, page=page, has_more=has_more)

    def _reraise_cancelled(self, exc: OkdeskApiError) -> None:
        if getattr(exc, "cancelled", False):
            raise SourceModuleError(str(exc), cause=exc) from exc

    def _list_comments_safe(
        self, client: OkdeskClient, issue_id: str
    ) -> list[dict[str, Any]]:
        try:
            return client.list_comments(issue_id)
        except OkdeskApiError as exc:
            self._reraise_cancelled(exc)
            logger.warning("list_comments failed for %s: %s", issue_id, exc)
            return []

    def _files_from_issue_and_comments(
        self,
        issue: dict[str, Any],
        comments: list[dict[str, Any]],
    ) -> list[SourceFileMeta]:
        comment_attachments: list[Any] = []
        for comment in comments:
            comment_attachments.extend(comment.get("attachments") or [])
        pairs = iter_attachments(issue.get("attachments"), comment_attachments)
        return [SourceFileMeta(file_id=fid, name=name) for fid, name in pairs]

    def abort(self) -> None:
        if self._client is not None:
            self._client.abort()

    def _history_from_comments(
        self, comments: list[dict[str, Any]]
    ) -> list[SourceHistoryEntry]:
        entries: list[SourceHistoryEntry] = []
        used: set[str] = set()
        for comment in comments:
            if not isinstance(comment, dict):
                continue
            author = comment.get("author")
            author_name = author.get("name") if isinstance(author, dict) else ""
            text, _inline, _files = comment_history_and_inline_images(
                comment.get("content"), comment.get("attachments"), used
            )
            entries.append(
                SourceHistoryEntry(
                    date=str(comment.get("published_at") or ""),
                    user_name=str(author_name or ""),
                    status_label="",
                    comment=text,
                )
            )
        entries.sort(key=lambda e: e.date, reverse=True)
        return entries

    def get_item(self, external_id: str) -> SourceDraft:
        client = self._ensure()
        logger.debug("get_item external_id=%s", external_id)
        try:
            issue = client.get_issue(external_id)
        except OkdeskApiError as exc:
            raise SourceModuleError(str(exc), cause=exc) from exc
        issue_id = str(issue.get("id") or external_id)
        sid, slabel = status_id_and_label(issue)
        comments = self._list_comments_safe(client, issue_id)
        files = self._files_from_issue_and_comments(issue, comments)
        history = self._history_from_comments(comments)
        logger.debug(
            "get_item %s -> desc_len=%s files=%s history=%s",
            issue_id,
            len(description_from_issue(issue)),
            len(files),
            len(history),
        )
        return SourceDraft(
            external_id=issue_id,
            number=issue_id,
            description=description_from_issue(issue),
            priority=self._mapped_priority(client, issue.get("priority")),
            links=[issue_link(client.base_url, issue_id)],
            files=files,
            history=history,
            source_label=self.display_name,
            source_status_id=sid,
            source_status_label=slabel,
        )

    def download_files(
        self,
        external_id: str,
        dest_dir: str,
        existing_names: list[str] | None = None,
    ) -> list[str]:
        client = self._ensure()
        existing = set(existing_names or [])
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        try:
            issue = client.get_issue(external_id)
        except OkdeskApiError as exc:
            raise SourceModuleError(str(exc), cause=exc) from exc
        issue_id = str(issue.get("id") or external_id)
        comments = self._list_comments_safe(client, issue_id)
        files = self._files_from_issue_and_comments(issue, comments)
        saved: list[str] = []
        for meta in files:
            if meta.name in existing:
                continue
            target = dest / meta.name
            if target.exists():
                continue
            try:
                data = client.download_attachment(issue_id, meta.file_id)
            except OkdeskApiError as exc:
                self._reraise_cancelled(exc)
                logger.warning("download file %s failed: %s", meta.file_id, exc)
                continue
            target.write_bytes(data)
            saved.append(meta.name)
            existing.add(meta.name)
        saved.extend(self._save_inline_images(client, comments, dest, existing))
        logger.debug("download_files %s -> saved=%s", external_id, saved)
        return saved

    def download_history_images(
        self,
        external_id: str,
        dest_dir: str,
        existing_names: list[str] | None = None,
    ) -> list[str]:
        """Save pictures and other files that belong to a comment.

        Called with the history snapshot. An issue file that is not attached
        to a comment stays on ``download_files``.
        """
        client = self._ensure()
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        issue_id = str(external_id).strip()
        comments = self._list_comments_safe(client, issue_id)
        saved = self._save_comment_files(
            client, issue_id, comments, dest, set(existing_names or [])
        )
        logger.debug("download_history_images %s -> saved=%s", external_id, saved)
        return saved

    def _save_comment_files(
        self,
        client: OkdeskClient,
        issue_id: str,
        comments: list[dict[str, Any]],
        dest: Path,
        existing: set[str],
    ) -> list[str]:
        saved: list[str] = []
        used: set[str] = set()
        for comment in comments:
            if not isinstance(comment, dict):
                continue
            _text, inline, files = comment_history_and_inline_images(
                comment.get("content"), comment.get("attachments"), used
            )
            for src, name in inline:
                if self._save_inline_image(client, src, name, dest, existing):
                    saved.append(name)
            for file_id, name in files:
                if name in existing or (dest / name).exists():
                    continue
                try:
                    data = client.download_attachment(issue_id, file_id)
                except OkdeskApiError as exc:
                    self._reraise_cancelled(exc)
                    logger.warning(
                        "download comment file %s failed: %s", file_id, exc
                    )
                    continue
                (dest / name).write_bytes(data)
                saved.append(name)
                existing.add(name)
        return saved

    def _save_inline_image(
        self,
        client: OkdeskClient,
        src: str,
        name: str,
        dest: Path,
        existing: set[str],
    ) -> bool:
        if name in existing or (dest / name).exists():
            return False
        url = src if src.startswith(("http://", "https://")) else urljoin(
            f"{client.base_url}/", src
        )
        try:
            data = client.download_url(url)
        except OkdeskApiError as exc:
            self._reraise_cancelled(exc)
            logger.warning("download inline image %s failed: %s", name, exc)
            return False
        (dest / name).write_bytes(data)
        existing.add(name)
        return True

    def _save_inline_images(
        self,
        client: OkdeskClient,
        comments: list[dict[str, Any]],
        dest: Path,
        existing: set[str],
    ) -> list[str]:
        saved: list[str] = []
        for src, name in self._inline_image_jobs(comments):
            if self._save_inline_image(client, src, name, dest, existing):
                saved.append(name)
        return saved

    def _inline_image_jobs(
        self, comments: list[dict[str, Any]]
    ) -> list[tuple[str, str]]:
        jobs: list[tuple[str, str]] = []
        used: set[str] = set()
        for comment in comments:
            if not isinstance(comment, dict):
                continue
            _text, inline, _files = comment_history_and_inline_images(
                comment.get("content"), comment.get("attachments"), used
            )
            jobs.extend(inline)
        return jobs
