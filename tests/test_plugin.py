from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from okdesk_source.client import (
    MIN_INTERVAL_SEC,
    OkdeskApiError,
    OkdeskClient,
    extract_csrf,
)
from okdesk_source.manifest import module_version
from okdesk_source.mapping import (
    default_selected_for_statuses,
    description_from_issue,
    issue_link,
    map_priorities_from_catalog,
    map_priority,
    normalize_base_url,
)
from okdesk_source.plugin import Plugin, SourceModuleError


SPA_SIGN_IN_HTML = (
    '<!doctype html><html><head><meta charset="utf-8"/>'
    '<meta name="csrf-token"/>'
    '<script src="/assets/packs/js/auth_spa.js"></script>'
    "</head><body><div id=\"root\"></div></body></html>"
)

ISSUES_HTML = (
    "<html><head>"
    '<meta name="csrf-token" content="csrf-after-login">'
    "</head><body></body></html>"
)

AUTH_LAYOUT = {
    "csrfToken": "csrf-from-layout",
    "accountInfo": {"title": "Example", "locale": "ru"},
    "policy": {},
}

SESSION_OK = {"redirect": {"redirect_path": "https://example.okdesk.ru/"}}

STATUSES_JSONAPI = {
    "collection": [
        {
            "id": "1",
            "type": "issueStatus",
            "attributes": {
                "code": "opened",
                "name": "Открыта",
                "final": False,
                "position": 1,
            },
        },
        {
            "id": "2",
            "type": "issueStatus",
            "attributes": {
                "code": "closed",
                "name": "Закрыта",
                "final": True,
                "position": 2,
            },
        },
    ]
}

PRIORITIES_JSONAPI = {
    "collection": [
        {
            "id": "10",
            "type": "priority",
            "attributes": {"code": "1", "name": "Низкий", "position": 1},
        },
        {
            "id": "11",
            "type": "priority",
            "attributes": {"code": "2", "name": "Срочный", "position": 2},
        },
        {
            "id": "12",
            "type": "priority",
            "attributes": {"code": "3", "name": "Критичный", "position": 3},
        },
    ]
}

WORKSPACES_JSONAPI = {
    "data": [
        {
            "id": "1",
            "type": "entityWorkspace",
            "attributes": {"entityType": "issue"},
        }
    ]
}

TABLES_JSONAPI = {
    "records": {
        "data": [
            {
                "id": "153",
                "type": "tableIssue",
                "attributes": {
                    "sequentialId": 42,
                    "title": "Тема списка",
                    "status": {
                        "id": "1",
                        "type": "issueStatus",
                        "attributes": {"code": "opened", "name": "Открыта"},
                    },
                    "priority": {
                        "id": "11",
                        "type": "priority",
                        "attributes": {
                            "code": "2",
                            "name": "Срочный",
                            "position": 2,
                        },
                    },
                },
            }
        ]
    }
}

ISSUE_CARD_JSONAPI = {
    "data": {
        "id": "153",
        "type": "issue",
        "attributes": {
            "sequentialId": 42,
            "title": "Тема",
            "description": "Текст заявки",
            "status": {
                "id": "1",
                "type": "issueStatus",
                "attributes": {"code": "opened", "name": "Открыта"},
            },
            "priority": {
                "id": "11",
                "type": "priority",
                "attributes": {"code": "2", "name": "Срочный", "position": 2},
            },
        },
    }
}

ATTACHMENTS_JSONAPI = {
    "data": [
        {
            "id": "8",
            "type": "attachment",
            "attributes": {"fileName": "photo.jpg"},
        }
    ]
}

HISTORY_JSONAPI = {
    "collection": [
        {
            "id": "90",
            "type": "historyEvent",
            "attributes": {
                "attachments": [
                    {"id": "9", "fileName": "note.txt"},
                ]
            },
        }
    ]
}


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _client(clock: _Clock | None = None) -> OkdeskClient:
    clock = clock or _Clock()
    return OkdeskClient(
        "https://example.okdesk.ru/",
        monotonic=clock.monotonic,
        sleeper=clock.sleep,
    )


def _json(payload: object) -> bytes:
    return json.dumps(payload).encode("utf-8")


def _header(headers: dict[str, str], name: str) -> str | None:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None


