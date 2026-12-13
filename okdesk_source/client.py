"""Okdesk REST API v1 client (stdlib urllib only — safe for frozen TaskManager host).

Auth is the api_token query parameter (never a header). All requests to the
account share one sequential throttle: min 200 ms apart (5 req/s).
"""

from __future__ import annotations

import email.utils
import http.client
import json
import logging
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from okdesk_source.mapping import normalize_base_url

logger = logging.getLogger(__name__)

MIN_INTERVAL_SEC = 0.2
SOCKET_TIMEOUT_SEC = 15
NETWORK_ATTEMPTS = 2  # the first try plus one retry
PAGE_SIZE = 50
MAX_PAGES = 200
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


def _user_agent() -> str:
    return BROWSER_USER_AGENT


class OkdeskApiError(Exception):
    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.cancelled = False


class OkdeskCancelled(OkdeskApiError):
    def __init__(self) -> None:
        super().__init__("Запрос отменён")
        self.cancelled = True


class _SocketGate:
    """Closes the socket of the request that is in flight."""

    def __init__(self) -> None:
        self.aborted = False
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self.aborted = False
            self._sock = None

    def adopt(self, sock: socket.socket | None) -> None:
        with self._lock:
            self._sock = sock
            aborted = self.aborted
        if aborted and sock is not None:
            _close_socket(sock)

    def abort(self) -> None:
        with self._lock:
            self.aborted = True
            sock = self._sock
        if sock is not None:
            _close_socket(sock)


def _close_socket(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


class _TrackingHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args: Any, gate: _SocketGate, **kwargs: Any) -> None:
        self._gate = gate
        super().__init__(*args, **kwargs)

    def connect(self) -> None:
        if self._gate.aborted:
            raise OSError("cancelled")
        http.client.HTTPConnection.connect(self)
        self._gate.adopt(self.sock)
        if self._gate.aborted:
            raise OSError("cancelled")
        hostname = self._tunnel_host or self.host
        self.sock = self._context.wrap_socket(self.sock, server_hostname=hostname)
        self._gate.adopt(self.sock)


class _TrackingHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args: Any, gate: _SocketGate, **kwargs: Any) -> None:
        self._gate = gate
        super().__init__(*args, **kwargs)

    def connect(self) -> None:
        if self._gate.aborted:
            raise OSError("cancelled")
        super().connect()
        self._gate.adopt(self.sock)


class _TrackingHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, gate: _SocketGate, context: ssl.SSLContext) -> None:
        super().__init__(context=context)
        self._gate = gate

    def https_open(self, req: urllib.request.Request):  # type: ignore[no-untyped-def]
        gate = self._gate
        context = self._context

        def factory(host, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, **kwargs):  # type: ignore[no-untyped-def]
            kwargs["context"] = context
            return _TrackingHTTPSConnection(host, timeout=timeout, gate=gate, **kwargs)

        return self.do_open(factory, req)


class _TrackingHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, gate: _SocketGate) -> None:
        super().__init__()
        self._gate = gate

    def http_open(self, req: urllib.request.Request):  # type: ignore[no-untyped-def]
        gate = self._gate

        def factory(host, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, **kwargs):  # type: ignore[no-untyped-def]
            return _TrackingHTTPConnection(host, timeout=timeout, gate=gate, **kwargs)

        return self.do_open(factory, req)


def open_request(
    req: urllib.request.Request,
    *,
    timeout: float,
    context: ssl.SSLContext,
    gate: _SocketGate,
):
    opener = urllib.request.build_opener(
        _TrackingHTTPHandler(gate),
        _TrackingHTTPSHandler(gate, context),
    )
    return opener.open(req, timeout=timeout)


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


