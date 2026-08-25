"""Okdesk cabinet HTTP client (stdlib urllib only — safe for frozen TaskManager host).

Uses a web-cabinet SPA session (login/password + cookies in memory), not official REST `api_token`.
All requests to the company URL share one sequential throttle: min 500 ms apart (2 req/s).
"""

from __future__ import annotations

import email.utils
import http.cookiejar
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from okdesk_source.mapping import normalize_base_url, sequential_id

logger = logging.getLogger(__name__)

MIN_INTERVAL_SEC = 0.5
PAGE_SIZE = 50
MAX_COLLECTION_PAGES = 50
MAX_TABLE_PAGES = 100
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
_TWO_FACTOR_MARKERS = (
    "two_factor",
    "two-factor",
    "otp_attempt",
    "user[otp]",
    "totp",
    "/web_api/otp",
    "однораз",
    "двухфактор",
)


def _user_agent() -> str:
    return BROWSER_USER_AGENT


class OkdeskApiError(Exception):
    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def extract_csrf(html: str) -> str:
    meta = re.search(
        r'<meta[^>]+name=["\']csrf-token["\'][^>]+content=["\']([^"\']+)["\']',
        html,
        re.I,
    )
    if meta:
        return meta.group(1)
    meta_rev = re.search(
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']csrf-token["\']',
        html,
        re.I,
    )
    if meta_rev:
        return meta_rev.group(1)
    field = re.search(
        r'name=["\']authenticity_token["\'][^>]*value=["\']([^"\']+)["\']',
        html,
        re.I,
    )
    if field:
        return field.group(1)
    field_rev = re.search(
        r'value=["\']([^"\']+)["\'][^>]*name=["\']authenticity_token["\']',
        html,
        re.I,
    )
    if field_rev:
        return field_rev.group(1)
    raise OkdeskApiError("На странице входа нет CSRF-токена")


def looks_like_two_factor(html: str, url: str = "") -> bool:
    hay = f"{url}\n{html}".lower()
    return any(marker in hay for marker in _TWO_FACTOR_MARKERS)


def parse_retry_after(header: str | None, *, fallback: float = 1.0) -> float:
    if not header:
        return fallback
    text = header.strip()
    try:
        return max(float(text), 0.0)
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(text)
        delay = dt.timestamp() - time.time()
        return max(delay, 0.0)
    except (TypeError, ValueError, OverflowError):
        return fallback


def flatten_resource(row: Any) -> Any:
    """Lift JSON:API `attributes` onto the dict; keep resource `id` for Refresh."""
    if isinstance(row, list):
        return [flatten_resource(item) for item in row]
    if not isinstance(row, dict):
        return row
    attrs = row.get("attributes")
    if not isinstance(attrs, dict):
        return {
            key: flatten_resource(value) if isinstance(value, (dict, list)) else value
            for key, value in row.items()
        }
    out: dict[str, Any] = {
        key: flatten_resource(value) for key, value in attrs.items()
    }
    if row.get("id") is not None:
        out["id"] = row["id"]
    if "type" in row and "type" not in attrs:
        out["type"] = row["type"]
    return out


def _as_list(data: Any) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        collection = data.get("collection")
        if isinstance(collection, list):
            return collection
        records = data.get("records")
        if isinstance(records, dict) and isinstance(records.get("data"), list):
            return records["data"]
        inner = data.get("data")
        if isinstance(inner, list):
            return inner
        for key in ("issues", "items", "statuses", "priorities"):
            nested = data.get(key)
            if isinstance(nested, list):
                return nested
    return []


def _looks_like_list_payload(data: Any) -> bool:
    if isinstance(data, list):
        return True
    if not isinstance(data, dict):
        return False
    if isinstance(data.get("collection"), list):
        return True
    records = data.get("records")
    if isinstance(records, dict) and isinstance(records.get("data"), list):
        return True
    if isinstance(data.get("data"), list):
        return True
    return any(isinstance(data.get(key), list) for key in ("issues", "items", "statuses", "priorities"))


def _is_last_page(data: Any) -> bool:
    if not isinstance(data, dict):
        return True
    if "is_last_page" in data:
        return bool(data["is_last_page"])
    if "isLastPage" in data:
        return bool(data["isLastPage"])
    return True