def _cabinet_http(calls: list[tuple[str, str, bytes | None, dict[str, str]]]):
    def fake_http(req):
        method = req.get_method()
        url = req.full_url
        headers = {str(k): str(v) for k, v in req.header_items()}
        calls.append((method, url, req.data, headers))
        assert "/api/v1/" not in url
        if method in ("PATCH", "PUT", "DELETE") and "entity_workspaces" in url:
            raise AssertionError(f"must not write filters: {method} {url}")
        if method == "GET" and url.endswith("/users/sign_in"):
            return 200, {"Content-Type": "text/html"}, SPA_SIGN_IN_HTML.encode(), url
        if method == "GET" and "/web_api/layouts/auth" in url:
            return 200, {"Content-Type": "application/json"}, _json(AUTH_LAYOUT), url
        if method == "POST" and url.endswith("/web_api/sessions"):
            return 200, {"Content-Type": "application/json"}, _json(SESSION_OK), url
        if method == "GET" and url.rstrip("/").endswith("/issues") and "view_types" not in url:
            return 200, {"Content-Type": "text/html"}, ISSUES_HTML.encode(), url
        if method == "GET" and "/collections/issue_statuses" in url:
            return 200, {"Content-Type": "application/json"}, _json(STATUSES_JSONAPI), url
        if method == "GET" and "/collections/priorities" in url:
            return 200, {"Content-Type": "application/json"}, _json(PRIORITIES_JSONAPI), url
        if method == "GET" and "/entity_workspaces" in url:
            return 200, {"Content-Type": "application/json"}, _json(WORKSPACES_JSONAPI), url
        if method == "GET" and "/issues/view_types/tables" in url:
            return 200, {"Content-Type": "application/json"}, _json(TABLES_JSONAPI), url
        path = url.split("?", 1)[0]
        if method == "GET" and path.endswith("/issues/42/attachments"):
            return 200, {"Content-Type": "application/json"}, _json(ATTACHMENTS_JSONAPI), url
        if method == "GET" and path.endswith("/issues/153"):
            return 200, {"Content-Type": "application/json"}, _json(ISSUE_CARD_JSONAPI), url
        if method == "GET" and path.endswith("/issues/153/attachments"):
            return 200, {"Content-Type": "application/json"}, _json(ATTACHMENTS_JSONAPI), url
        if method == "GET" and path.endswith("/issues/42"):
            return 406, {"Content-Type": "text/html"}, b"404 page not found", url
        if method == "GET" and "/history_events" in url:
            return 200, {"Content-Type": "application/json"}, _json(HISTORY_JSONAPI), url
        raise AssertionError(f"unexpected {method} {url}")

    return fake_http


def test_normalize_base_url_strips_slash():
    assert normalize_base_url("https://example.okdesk.ru/") == "https://example.okdesk.ru"
    assert normalize_base_url("example.okdesk.ru") == "https://example.okdesk.ru"


def test_map_priority_english_fallback():
    assert map_priority("low") == 10
    assert map_priority("normal") == 5
    assert map_priority("high") == 2
    assert map_priority("critical") == 0
    assert map_priority({"code": "high"}) == 2
    assert map_priority("unknown") == 5
    assert map_priority(None) == 5


def test_map_priorities_from_catalog_by_position():
    mapped = map_priorities_from_catalog(
        [
            {"code": "1", "name": "Низкий", "position": 1},
            {"code": "2", "name": "Срочный", "position": 2},
            {"code": "3", "name": "Критичный", "position": 3},
        ]
    )
    assert mapped["1"] == 10
    assert mapped["3"] == 0
    assert mapped["2"] == 5


def test_issue_link():
    name, url = issue_link("https://example.okdesk.ru", 42)
    assert name == "Okdesk"
    assert url == "https://example.okdesk.ru/issues/42"


def test_description_title_and_body_without_comments():
    text = description_from_issue(
        {
            "title": "Тема",
            "description": "Текст заявки",
            "comments": [{"content": "не должно попасть"}],
        }
    )
    assert text == "Тема\n\nТекст заявки"
    assert "не должно" not in text


def test_default_selected_non_final_only_when_final_present():
    rows = [
        {"code": "opened", "name": "Открыта", "final": False},
        {"code": "closed", "name": "Закрыта", "final": True},
    ]
    selected = default_selected_for_statuses(rows)
    assert selected["opened"] is True
    assert selected["closed"] is False


def test_default_selected_none_without_final_flag():
    rows = [
        {"code": "opened", "name": "Открыта"},
        {"code": "closed", "name": "Закрыта"},
    ]
    selected = default_selected_for_statuses(rows)
    assert selected == {"opened": False, "closed": False}


