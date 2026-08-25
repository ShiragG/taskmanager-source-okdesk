"""Okdesk cabinet HTTP client (stdlib urllib only — safe for frozen TaskManager host).

Uses a Devise web-cabinet session (cookies in memory), not official REST `api_token`.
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

from okdesk_source.manifest import module_version
from okdesk_source.mapping import normalize_base_url

logger = logging.getLogger(__name__)

MIN_INTERVAL_SEC = 0.5
PAGE_SIZE = 50
_TWO_FACTOR_MARKERS = (
    "two_factor",
    "two-factor",
    "otp_attempt",
    "user[otp]",
    "totp",
    "однораз",
    "двухфактор",
)


def _user_agent() -> str:
    return f"taskmanager-source-okdesk/{module_version()}"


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


def _as_list(data: Any) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("issues", "items", "data", "statuses", "priorities"):
            inner = data.get(key)
            if isinstance(inner, list):
                return inner
    return []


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

    @property
    def has_session(self) -> bool:
        return self._authenticated or any(True for _ in self._jar)

    def sign_in(self, login: str, password: str) -> None:
        html = self._request_text("GET", "/users/sign_in")
        if looks_like_two_factor(html, "/users/sign_in"):
            raise OkdeskApiError(
                "Страница требует второй фактор — модуль его не поддерживает"
            )
        token = extract_csrf(html)
        self._csrf = token
        body = urllib.parse.urlencode(
            {
                "utf8": "✓",
                "authenticity_token": token,
                "user[email]": login,
                "user[password]": password,
                "user[remember_me]": "0",
            }
        ).encode("utf-8")
        status, headers, raw, final_url = self._request(
            "POST",
            "/users/sign_in",
            data=body,
            content_type="application/x-www-form-urlencoded",
        )
        text = raw.decode("utf-8", errors="replace")
        location = str(headers.get("Location") or headers.get("location") or "")
        if looks_like_two_factor(text, final_url or location):
            raise OkdeskApiError(
                "Страница требует второй фактор — модуль его не поддерживает"
            )
        if status >= 400:
            raise OkdeskApiError(
                f"Не удалось войти в Okdesk (HTTP {status})", status=status
            )
        combined = f"{final_url}\n{location}\n{text}".lower()
        still_sign_in = "/users/sign_in" in combined and (
            "invalid" in combined
            or "неверн" in combined
            or 'name="user[password]"' in combined
            or "user[password]" in text
        )
        if still_sign_in and not self.has_session:
            raise OkdeskApiError("Не удалось войти в Okdesk: неверный логин или пароль")
        if "/users/sign_in" in (final_url or "").lower() and 'name="user[password]"' in text:
            raise OkdeskApiError("Не удалось войти в Okdesk: неверный логин или пароль")
        self._authenticated = True
        meta = re.search(
            r'<meta[^>]+name=["\']csrf-token["\'][^>]+content=["\']([^"\']+)["\']',
            text,
            re.I,
        )
        if meta:
            self._csrf = meta.group(1)

    def list_statuses(self) -> list[dict[str, Any]]:
        data = self._request_json("GET", "/issues/statuses")
        rows = _as_list(data)
        return [row for row in rows if isinstance(row, dict)]

    def list_priorities(self) -> list[dict[str, Any]]:
        data = self._request_json("GET", "/issues/priorities")
        rows = _as_list(data)
        return [row for row in rows if isinstance(row, dict)]

    def list_issues(
        self,
        *,
        page: int = 1,
        status_filters: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        params: list[tuple[str, str]] = [
            ("page[number]", str(max(1, page))),
            ("page[size]", str(PAGE_SIZE)),
        ]
        if status_filters:
            for code in status_filters:
                code_s = str(code).strip()
                if code_s:
                    params.append(("status_codes[]", code_s))
        data = self._request_json("GET", "/issues/list", params=params)
        rows = _as_list(data)
        return [row for row in rows if isinstance(row, dict)]

    def get_issue(self, issue_id: str | int) -> dict[str, Any]:
        data = self._request_json("GET", f"/issues/{issue_id}")
        if isinstance(data, dict) and "issue" in data and isinstance(data["issue"], dict):
            return data["issue"]
        if isinstance(data, dict):
            return data
        raise OkdeskApiError(f"Неожиданный ответ /issues/{issue_id}")

    def list_comments(self, issue_id: str | int) -> list[dict[str, Any]]:
        data = self._request_json("GET", f"/issues/{issue_id}/comments")
        rows = _as_list(data)
        if not rows and isinstance(data, dict) and isinstance(data.get("comments"), list):
            rows = data["comments"]
        return [row for row in rows if isinstance(row, dict)]

    def download_attachment(self, issue_id: str | int, attachment_id: str | int) -> bytes:
        path = f"/issues/{issue_id}/attachments/{attachment_id}"
        status, headers, raw, _url = self._request("GET", path)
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

    def _headers(self, *, content_type: str | None = None) -> dict[str, str]:
        headers = {
            "User-Agent": _user_agent(),
            "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
        }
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
    ) -> tuple[int, dict[str, str], bytes, str]:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        if "/api/v1/" in url:
            raise OkdeskApiError("Клиент кабинета не вызывает /api/v1/")
        headers = self._headers(content_type=content_type)
        logger.debug("HTTP %s %s", method, url)
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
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
        logger.debug("HTTP %s %s -> %s (%s bytes)", method, url, status, len(raw) if raw else 0)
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
        status, _headers, raw, _url = self._request(method, path)
        if status >= 400:
            raise OkdeskApiError(f"Okdesk HTTP {status} {path}", status=status)
        return raw.decode("utf-8", errors="replace")

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: list[tuple[str, str]] | None = None,
    ) -> Any:
        status, _headers, raw, _url = self._request(
            method, path, params=params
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
        status, _headers, raw, _final = self._request(method, url)
        if status >= 400:
            raise OkdeskApiError(f"Okdesk HTTP {status}", status=status)
        return raw


USER_AGENT = _user_agent()