class OkdeskClient:
    """Read-only Okdesk API v1 client for a single account."""

    def __init__(
        self,
        api_token: str,
        base_url: str = "https://pkz.okdesk.ru",
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api_token = str(api_token).strip()
        self.base_url = normalize_base_url(base_url)
        self.api_base = f"{self.base_url}/api/v1"
        self._last_request_at = 0.0
        self._monotonic = monotonic
        self._sleep = sleeper
        # The account certificate does not pass default verification.
        self._ctx = ssl.create_default_context()
        self._ctx.check_hostname = False
        self._ctx.verify_mode = ssl.CERT_NONE
        self._gate = _SocketGate()

    # --- public catalog / data methods ---

    def list_statuses(self) -> list[dict[str, Any]]:
        rows = self._request_json("GET", "/issues/statuses/")
        return [row for row in rows if isinstance(row, dict)]

    def list_priorities(self) -> list[dict[str, Any]]:
        rows = self._request_json("GET", "/issues/priorities/")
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
            ("sorting[field]", "created_at"),
            ("sorting[direction]", "reverse"),
        ]
        for code in status_filters or []:
            if str(code).strip():
                params.append(("status_codes[]", str(code).strip()))
        rows = self._request_json("GET", "/issues/list", params=params)
        return [row for row in rows if isinstance(row, dict)]

    def get_issue(self, issue_id: str | int) -> dict[str, Any]:
        key = str(issue_id).strip()
        if not key:
            raise OkdeskApiError("Пустой идентификатор заявки")
        data = self._request_json("GET", f"/issues/{key}")
        if not isinstance(data, dict):
            raise OkdeskApiError(f"Неожиданный ответ /issues/{key}")
        return data

    def list_comments(self, issue_id: str | int) -> list[dict[str, Any]]:
        rows = self._request_json("GET", f"/issues/{issue_id}/comments")
        return [row for row in rows if isinstance(row, dict)]

    def download_attachment(self, issue_id: str | int, attachment_id: str | int) -> bytes:
        path = f"/issues/{issue_id}/attachments/{attachment_id}"
        data = self._request_json("GET", path)
        url = data.get("attachment_url") if isinstance(data, dict) else None
        if not url:
            raise OkdeskApiError(f"Нет attachment_url в {path}")
        return self._request_bytes("GET", str(url))

    def download_url(self, url: str) -> bytes:
        return self._request_bytes("GET", url)

    def abort(self) -> None:
        """Close the socket of the current request."""
        self._gate.abort()

    # --- HTTP plumbing ---

    def _throttle(self) -> None:
        now = self._monotonic()
        wait = MIN_INTERVAL_SEC - (now - self._last_request_at)
        if wait > 0:
            self._sleep(wait)
            now = self._monotonic()
        self._last_request_at = now

    def _build_url(self, path: str, params: list[tuple[str, str]] | None) -> str:
        if path.startswith("http"):
            url = path
            qs = list(params or [])
        else:
            url = f"{self.api_base}{path}"
            qs = list(params or [])
            qs.append(("api_token", self.api_token))
        if qs:
            url = f"{url}?{urllib.parse.urlencode(qs)}"
        return url

    def _headers(self, accept: str) -> dict[str, str]:
        return {
            "User-Agent": _user_agent(),
            "Accept": accept,
        }

    def _do_request(
        self, method: str, url: str, *, accept: str
    ) -> tuple[int, dict[str, str], bytes]:
        method_u = method.upper()
        req = urllib.request.Request(
            url, headers=self._headers(accept), method=method_u
        )
        self._gate.reset()
        self._throttle()
        status, hdrs, raw = self._do_http(req)
        if status == 429:
            retry_after = hdrs.get("Retry-After") or hdrs.get("retry-after")
            delay = parse_retry_after(retry_after, fallback=1.0)
            logger.debug("HTTP 429 — sleep %s then retry once", delay)
            self._sleep(delay)
            self._throttle()
            req2 = urllib.request.Request(
                url, headers=self._headers(accept), method=method_u
            )
            status, hdrs, raw = self._do_http(req2)
            if status == 429:
                raise OkdeskApiError(
                    "Okdesk HTTP 429: слишком много запросов", status=429
                )
        logger.debug(
            "HTTP %s %s -> %s (%s bytes)", method_u, url, status, len(raw) if raw else 0
        )
        return status, hdrs, raw

    def _do_http(
        self, req: urllib.request.Request
    ) -> tuple[int, dict[str, str], bytes]:
        last_exc: Exception | None = None
        for attempt in range(NETWORK_ATTEMPTS):
            if self._gate.aborted:
                raise OkdeskCancelled()
            try:
                with open_request(
                    req,
                    timeout=SOCKET_TIMEOUT_SEC,
                    context=self._ctx,
                    gate=self._gate,
                ) as resp:
                    raw = resp.read()
                    headers = {str(k): str(v) for k, v in resp.headers.items()}
                    return int(resp.getcode() or 200), headers, raw
            except urllib.error.HTTPError as exc:
                raw = exc.read()
                headers = {
                    str(k): str(v)
                    for k, v in (exc.headers.items() if exc.headers else [])
                }
                return int(exc.code), headers, raw
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                if self._gate.aborted:
                    raise OkdeskCancelled() from exc
                if not isinstance(exc, urllib.error.URLError):
                    exc = urllib.error.URLError(exc)
                last_exc = exc
                if attempt + 1 < NETWORK_ATTEMPTS:
                    logger.debug("network error, retry: %s", exc)
                    self._sleep(1.0)
        reason = getattr(last_exc, "reason", None) or "недоступна"
        raise OkdeskApiError(f"Сеть Okdesk: {reason}") from last_exc

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: list[tuple[str, str]] | None = None,
    ) -> Any:
        url = self._build_url(path, params)
        status, _headers, raw = self._do_request(
            method, url, accept="application/json"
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
        status, _headers, raw = self._do_request(method, url, accept="*/*")
        if status >= 400:
            raise OkdeskApiError(f"Okdesk HTTP {status}", status=status)
        return raw


USER_AGENT = _user_agent()