def test_extract_csrf_from_filled_meta():
    assert extract_csrf(ISSUES_HTML) == "csrf-after-login"


def test_extract_csrf_empty_spa_meta_raises():
    with pytest.raises(OkdeskApiError):
        extract_csrf(SPA_SIGN_IN_HTML)


def test_set_settings_without_url_raises():
    plugin = Plugin()
    with pytest.raises(SourceModuleError, match="URL"):
        plugin.set_settings({})
    with pytest.raises(SourceModuleError, match="URL"):
        plugin.set_settings({"base_url": "  "})
    with pytest.raises(SourceModuleError, match="URL"):
        plugin.configure(login="u", password="p")


def test_set_settings_normalizes_url():
    plugin = Plugin()
    plugin.set_settings({"base_url": "https://example.okdesk.ru/"})
    assert plugin._base_url == "https://example.okdesk.ru"


def test_sign_in_uses_spa_layouts_auth_and_web_api_sessions():
    client = _client()
    calls: list[tuple[str, str, bytes | None, dict[str, str]]] = []

    with patch.object(client, "_do_http", side_effect=_cabinet_http(calls)):
        client.sign_in("user", "secret")
    assert client.has_session

    methods_urls = [(m, u) for m, u, _b, _h in calls]
    assert methods_urls[0][0] == "GET" and methods_urls[0][1].endswith("/users/sign_in")
    assert methods_urls[1][0] == "GET" and "/web_api/layouts/auth" in methods_urls[1][1]
    assert methods_urls[2] == ("POST", "https://example.okdesk.ru/web_api/sessions")
    assert any(m == "GET" and u.rstrip("/").endswith("/issues") for m, u in methods_urls)
    assert all(not u.endswith("/users/sign_in") or m == "GET" for m, u in methods_urls)

    post_headers = calls[2][3]
    post_body = json.loads(calls[2][2].decode("utf-8"))
    assert post_body == {
        "user": {"login": "user", "password": "secret", "remember_me": False}
    }
    assert _header(post_headers, "X-CSRF-Token") == "csrf-from-layout"
    assert _header(post_headers, "Content-Type") == "application/json"
    assert _header(post_headers, "Accept") == "application/json"
    assert _header(post_headers, "ResponseFormat") == "serialized_object"
    assert _header(post_headers, "X-Requested-With") == "XMLHttpRequest"
    ua = _header(post_headers, "User-Agent") or ""
    assert "Chrome" in ua
    assert "taskmanager-source-okdesk" not in ua


def test_sign_in_two_factor_errors():
    client = _client()

    def fake_http(req):
        url = req.full_url
        if req.get_method() == "GET" and url.endswith("/users/sign_in"):
            return 200, {"Content-Type": "text/html"}, SPA_SIGN_IN_HTML.encode(), url
        if "/web_api/layouts/auth" in url:
            return 200, {"Content-Type": "application/json"}, _json(AUTH_LAYOUT), url
        if url.endswith("/web_api/sessions"):
            payload = {"redirect": {"redirect_path": "/web_api/otp/sessions/new"}}
            return 200, {"Content-Type": "application/json"}, _json(payload), url
        raise AssertionError(url)

    with patch.object(client, "_do_http", side_effect=fake_http):
        with pytest.raises(OkdeskApiError, match="второй фактор"):
            client.sign_in("u", "p")


def test_throttle_waits_500ms_across_three_requests():
    clock = _Clock()
    client = _client(clock)
    calls: list[tuple[str, str, bytes | None, dict[str, str]]] = []

    with patch.object(client, "_do_http", side_effect=_cabinet_http(calls)):
        client.list_statuses()
        client.list_priorities()
        client.list_statuses()
    assert len(clock.sleeps) == 2
    assert clock.sleeps[0] == pytest.approx(MIN_INTERVAL_SEC)
    assert clock.sleeps[1] == pytest.approx(MIN_INTERVAL_SEC)
    assert sum(clock.sleeps) >= MIN_INTERVAL_SEC


def test_429_retries_once_then_errors():
    clock = _Clock()
    client = _client(clock)
    hits = {"n": 0}

    def fake_http(req):
        hits["n"] += 1
        return 429, {"Retry-After": "2"}, b"slow", req.full_url

    with patch.object(client, "_do_http", side_effect=fake_http):
        with pytest.raises(OkdeskApiError, match="429"):
            client.list_statuses()
    assert hits["n"] == 2
    assert 2.0 in clock.sleeps