def _raise_unless_list_payload(data: Any, path: str) -> None:
    if _looks_like_list_payload(data):
        return
    hint = ""
    if isinstance(data, dict) and "redirect" in data:
        redirect = data.get("redirect")
        if isinstance(redirect, dict):
            hint = str(redirect.get("redirect_path") or "")
        raise OkdeskApiError(
            f"Okdesk вернул redirect вместо данных ({path}"
            + (f" → {hint}" if hint else "")
            + ")"
        )
    raise OkdeskApiError(f"Неожиданный ответ {path}")


def _csrf_from_layout(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    token = payload.get("csrfToken")
    if token:
        return str(token)
    nested = payload.get("data")
    if isinstance(nested, dict) and nested.get("csrfToken"):
        return str(nested["csrfToken"])
    return None


class OkdeskClient:
    def __init__(
        self,
        base_url: str,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._jar)
        )
        self._csrf: str | None = None
        self._last_request_at = 0.0
        self._monotonic = monotonic
        self._sleep = sleeper
        self._authenticated = False
        self._issue_workspace_id: str | None = None

    @property
    def has_session(self) -> bool:
        return self._authenticated or any(True for _ in self._jar)

    def sign_in(self, login: str, password: str) -> None:
        html = self._request_text("GET", "/users/sign_in")
        if looks_like_two_factor(html, "/users/sign_in"):
            raise OkdeskApiError(
                "Страница требует второй фактор — модуль его не поддерживает"
            )
        layout = self._request_json("GET", "/web_api/layouts/auth")
        token = _csrf_from_layout(layout)
        if not token:
            raise OkdeskApiError("Нет CSRF-токена (layouts/auth)")
        self._csrf = token
        payload = self._request_json(
            "POST",
            "/web_api/sessions",
            json_body={
                "user": {
                    "login": login,
                    "password": password,
                    "remember_me": False,
                }
            },
        )
        redirect_path = ""
        if isinstance(payload, dict):
            redirect = payload.get("redirect")
            if isinstance(redirect, dict):
                redirect_path = str(redirect.get("redirect_path") or "")
            redirect_path = redirect_path or str(payload.get("redirect_location") or "")
        combined = json.dumps(payload, ensure_ascii=False) if payload is not None else ""
        if looks_like_two_factor(combined, redirect_path):
            raise OkdeskApiError(
                "Страница требует второй фактор — модуль его не поддерживает"
            )
        if not redirect_path:
            raise OkdeskApiError("Не удалось войти в Okdesk: неверный логин или пароль")
        self._authenticated = True
        issues_html = self._request_text("GET", "/issues")
        try:
            self._csrf = extract_csrf(issues_html)
        except OkdeskApiError:
            logger.debug("CSRF after login not in /issues HTML; keeping layouts token")

    def list_statuses(self) -> list[dict[str, Any]]:
        return self._list_collection("/collections/issue_statuses")

    def list_priorities(self) -> list[dict[str, Any]]:
        return self._list_collection("/collections/priorities")

    def list_issues(
        self,
        *,
        page: int = 1,
        status_filters: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        tab_id = self._ensure_issue_workspace_id()
        params: list[tuple[str, str]] = [
            ("entity_id", tab_id),
            ("page", str(max(1, page))),
            ("per_page", str(PAGE_SIZE)),
        ]
        data = self._request_json("GET", "/issues/view_types/tables", params=params)
        _raise_unless_list_payload(data, "/issues/view_types/tables")
        rows = [flatten_resource(row) for row in _as_list(data)]
        rows = [row for row in rows if isinstance(row, dict)]
        if status_filters:
            wanted = {str(code).strip() for code in status_filters if str(code).strip()}
            if wanted:
                rows = [row for row in rows if _status_matches(row, wanted)]
        return rows

    def get_issue(self, issue_id: str | int) -> dict[str, Any]:
        key = str(issue_id).strip()
        if not key:
            raise OkdeskApiError("Пустой идентификатор заявки")
        resource = self._try_issue_card(key)
        if resource is not None:
            return resource
        internal = self._find_internal_id_by_sequential(key)
        if not internal or internal == key:
            raise OkdeskApiError(f"Не удалось открыть заявку {key}")
        resource = self._try_issue_card(internal)
        if resource is None:
            raise OkdeskApiError(f"Неожиданный ответ /issues/{internal}")
        return resource

    def list_attachments(self, issue_id: str | int) -> list[dict[str, Any]]:
        data = self._request_json("GET", f"/issues/{issue_id}/attachments")
        rows = [flatten_resource(row) for row in _as_list(data)]
        return [row for row in rows if isinstance(row, dict)]

    def list_comments(self, issue_id: str | int) -> list[dict[str, Any]]:
        data = self._request_json("GET", f"/issues/{issue_id}/history_events")
        rows = [flatten_resource(row) for row in _as_list(data)]
        return [row for row in rows if isinstance(row, dict)]

    def download_attachment(self, issue_id: str | int, attachment_id: str | int) -> bytes:
        path = f"/issues/{issue_id}/attachments/{attachment_id}"
        status, headers, raw, _url = self._request("GET", path, json_mode=False)
        if status == 404:
            path = (
                f"/issues/{issue_id}/history_events/attachments/"
                f"{attachment_id}/downloads"
            )
            status, headers, raw, _url = self._request("GET", path, json_mode=False)
        if status >= 400:
            raise OkdeskApiError(
                f"Okdesk HTTP {status} {path}", status=status
            )
        ctype = str(headers.get("Content-Type") or headers.get("content-type") or "")
        if "json" in ctype.lower():
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise OkdeskApiError(f"Не JSON от {path}") from exc
            url = None
            if isinstance(payload, dict):
                url = (
                    payload.get("url")
                    or payload.get("attachment_url")
                    or payload.get("download_url")
                )
            if url:
                return self._request_bytes("GET", str(url))
        return raw

    def _ensure_issue_workspace_id(self) -> str:
        if self._issue_workspace_id:
            return self._issue_workspace_id
        data = self._request_json(
            "GET",
            "/entity_workspaces",
            params=[("entity_type", "issue")],
        )
        _raise_unless_list_payload(data, "/entity_workspaces")
        for row in _as_list(data):
            flat = flatten_resource(row)
            if not isinstance(flat, dict):
                continue
            wid = flat.get("id")
            if wid is not None and str(wid).strip():
                self._issue_workspace_id = str(wid)
                return self._issue_workspace_id
        raise OkdeskApiError("Нет вкладки списка заявок (entity_workspaces)")

    def _list_collection(self, path: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for page in range(1, MAX_COLLECTION_PAGES + 1):
            data = self._request_json("GET", path, params=[("page", str(page))])
            _raise_unless_list_payload(data, path)
            for row in _as_list(data):
                flat = flatten_resource(row)
                if isinstance(flat, dict):
                    rows.append(flat)
            if _is_last_page(data):
                return rows
        return rows

    def _try_issue_card(self, issue_id: str) -> dict[str, Any] | None:
        try:
            data = self._request_json("GET", f"/issues/{issue_id}")
        except OkdeskApiError as exc:
            if exc.status in (404, 406):
                return None
            raise
        return _issue_payload(data)

    def _find_internal_id_by_sequential(self, sequential: str) -> str | None:
        wanted = sequential.strip()
        for page in range(1, MAX_TABLE_PAGES + 1):
            rows = self.list_issues(page=page)
            for row in rows:
                sid = sequential_id(row)
                if sid is None or str(sid).strip() != wanted:
                    continue
                raw = row.get("id")
                if raw is not None and str(raw).strip():
                    return str(raw).strip()
            if len(rows) < PAGE_SIZE:
                return None
        return None

    def _headers(self, *, json_mode: bool, content_type: str | None = None) -> dict[str, str]:
        headers = {
            "User-Agent": _user_agent(),
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "Origin": self.base_url,
        }
        if json_mode:
            headers["Accept"] = "application/json"
            headers["Content-Type"] = content_type or "application/json"
            headers["ResponseFormat"] = "serialized_object"
            headers["X-Requested-With"] = "XMLHttpRequest"
            headers["Referer"] = (
                f"{self.base_url}/issues"
                if self._authenticated
                else f"{self.base_url}/users/sign_in"
            )
        else:
            headers["Accept"] = (
                "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            )
            if content_type:
                headers["Content-Type"] = content_type
        if self._csrf:
            headers["X-CSRF-Token"] = self._csrf
        return headers

    def _throttle(self) -> None:
        now = self._monotonic()
        wait = MIN_INTERVAL_SEC - (now - self._last_request_at)
        if wait > 0:
            self._sleep(wait)
            now = self._monotonic()
        self._last_request_at = now

    def _request(
        self,
        method: str,
        path: str,
        *,
        data: bytes | None = None,
        params: list[tuple[str, str]] | None = None,
        content_type: str | None = None,
        json_body: dict[str, Any] | None = None,
        json_mode: bool | None = None,
    ) -> tuple[int, dict[str, str], bytes, str]:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        if "/api/v1/" in url:
            raise OkdeskApiError("Клиент кабинета не вызывает /api/v1/")
        method_u = method.upper()
        if method_u in ("PATCH", "PUT", "POST", "DELETE") and "/entity_workspaces" in url:
            raise OkdeskApiError("Клиент кабинета не меняет фильтры entity_workspaces")
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            content_type = content_type or "application/json"
            if json_mode is None:
                json_mode = True
        if json_mode is None:
            json_mode = content_type == "application/json"
        headers = self._headers(json_mode=bool(json_mode), content_type=content_type)
        logger.debug("HTTP %s %s", method_u, url)
        req = urllib.request.Request(url, data=data, headers=headers, method=method_u)
        self._throttle()
        status, hdrs, raw, final_url = self._do_http(req)
        if status == 429:
            retry_after = hdrs.get("Retry-After") or hdrs.get("retry-after")
            delay = parse_retry_after(retry_after, fallback=1.0)
            logger.debug("HTTP 429 — sleep %s then retry once", delay)
            self._sleep(delay)
            self._throttle()
            status, hdrs, raw, final_url = self._do_http(req)
            if status == 429:
                raise OkdeskApiError("Okdesk HTTP 429: слишком много запросов", status=429)
        logger.debug("HTTP %s %s -> %s (%s bytes)", method_u, url, status, len(raw) if raw else 0)
        return status, hdrs, raw, final_url

    def _do_http(
        self, req: urllib.request.Request
    ) -> tuple[int, dict[str, str], bytes, str]:
        try:
            with self._opener.open(req, timeout=60) as resp:
                raw = resp.read()
                headers = {str(k): str(v) for k, v in resp.headers.items()}
                return int(resp.getcode() or 200), headers, raw, str(resp.geturl())
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            headers = {str(k): str(v) for k, v in (exc.headers.items() if exc.headers else [])}
            return int(exc.code), headers, raw, str(exc.geturl() if hasattr(exc, "geturl") else req.full_url)
        except urllib.error.URLError as exc:
            raise OkdeskApiError(f"Сеть Okdesk: {exc.reason}") from exc

    def _request_text(self, method: str, path: str) -> str:
        status, _headers, raw, _url = self._request(method, path, json_mode=False)
        if status >= 400:
            raise OkdeskApiError(f"Okdesk HTTP {status} {path}", status=status)
        return raw.decode("utf-8", errors="replace")

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: list[tuple[str, str]] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        status, _headers, raw, _url = self._request(
            method,
            path,
            params=params,
            json_body=json_body,
            json_mode=True,
        )
        if status >= 400:
            detail = raw.decode("utf-8", errors="replace")[:400]
            raise OkdeskApiError(
                f"Okdesk HTTP {status} {path}: {detail}", status=status
            )
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise OkdeskApiError(f"Не JSON от {path}") from exc

    def _request_bytes(self, method: str, url: str) -> bytes:
        status, _headers, raw, _final = self._request(method, url, json_mode=False)
        if status >= 400:
            raise OkdeskApiError(f"Okdesk HTTP {status}", status=status)
        return raw


def _status_matches(row: dict[str, Any], wanted: set[str]) -> bool:
    status = row.get("status")
    keys: set[str] = set()
    if isinstance(status, dict):
        keys.add(str(status.get("code") or "").strip())
        keys.add(str(status.get("id") or "").strip())
    elif status is not None:
        keys.add(str(status).strip())
    keys.discard("")
    return bool(keys & wanted)


def _issue_payload(data: Any) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("data"), dict):
        flat = flatten_resource(data["data"])
        return flat if isinstance(flat, dict) else None
    if isinstance(data.get("issue"), dict):
        flat = flatten_resource(data["issue"])
        return flat if isinstance(flat, dict) else None
    if "redirect" in data and "attributes" not in data and "id" not in data:
        return None
    flat = flatten_resource(data)
    return flat if isinstance(flat, dict) else None


USER_AGENT = _user_agent()
