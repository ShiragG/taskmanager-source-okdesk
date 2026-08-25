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
    map_priority,
    normalize_base_url,
)
from okdesk_source.plugin import Plugin, SourceModuleError


SIGN_IN_HTML = (
    "<html><head>"
    '<meta name="csrf-token" content="csrf-abc">'
    "</head><body>"
    '<form action="/users/sign_in">'
    '<input name="authenticity_token" value="csrf-abc">'
    '<input name="user[email]">'
    '<input name="user[password]">'
    "</form></body></html>"
)

DASHBOARD_HTML = "<html><body>Кабинет</body></html>"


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
        "https://pkz.okdesk.ru/",
        monotonic=clock.monotonic,
        sleeper=clock.sleep,
    )


def test_normalize_base_url_strips_slash():
    assert normalize_base_url("https://pkz.okdesk.ru/") == "https://pkz.okdesk.ru"
    assert normalize_base_url("pkz.okdesk.ru") == "https://pkz.okdesk.ru"


def test_map_priority():
    assert map_priority("low") == 10
    assert map_priority("normal") == 5
    assert map_priority("high") == 2
    assert map_priority("critical") == 0
    assert map_priority({"code": "high"}) == 2
    assert map_priority("unknown") == 5
    assert map_priority(None) == 5


def test_issue_link():
    name, url = issue_link("https://pkz.okdesk.ru", 153)
    assert name == "Okdesk"
    assert url == "https://pkz.okdesk.ru/issues/153"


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


def test_extract_csrf():
    assert extract_csrf(SIGN_IN_HTML) == "csrf-abc"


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
    plugin.set_settings({"base_url": "https://pkz.okdesk.ru/"})
    assert plugin._base_url == "https://pkz.okdesk.ru"


def test_sign_in_posts_csrf_and_credentials():
    client = _client()
    calls: list[tuple[str, str]] = []

    def fake_http(req):
        method = req.get_method()
        url = req.full_url
        calls.append((method, url))
        assert "/api/v1/" not in url
        if method == "GET" and url.endswith("/users/sign_in"):
            return 200, {"Content-Type": "text/html"}, SIGN_IN_HTML.encode(), url
        if method == "POST" and url.endswith("/users/sign_in"):
            body = req.data.decode("utf-8")
            assert "authenticity_token=csrf-abc" in body
            assert "user%5Bemail%5D=user%40ex.com" in body or "user[email]" in body
            assert "secret" in body
            return (
                200,
                {"Content-Type": "text/html"},
                DASHBOARD_HTML.encode(),
                "https://pkz.okdesk.ru/issues",
            )
        raise AssertionError(f"unexpected {method} {url}")

    with patch.object(client, "_do_http", side_effect=fake_http):
        client.sign_in("user@ex.com", "secret")
    assert client.has_session
    assert [c[0] for c in calls] == ["GET", "POST"]


def test_sign_in_two_factor_errors():
    client = _client()

    def fake_http(req):
        html = (
            SIGN_IN_HTML.replace("</form>", '<input name="user[otp]"></form>')
        )
        return 200, {"Content-Type": "text/html"}, html.encode(), req.full_url

    with patch.object(client, "_do_http", side_effect=fake_http):
        with pytest.raises(OkdeskApiError, match="второй фактор"):
            client.sign_in("u", "p")


def test_throttle_waits_500ms_across_three_requests():
    clock = _Clock()
    client = _client(clock)

    def fake_http(req):
        return 200, {"Content-Type": "application/json"}, b"[]", req.full_url

    with patch.object(client, "_do_http", side_effect=fake_http):
        client.list_statuses()
        client.list_priorities()
        client.list_issues(page=1)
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


def test_list_statuses_default_selected_via_plugin():
    plugin = Plugin()
    plugin.set_settings({"base_url": "https://pkz.okdesk.ru"})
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
    plugin.set_settings({"base_url": "https://pkz.okdesk.ru"})
    plugin._login = "u"
    plugin._password = "p"
    plugin._client = _client()
    plugin._client._authenticated = True
    rows = [{"code": "opened", "name": "Открыта"}]
    with patch.object(plugin._client, "list_statuses", return_value=rows):
        options = plugin.list_statuses()
    assert options[0].default_selected is False


def test_get_item_maps_fields():
    plugin = Plugin()
    plugin.set_settings({"base_url": "https://pkz.okdesk.ru"})
    plugin._login = "u"
    plugin._password = "p"
    plugin._client = _client()
    plugin._client._authenticated = True
    issue = {
        "id": 153,
        "title": "Тема",
        "description": "Текст",
        "priority": {"code": "critical", "name": "Критичный"},
        "status": {"code": "opened", "name": "Открыта"},
        "attachments": [
            {"id": 8, "attachment_file_name": "photo.jpg"},
        ],
    }
    comments = [
        {
            "id": 1,
            "content": "комментарий не в описание",
            "attachments": [{"id": 9, "attachment_file_name": "note.txt"}],
        }
    ]
    with (
        patch.object(plugin._client, "get_issue", return_value=issue),
        patch.object(plugin._client, "list_comments", return_value=comments),
    ):
        draft = plugin.get_item("153")
    assert draft.number == "153"
    assert draft.external_id == "153"
    assert draft.priority == 0
    assert draft.description == "Тема\n\nТекст"
    assert "комментарий" not in draft.description
    assert draft.links[0] == ("Okdesk", "https://pkz.okdesk.ru/issues/153")
    names = {f.name for f in draft.files}
    assert names == {"photo.jpg", "note.txt"}
    assert draft.source_status_id == "opened"
    assert draft.source_status_label == "Открыта"


def test_download_skips_existing(tmp_path: Path):
    plugin = Plugin()
    plugin.set_settings({"base_url": "https://pkz.okdesk.ru"})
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
        patch.object(plugin._client, "list_comments", return_value=[]),
        patch.object(plugin._client, "download_attachment", return_value=b"data"),
    ):
        saved = plugin.download_files("1", str(tmp_path), existing_names=["keep.txt"])
    assert saved == ["new.bin"]
    assert (tmp_path / "new.bin").read_bytes() == b"data"


def test_cabinet_paths_never_hit_api_v1():
    client = _client()
    urls: list[str] = []

    def fake_http(req):
        urls.append(req.full_url)
        return 200, {"Content-Type": "application/json"}, b"[]", req.full_url

    with patch.object(client, "_do_http", side_effect=fake_http):
        client.list_statuses()
        client.list_priorities()
        client.list_issues(page=1, status_filters=["opened"])
    assert urls
    assert all("/api/v1/" not in u for u in urls)
    assert any("/issues/statuses" in u for u in urls)
    assert any("status_codes" in u for u in urls)


def test_plugin_manifest_fields():
    from okdesk_source.client import USER_AGENT

    p = Plugin()
    assert p.id == "okdesk"
    assert p.api_version.startswith("1")
    assert p.display_name == "Okdesk"
    assert p.version == module_version()
    assert module_version() in USER_AGENT
    assert USER_AGENT.startswith("taskmanager-source-okdesk/")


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