def test_list_statuses_reads_jsonapi_collection():
    client = _client()
    calls: list[tuple[str, str, bytes | None, dict[str, str]]] = []
    with patch.object(client, "_do_http", side_effect=_cabinet_http(calls)):
        rows = client.list_statuses()
    assert any("/collections/issue_statuses" in u for _m, u, _b, _h in calls)
    assert any("page=1" in u for _m, u, _b, _h in calls)
    assert not any("/issues/statuses" in u for _m, u, _b, _h in calls)
    by_code = {row["code"]: row for row in rows}
    assert by_code["opened"]["name"] == "Открыта"
    assert by_code["opened"]["final"] is False
    assert by_code["closed"]["final"] is True


def test_list_statuses_redirect_is_error_not_empty():
    client = _client()

    def fake_http(req):
        payload = {"redirect": {"redirect_path": "/issues"}}
        return 200, {"Content-Type": "application/json"}, _json(payload), req.full_url

    with patch.object(client, "_do_http", side_effect=fake_http):
        with pytest.raises(OkdeskApiError, match="redirect"):
            client.list_statuses()


def test_list_statuses_paginates_until_last_page():
    client = _client()
    calls: list[str] = []

    def fake_http(req):
        url = req.full_url
        calls.append(url)
        if "page=1" in url:
            payload = {"collection": [], "is_last_page": False}
        elif "page=2" in url:
            payload = {
                "collection": [
                    {
                        "id": "3",
                        "type": "issueStatus",
                        "attributes": {"name": "В работе", "final": False},
                    }
                ],
                "is_last_page": True,
            }
        else:
            raise AssertionError(url)
        return 200, {"Content-Type": "application/json"}, _json(payload), url

    with patch.object(client, "_do_http", side_effect=fake_http):
        rows = client.list_statuses()
    assert len(calls) == 2
    assert "page=1" in calls[0]
    assert "page=2" in calls[1]
    assert rows[0]["id"] == "3"
    assert rows[0]["name"] == "В работе"
    assert not rows[0].get("code")


def test_plugin_list_statuses_uses_id_when_code_missing():
    plugin = Plugin()
    plugin.set_settings({"base_url": "https://example.okdesk.ru"})
    plugin._login = "u"
    plugin._password = "p"
    plugin._client = _client()
    plugin._client._authenticated = True
    rows = [{"id": "7", "name": "Прочее", "final": False}]
    with patch.object(plugin._client, "list_statuses", return_value=rows):
        options = plugin.list_statuses()
    assert len(options) == 1
    assert options[0].id == "7"
    assert options[0].label == "Прочее"
    assert options[0].default_selected is True


def test_list_issues_uses_workspace_tab_and_records_data():
    client = _client()
    calls: list[tuple[str, str, bytes | None, dict[str, str]]] = []
    with patch.object(client, "_do_http", side_effect=_cabinet_http(calls)):
        rows = client.list_issues(page=1)
    urls = [u for _m, u, _b, _h in calls]
    assert any("/entity_workspaces" in u and "entity_type=issue" in u for u in urls)
    tables = [u for u in urls if "/issues/view_types/tables" in u]
    assert tables
    assert "entity_id=1" in tables[0]
    assert "page=1" in tables[0]
    assert all(m == "GET" for m, _u, _b, _h in calls)
    assert rows[0]["id"] == "153"
    assert rows[0]["sequentialId"] == 42
    assert rows[0]["title"] == "Тема списка"
    assert rows[0]["status"]["code"] == "opened"


def test_list_issues_without_entity_id_is_not_used():
    client = _client()
    calls: list[tuple[str, str, bytes | None, dict[str, str]]] = []
    with patch.object(client, "_do_http", side_effect=_cabinet_http(calls)):
        client.list_issues(page=1)
    tables = [u for _m, u, _b, _h in calls if "/issues/view_types/tables" in u]
    assert tables
    assert all("entity_id=" in u for u in tables)


def test_refuses_to_write_entity_workspace_filters():
    client = _client()
    with pytest.raises(OkdeskApiError, match="фильтр"):
        client._request("PATCH", "/entity_workspaces/1")
    with pytest.raises(OkdeskApiError, match="фильтр"):
        client._request("DELETE", "/entity_workspaces/1")


