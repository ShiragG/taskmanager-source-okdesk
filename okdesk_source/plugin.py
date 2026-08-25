"""Source module entry for TaskManager host (api_version 1)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from okdesk_source.client import PAGE_SIZE, OkdeskApiError, OkdeskClient
from okdesk_source.manifest import load_manifest
from okdesk_source.mapping import (
    default_selected_for_statuses,
    description_from_issue,
    issue_link,
    iter_attachments,
    map_priorities_from_catalog,
    map_priority,
    normalize_base_url,
    priority_code,
    sequential_id,
    status_id_and_label,
    summary_title,
)

logger = logging.getLogger(__name__)

_MANIFEST = load_manifest()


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
class SourceDraft:
    external_id: str
    number: str
    description: str
    priority: int
    links: list[tuple[str, str]] = field(default_factory=list)
    files: list[SourceFileMeta] = field(default_factory=list)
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
        self._base_url: str | None = None
        self._client: OkdeskClient | None = None
        self._login: str | None = None
        self._password: str | None = None
        self._priority_map: dict[str, int] = {}

    def set_settings(self, values: dict[str, str]) -> None:
        raw = (values or {}).get("base_url", "")
        if not str(raw).strip():
            raise SourceModuleError("Укажите URL")
        try:
            self._base_url = normalize_base_url(str(raw))
        except ValueError as exc:
            raise SourceModuleError(str(exc), cause=exc) from exc
        self._client = OkdeskClient(self._base_url)
        self._priority_map = {}

    def configure(self, *, login: str, password: str) -> None:
        if not self._base_url:
            raise SourceModuleError("Укажите URL")
        self._login = login
        self._password = password
        self._client = OkdeskClient(self._base_url)
        self._priority_map = {}
        try:
            self._client.sign_in(login, password)
        except OkdeskApiError as exc:
            raise SourceModuleError(str(exc), cause=exc) from exc

    def _ensure(self) -> OkdeskClient:
        if not self._base_url:
            raise SourceModuleError("Укажите URL")
        if self._client is None or not self._client.has_session:
            if not self._login or self._password is None:
                raise SourceModuleError("Модуль не сконфигурирован (логин/пароль)")
            self._client = OkdeskClient(self._base_url)
            try:
                self._client.sign_in(self._login, self._password)
            except OkdeskApiError as exc:
                raise SourceModuleError(str(exc), cause=exc) from exc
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
            code = str(row.get("code") or row.get("id") or "").strip()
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
            code = str(row.get("code") or row.get("id") or "").strip()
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
        code = priority_code(raw)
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

    def _files_for_issue(
        self, client: OkdeskClient, issue: dict[str, Any], issue_id: str
    ) -> list[SourceFileMeta]:
        path_id = sequential_id(issue) or issue_id
        extra_attachments: list[Any] = []
        try:
            extra_attachments.extend(client.list_attachments(path_id))
        except OkdeskApiError as exc:
            logger.warning("list_attachments failed for %s: %s", path_id, exc)
        comment_attachments: list[Any] = []
        try:
            for comment in client.list_comments(path_id):
                comment_attachments.extend(
                    comment.get("attachments") or comment.get("files") or []
                )
        except OkdeskApiError as exc:
            logger.warning("list_comments failed for %s: %s", path_id, exc)
        pairs = iter_attachments(
            issue.get("attachments") or issue.get("files"),
            extra_attachments,
            comment_attachments,
        )
        return [SourceFileMeta(file_id=fid, name=name) for fid, name in pairs]

    def get_item(self, external_id: str) -> SourceDraft:
        client = self._ensure()
        logger.debug("get_item external_id=%s", external_id)
        try:
            issue = client.get_issue(external_id)
        except OkdeskApiError as exc:
            raise SourceModuleError(str(exc), cause=exc) from exc
        issue_id = str(issue.get("id") or external_id)
        number = sequential_id(issue) or issue_id
        sid, slabel = status_id_and_label(issue)
        files = self._files_for_issue(client, issue, issue_id)
        description = description_from_issue(issue)
        return SourceDraft(
            external_id=issue_id,
            number=number,
            description=description,
            priority=self._mapped_priority(client, issue.get("priority")),
            links=[issue_link(client.base_url, number)],
            files=files,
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
        path_id = sequential_id(issue) or issue_id
        files = self._files_for_issue(client, issue, issue_id)
        saved: list[str] = []
        for meta in files:
            if meta.name in existing:
                continue
            target = dest / meta.name
            if target.exists():
                continue
            try:
                data = client.download_attachment(path_id, meta.file_id)
            except OkdeskApiError as exc:
                logger.warning("download file %s failed: %s", meta.file_id, exc)
                continue
            target.write_bytes(data)
            saved.append(meta.name)
            existing.add(meta.name)
        logger.debug("download_files %s -> saved=%s", external_id, saved)
        return saved