def test_get_issue_unwraps_jsonapi_card():
    client = _client()
    calls: list[tuple[str, str, bytes | None, dict[str, str]]] = []
    with patch.object(client, "_do_http", side_effect=_cabinet_http(calls)):
        issue = client.get_issue("153")
    assert issue["id"] == "153"
    assert issue["sequentialId"] == 42
    assert issue["title"] == "Тема"
    assert issue["description"] == "Текст заявки"
    assert issue["status"]["code"] == "opened"
    assert not any("/issues/view_types/tables" in u for _m, u, _b, _h in calls)


@pytest.mark.parametrize("status", [406, 404])
def test_get_issue_resolves_sequential_id_after_html_route(status: int):
    client = _client()
    calls: list[tuple[str, str, bytes | None, dict[str, str]]] = []
    inner = _cabinet_http(calls)

    def fake_http(req):
        path = req.full_url.split("?", 1)[0]
        if req.get_method() == "GET" and path.endswith("/issues/42"):
            calls.append((req.get_method(), req.full_url, req.data, {str(k): str(v) for k, v in req.header_items()}))
            return status, {"Content-Type": "text/html"}, b"404 page not found", req.full_url
        return inner(req)

    with patch.object(client, "_do_http", side_effect=fake_http):
        issue = client.get_issue("42")
    assert issue["id"] == "153"
    assert issue["sequentialId"] == 42
    urls = [u.split("?", 1)[0] for _m, u, _b, _h in calls]
    assert any(u.endswith("/issues/42") for u in urls)
    assert any("/issues/view_types/tables" in u for _m, u, _b, _h in calls)
    assert any(u.endswith("/issues/153") for u in urls)
    assert all(m == "GET" for m, _u, _b, _h in calls)


def test_get_item_resolves_sequential_number():
    plugin = Plugin()
    plugin.set_settings({"base_url": "https://example.okdesk.ru"})
    plugin._login = "u"
    plugin._password = "p"
    plugin._client = _client()
    plugin._client._authenticated = True
    calls: list[tuple[str, str, bytes | None, dict[str, str]]] = []
    with patch.object(plugin._client, "_do_http", side_effect=_cabinet_http(calls)):
        draft = plugin.get_item("42")
    assert draft.external_id == "153"
    assert draft.number == "42"
    assert draft.links[0] == ("Okdesk", "https://example.okdesk.ru/issues/42")
    assert any("/issues/view_types/tables" in u for _m, u, _b, _h in calls)
    assert any(u.split("?", 1)[0].endswith("/issues/153") for _m, u, _b, _h in calls)


def test_list_statuses_default_selected_via_plugin():
    plugin = Plugin()
    plugin.set_settings({"base_url": "https://example.okdesk.ru"})
    plugin._login = "u"
    plugin._password = "p"
    plugin._client = _client()
    plugin._client._authenticated = True
    rows = [
        {"code": "opened", "name": "Открыта", "final": False},
        {"code": "closed", "name": "Закрыта", "final": True},
    ]
    with patch.object(plugin._client, "list_statuses", return_value=rows):
        options = plugin.list_statuses()
    by_id = {o.id: o for o in options}
    assert by_id["opened"].default_selected is True
    assert by_id["closed"].default_selected is False


def test_list_statuses_no_final_selects_none():
    plugin = Plugin()
    plugin.set_settings({"base_url": "https://example.okdesk.ru"})
    plugin._login = "u"
    plugin._password = "p"
    plugin._client = _client()
    plugin._client._authenticated = True
    rows = [{"code": "opened", "name": "Открыта"}]
    with patch.object(plugin._client, "list_statuses", return_value=rows):
        options = plugin.list_statuses()
    assert options[0].default_selected is False


def test_plugin_list_priorities_maps_by_catalog_position():
    plugin = Plugin()
    plugin.set_settings({"base_url": "https://example.okdesk.ru"})
    plugin._login = "u"
    plugin._password = "p"
    plugin._client = _client()
    plugin._client._authenticated = True
    rows = [
        {"code": "1", "name": "Низкий", "position": 1},
        {"code": "2", "name": "Срочный", "position": 2},
        {"code": "3", "name": "Критичный", "position": 3},
    ]
    with patch.object(plugin._client, "list_priorities", return_value=rows):
        options = plugin.list_priorities()
    by_id = {o.id: o for o in options}
    assert by_id["1"].mapped_priority == 10
    assert by_id["2"].mapped_priority == 5
    assert by_id["3"].mapped_priority == 0


def test_get_item_maps_fields():
    plugin = Plugin()
    plugin.set_settings({"base_url": "https://example.okdesk.ru"})
    plugin._login = "u"
    plugin._password = "p"
    plugin._client = _client()
    plugin._client._authenticated = True
    issue = {
        "id": 153,
        "sequentialId": 42,
        "title": "Тема",
        "description": "Текст",
        "priority": {"code": "2", "name": "Срочный", "position": 2},
        "status": {"code": "opened", "name": "Открыта"},
        "attachments": [
            {"id": 8, "fileName": "photo.jpg"},
        ],
    }
    comments = [
        {
            "id": 1,
            "content": "комментарий не в описание",
            "attachments": [{"id": 9, "fileName": "note.txt"}],
        }
    ]
    priorities = [
        {"code": "1", "name": "Низкий", "position": 1},
        {"code": "2", "name": "Срочный", "position": 2},
        {"code": "3", "name": "Критичный", "position": 3},
    ]
    with (
        patch.object(plugin._client, "get_issue", return_value=issue),
        patch.object(plugin._client, "list_attachments", return_value=[]),
        patch.object(plugin._client, "list_comments", return_value=comments),
        patch.object(plugin._client, "list_priorities", return_value=priorities),
    ):
        draft = plugin.get_item("153")
    assert draft.number == "42"
    assert draft.external_id == "153"
    assert draft.priority == 5
    assert draft.description == "Тема\n\nТекст"
    assert "комментарий" not in draft.description
    assert draft.links[0] == ("Okdesk", "https://example.okdesk.ru/issues/42")
    names = {f.name for f in draft.files}
    assert names == {"photo.jpg", "note.txt"}
    assert draft.source_status_id == "opened"
    assert draft.source_status_label == "Открыта"


def test_download_skips_existing(tmp_path: Path):
    plugin = Plugin()
    plugin.set_settings({"base_url": "https://example.okdesk.ru"})
    plugin._login = "u"
    plugin._password = "p"
    plugin._client = _client()
    plugin._client._authenticated = True
    (tmp_path / "keep.txt").write_text("x")
    issue = {
        "id": 1,
        "title": "t",
        "description": "d",
        "priority": "normal",
        "attachments": [
            {"id": 1, "attachment_file_name": "keep.txt"},
            {"id": 2, "attachment_file_name": "new.bin"},
        ],
    }
    with (
        patch.object(plugin._client, "get_issue", return_value=issue),
        patch.object(plugin._client, "list_attachments", return_value=[]),
        patch.object(plugin._client, "list_comments", return_value=[]),
        patch.object(plugin._client, "download_attachment", return_value=b"data"),
    ):
        saved = plugin.download_files("1", str(tmp_path), existing_names=["keep.txt"])
    assert saved == ["new.bin"]
    assert (tmp_path / "new.bin").read_bytes() == b"data"


def test_cabinet_paths_never_hit_api_v1():
    client = _client()
    calls: list[tuple[str, str, bytes | None, dict[str, str]]] = []
    with patch.object(client, "_do_http", side_effect=_cabinet_http(calls)):
        client.list_statuses()
        client.list_priorities()
        client.list_issues(page=1, status_filters=["opened"])
    urls = [u for _m, u, _b, _h in calls]
    assert urls
    assert all("/api/v1/" not in u for u in urls)
    assert any("/collections/issue_statuses" in u for u in urls)
    assert any("/collections/priorities" in u for u in urls)
    assert not any("/issues/statuses" in u for u in urls)
    assert not any("/issues/list" in u for u in urls)
    assert not any("status_codes" in u for u in urls)


def test_plugin_manifest_fields():
    from okdesk_source.client import USER_AGENT

    p = Plugin()
    assert p.id == "okdesk"
    assert p.api_version.startswith("1")
    assert p.display_name == "Okdesk"
    assert p.version == module_version()
    assert "Chrome" in USER_AGENT
    assert "taskmanager-source-okdesk" not in USER_AGENT


def test_build_zip_contains_plugin_json(tmp_path: Path):
    from scripts.build_zip import build_zip

    out = tmp_path / "okdesk.zip"
    build_zip(out)
    import zipfile

    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        assert "plugin.json" in names
        assert any(n.startswith("okdesk_source/") for n in names)
        manifest = json.loads(zf.read("plugin.json"))
        assert manifest["id"] == "okdesk"
        assert manifest["api_version"] == "1"
        assert manifest["settings"][0]["key"] == "base_url"
        assert manifest.get("update", {}).get("asset_name") == (
            "taskmanager-source-okdesk.zip"
        )
