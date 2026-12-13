from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from okdesk_source.client import (
    MIN_INTERVAL_SEC,
    OkdeskApiError,
    OkdeskCancelled,
    OkdeskClient,
)
from okdesk_source.manifest import module_version
from okdesk_source.mapping import (
    default_selected_for_statuses,
    description_from_issue,
    html_to_plain,
    issue_link,
    map_priorities_from_catalog,
    map_priority,
    normalize_base_url,
)
from okdesk_source.plugin import Plugin, SourceModuleError

TOKEN = "tok"
BASE = "https://example.okdesk.ru"

STATUSES = [
    {"code": "opened", "name": "Открыта", "color": "#ff8522", "final": False},
    {"code": "closed", "name": "Закрыта", "color": "#8e9eb3", "final": True},
]

PRIORITIES = [
    {"code": "low", "name": "Низкий", "position": 1, "default": True},
    {"code": "normal", "name": "Обычный", "position": 2, "default": False},
    {"code": "high", "name": "Высокий", "position": 3, "default": False},
]

ISSUES_LIST = [
    {
        "id": 153,
        "title": "Требуется мастер на выезд",
        "status": {"code": "opened", "name": "Открыта", "color": "#ff8522"},
        "priority": {"code": "low", "name": "Низкий", "color": "#8e9eb3"},
    }
]

ISSUE_CARD = {
    "id": 153,
    "title": "Тема",
    "description": "<p>Текст заявки</p>",
    "status": {"code": "opened", "name": "Открыта"},
    "priority": {"code": "high", "name": "Высокий"},
    "attachments": [{"id": 8, "attachment_file_name": "photo.jpg"}],
}

COMMENTS = [
    {
        "id": 1,
        "content": "<p>Комментарий инженера</p>",
        "public": False,
        "published_at": "2018-12-24T14:38:43.442+03:00",
        "attachments": [{"id": 9, "attachment_file_name": "note.txt"}],
        "author": {"id": 15, "name": "Иванов Виталий", "type": "employee"},
    }
]

ATTACHMENT = {
    "id": 8,
    "attachment_file_name": "photo.jpg",
    "attachment_url": "https://static.okdesk.ru/photo.jpg",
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
        TOKEN, BASE, monotonic=clock.monotonic, sleeper=clock.sleep
    )


def _json(payload: object) -> bytes:
    return json.dumps(payload).encode("utf-8")


def _api_http(calls: list[str]):
    def fake_http(req):
        url = req.full_url
        calls.append(url)
        method = req.get_method()
        if url.startswith("https://static.okdesk.ru/"):
            return 200, {"Content-Type": "application/octet-stream"}, b"BINARY"
        assert method == "GET", method
        assert "api_token=tok" in url, url
        path = url.split("?", 1)[0]
        if path.endswith("/issues/statuses/"):
            return 200, {"Content-Type": "application/json"}, _json(STATUSES)
        if path.endswith("/issues/priorities/"):
            return 200, {"Content-Type": "application/json"}, _json(PRIORITIES)
        if path.endswith("/issues/list"):
            return 200, {"Content-Type": "application/json"}, _json(ISSUES_LIST)
        if path.endswith("/issues/153/comments"):
            return 200, {"Content-Type": "application/json"}, _json(COMMENTS)
        if path.endswith("/issues/153/attachments/8"):
            return 200, {"Content-Type": "application/json"}, _json(ATTACHMENT)
        if path.endswith("/issues/153"):
            return 200, {"Content-Type": "application/json"}, _json(ISSUE_CARD)
        raise AssertionError(f"unexpected {method} {url}")

    return fake_http


def _configured_plugin() -> Plugin:
    plugin = Plugin()
    plugin.configure(login="", password="tok", auth_method="token")
    return plugin


# --- mapping ---


def test_normalize_base_url_strips_slash():
    assert normalize_base_url("https://example.okdesk.ru/") == "https://example.okdesk.ru"
    assert normalize_base_url("example.okdesk.ru") == "https://example.okdesk.ru"


def test_map_priority_fallback():
    assert map_priority("low") == 10
    assert map_priority("normal") == 5
    assert map_priority("high") == 2
    assert map_priority("critical") == 0
    assert map_priority({"code": "high"}) == 2
    assert map_priority("unknown") == 5
    assert map_priority(None) == 5


def test_map_priorities_from_catalog_by_position():
    mapped = map_priorities_from_catalog(PRIORITIES)
    assert mapped["low"] == 10
    assert mapped["high"] == 0
    assert mapped["normal"] == 5


def test_html_to_plain_keeps_line_breaks():
    assert html_to_plain("<p>a</p><p>b</p>") == "a\n\nb"
    assert html_to_plain("a<br/>b") == "a\nb"
    assert html_to_plain("<p>a&amp;b</p>") == "a&b"
    assert html_to_plain("") == ""
    assert html_to_plain(None) == ""


def test_issue_link():
    name, url = issue_link("https://example.okdesk.ru", 42)
    assert name == "Okdesk"
    assert url == "https://example.okdesk.ru/issues/42"


def test_description_title_and_html_body_without_comments():
    text = description_from_issue(
        {
            "title": "Тема",
            "description": "<p>Текст</p>",
            "comments": [{"content": "не должно попасть"}],
        }
    )
    assert text == "Тема\n\nТекст"
    assert "не должно" not in text


def test_default_selected_non_final_only_when_final_present():
    selected = default_selected_for_statuses(STATUSES)
    assert selected["opened"] is True
    assert selected["closed"] is False


def test_default_selected_none_without_final_flag():
    rows = [{"code": "opened", "name": "Открыта"}]
    assert default_selected_for_statuses(rows) == {"opened": False}


# --- client ---


def test_client_builds_api_v1_urls_with_token_query():
    client = _client()
    calls: list[str] = []
    with patch.object(client, "_do_http", side_effect=_api_http(calls)):
        client.list_statuses()
        client.list_priorities()
        client.list_issues(page=1, status_filters=["opened"])
    assert any("/api/v1/issues/statuses/" in u for u in calls)
    assert any("/api/v1/issues/priorities/" in u for u in calls)
    assert any("/api/v1/issues/list" in u for u in calls)
    assert all("api_token=tok" in u for u in calls)


def test_list_issues_passes_page_and_status_filters():
    client = _client()
    calls: list[str] = []
    with patch.object(client, "_do_http", side_effect=_api_http(calls)):
        client.list_issues(page=3, status_filters=["opened", "closed"])
    list_url = next(u for u in calls if "/issues/list" in u)
    assert "page%5Bnumber%5D=3" in list_url or "page[number]=3" in list_url
    assert "page[size]=50" in list_url.replace("%5B", "[").replace("%5D", "]")
    assert "status_codes[]=opened" in list_url.replace("%5B", "[").replace("%5D", "]")
    assert "status_codes[]=closed" in list_url.replace("%5B", "[").replace("%5D", "]")


def test_throttle_waits_200ms_across_three_requests():
    clock = _Clock()
    client = _client(clock)
    calls: list[str] = []
    with patch.object(client, "_do_http", side_effect=_api_http(calls)):
        client.list_statuses()
        client.list_priorities()
        client.list_statuses()
    assert len(clock.sleeps) == 2
    assert clock.sleeps[0] == pytest.approx(MIN_INTERVAL_SEC)
    assert clock.sleeps[1] == pytest.approx(MIN_INTERVAL_SEC)
    assert MIN_INTERVAL_SEC == 0.2


def test_network_error_retries_once_with_short_timeout():
    import urllib.error

    from okdesk_source import client as client_mod
    from okdesk_source.client import SOCKET_TIMEOUT_SEC

    client = _client()
    calls: list[float] = []

    def fake_open(req, *, timeout, context, gate):
        calls.append(timeout)
        raise urllib.error.URLError("timed out")

    with patch.object(client_mod, "open_request", side_effect=fake_open):
        with pytest.raises(OkdeskApiError, match="timed out"):
            client.list_statuses()
    assert calls == [SOCKET_TIMEOUT_SEC, SOCKET_TIMEOUT_SEC]
    assert SOCKET_TIMEOUT_SEC == 15


def test_429_retries_once_then_errors():
    clock = _Clock()
    client = _client(clock)
    hits = {"n": 0}

    def fake_http(req):
        hits["n"] += 1
        return 429, {"Retry-After": "2"}, b"slow"

    with patch.object(client, "_do_http", side_effect=fake_http):
        with pytest.raises(OkdeskApiError, match="429"):
            client.list_statuses()
    assert hits["n"] == 2
    assert 2.0 in clock.sleeps


def test_get_issue_and_comments_and_attachment():
    client = _client()
    calls: list[str] = []
    with patch.object(client, "_do_http", side_effect=_api_http(calls)):
        issue = client.get_issue(153)
        comments = client.list_comments(153)
        data = client.download_attachment(153, 8)
    assert issue["id"] == 153
    assert issue["title"] == "Тема"
    assert comments[0]["author"]["name"] == "Иванов Виталий"
    assert data == b"BINARY"
    assert any(u.startswith("https://static.okdesk.ru/") for u in calls)


# --- plugin ---


def test_configure_rejects_non_token_method():
    plugin = Plugin()
    with pytest.raises(SourceModuleError, match="токен"):
        plugin.configure(login="u", password="p", auth_method="password")
    with pytest.raises(SourceModuleError, match="токен"):
        plugin.configure(login="", password="tok")


def test_configure_requires_token():
    plugin = Plugin()
    with pytest.raises(SourceModuleError, match="токен"):
        plugin.configure(login="", password="", auth_method="token")


def test_plugin_list_statuses_uses_code_and_final():
    plugin = _configured_plugin()
    with patch.object(plugin._client, "_do_http", side_effect=_api_http([])):
        options = plugin.list_statuses()
    by_id = {o.id: o for o in options}
    assert by_id["opened"].label == "Открыта"
    assert by_id["opened"].default_selected is True
    assert by_id["closed"].default_selected is False


def test_plugin_list_priorities_maps_by_position():
    plugin = _configured_plugin()
    with patch.object(plugin._client, "_do_http", side_effect=_api_http([])):
        options = plugin.list_priorities()
    by_id = {o.id: o for o in options}
    assert by_id["low"].mapped_priority == 10
    assert by_id["normal"].mapped_priority == 5
    assert by_id["high"].mapped_priority == 0


def test_plugin_list_items():
    plugin = _configured_plugin()
    with patch.object(plugin._client, "_do_http", side_effect=_api_http([])):
        page = plugin.list_items(page=1)
    assert page.items[0].external_id == "153"
    assert page.items[0].title == "Требуется мастер на выезд"
    assert page.items[0].status == "Открыта"
    assert page.has_more is False


def test_get_item_maps_fields_and_history():
    plugin = _configured_plugin()
    with patch.object(plugin._client, "_do_http", side_effect=_api_http([])):
        draft = plugin.get_item("153")
    assert draft.external_id == "153"
    assert draft.number == "153"
    assert draft.description == "Тема\n\nТекст заявки"
    assert draft.links[0] == ("Okdesk", "https://pkz.okdesk.ru/issues/153")
    assert draft.source_status_id == "opened"
    assert draft.source_status_label == "Открыта"
    names = {f.name for f in draft.files}
    assert names == {"photo.jpg", "note.txt"}
    assert len(draft.history) == 1
    entry = draft.history[0]
    assert entry.user_name == "Иванов Виталий"
    assert entry.comment == "Комментарий инженера\n\n[note.txt](note.txt)"
    assert "token=" not in entry.comment
    assert entry.date == "2018-12-24T14:38:43.442+03:00"


def test_history_names_attachment_and_inline_images_without_okdesk_url():
    from okdesk_source.mapping import comment_history_and_inline_images

    text, inline, files = comment_history_and_inline_images(
        '<p>Смотри</p><img src="https://static.okdesk.ru/shot.png?token=short">',
        [{"id": 9, "attachment_file_name": "photo.jpg"}, {"id": 10, "attachment_file_name": "note.txt"}],
    )
    assert "Смотри" in text
    assert "![photo.jpg](photo.jpg)" in text
    assert "![shot.png](shot.png)" in text
    assert "[note.txt](note.txt)" in text
    assert "okdesk.ru" not in text
    assert "token=" not in text
    assert inline == [("https://static.okdesk.ru/shot.png?token=short", "shot.png")]
    assert files == [("9", "photo.jpg"), ("10", "note.txt")]


def test_download_saves_inline_image_under_history_name(tmp_path: Path):
    plugin = _configured_plugin()
    issue = {
        "id": 1,
        "title": "t",
        "description": "d",
        "priority": {"code": "low"},
        "attachments": [],
    }
    comments = [
        {
            "id": 1,
            "content": '<p>Смотри</p><img src="https://static.okdesk.ru/shot.png?token=short">',
            "published_at": "2020-01-01T00:00:00.000+03:00",
            "author": {"name": "Иванов"},
            "attachments": [{"id": 3, "attachment_file_name": "photo.jpg"}],
        }
    ]
    with (
        patch.object(plugin._client, "get_issue", return_value=issue),
        patch.object(plugin._client, "list_comments", return_value=comments),
        patch.object(plugin._client, "download_attachment", return_value=b"PHOTO") as attachment,
        patch.object(plugin._client, "download_url", return_value=b"PNG") as inline,
    ):
        saved = plugin.download_files("1", str(tmp_path))
        draft_comments = plugin._history_from_comments(comments)
    assert saved == ["photo.jpg", "shot.png"]
    assert (tmp_path / "photo.jpg").read_bytes() == b"PHOTO"
    assert (tmp_path / "shot.png").read_bytes() == b"PNG"
    inline.assert_called_once_with("https://static.okdesk.ru/shot.png?token=short")
    assert "![shot.png](shot.png)" in draft_comments[0].comment
    assert "token=" not in draft_comments[0].comment
    assert attachment.called


def test_history_snapshot_saves_comment_file_not_issue_jpg(tmp_path: Path):
    plugin = _configured_plugin()
    comments = [
        {
            "id": 1,
            "content": (
                "<p>Смотри</p>"
                '<img src="https://pkz.okdesk.ru/ckeditor/pictures/5'
                '?token=short&amp;style=original">'
            ),
            "published_at": "2020-01-01T00:00:00.000+03:00",
            "author": {"name": "Иванов"},
            "attachments": [{"id": 9, "attachment_file_name": "note.txt"}],
        }
    ]
    with (
        patch.object(plugin._client, "list_comments", return_value=comments),
        patch.object(
            plugin._client, "download_attachment", return_value=b"NOTE"
        ) as attachment,
        patch.object(plugin._client, "download_url", return_value=b"PNG") as inline,
        patch.object(plugin._client, "get_issue") as issue,
    ):
        saved = plugin.download_history_images("1", str(tmp_path))
    entry = plugin._history_from_comments(comments)[0]
    assert "[note.txt](note.txt)" in entry.comment
    assert "![5.png](5.png)" in entry.comment
    assert "token=" not in entry.comment
    assert saved == ["5.png", "note.txt"]
    assert (tmp_path / "note.txt").read_bytes() == b"NOTE"
    assert (tmp_path / "5.png").read_bytes() == b"PNG"
    assert not (tmp_path / "photo.jpg").exists()
    inline.assert_called_once_with(
        "https://pkz.okdesk.ru/ckeditor/pictures/5?token=short&style=original"
    )
    attachment.assert_called_once_with("1", "9")
    issue.assert_not_called()


def test_second_photo_jpg_is_renamed_in_the_snapshot_and_on_disk(tmp_path: Path):
    plugin = _configured_plugin()
    comments = [
        {
            "id": 1,
            "content": "<p>первый</p>",
            "author": {"name": "А"},
            "attachments": [{"id": 1, "attachment_file_name": "photo.jpg"}],
        },
        {
            "id": 2,
            "content": "<p>второй</p>",
            "author": {"name": "Б"},
            "attachments": [{"id": 2, "attachment_file_name": "photo.jpg"}],
        },
    ]

    def attachment(_issue_id, file_id):
        return b"ONE" if str(file_id) == "1" else b"TWO"

    with (
        patch.object(plugin._client, "list_comments", return_value=comments),
        patch.object(plugin._client, "download_attachment", side_effect=attachment),
    ):
        saved = plugin.download_history_images("1", str(tmp_path))
        history = plugin._history_from_comments(comments)
    assert saved == ["photo.jpg", "photo-2.jpg"]
    assert (tmp_path / "photo.jpg").read_bytes() == b"ONE"
    assert (tmp_path / "photo-2.jpg").read_bytes() == b"TWO"
    assert "![photo.jpg](photo.jpg)" in history[0].comment
    assert "photo-2.jpg" not in history[0].comment
    assert "![photo-2.jpg](photo-2.jpg)" in history[1].comment


def test_byte_download_accepts_any_type_and_json_stays_json():
    client = _client()
    accepted: list[str] = []

    def fake_http(req):
        accepted.append(req.get_header("Accept"))
        url = req.full_url
        if "ckeditor/pictures" in url:
            assert "style=original" in url
            assert "&amp;" not in url
            return 200, {"Content-Type": "image/jpeg"}, b"IMG"
        return _api_http([])(req)

    with patch.object(client, "_do_http", side_effect=fake_http):
        data = client.download_url(
            "https://pkz.okdesk.ru/ckeditor/pictures/5?token=a&style=original"
        )
        client.list_statuses()
    assert data == b"IMG"
    assert accepted == ["*/*", "application/json"]


def test_history_snapshot_skips_an_image_already_in_the_folder(tmp_path: Path):
    plugin = _configured_plugin()
    (tmp_path / "shot.png").write_bytes(b"OLD")
    comments = [
        {
            "content": '<img src="https://static.okdesk.ru/shot.png?token=short">',
            "author": {"name": "Иванов"},
        }
    ]
    with (
        patch.object(plugin._client, "list_comments", return_value=comments),
        patch.object(plugin._client, "download_url") as inline,
    ):
        saved = plugin.download_history_images(
            "1", str(tmp_path), existing_names=["shot.png"]
        )
    assert saved == []
    assert (tmp_path / "shot.png").read_bytes() == b"OLD"
    inline.assert_not_called()


def test_history_snapshot_reports_cancel(tmp_path: Path):
    plugin = _configured_plugin()
    with (
        patch.object(plugin._client, "list_comments", side_effect=OkdeskCancelled()),
        pytest.raises(SourceModuleError) as caught,
    ):
        plugin.download_history_images("1", str(tmp_path))
    assert caught.value.cause is not None
    assert caught.value.cause.cancelled is True


def test_download_skips_existing(tmp_path: Path):
    plugin = _configured_plugin()
    (tmp_path / "photo.jpg").write_text("x")
    issue = {
        "id": 1,
        "title": "t",
        "description": "d",
        "priority": {"code": "low"},
        "attachments": [
            {"id": 1, "attachment_file_name": "photo.jpg"},
            {"id": 2, "attachment_file_name": "new.bin"},
        ],
    }
    with (
        patch.object(plugin._client, "get_issue", return_value=issue),
        patch.object(plugin._client, "list_comments", return_value=[]),
        patch.object(plugin._client, "download_attachment", return_value=b"data"),
    ):
        saved = plugin.download_files(
            "1", str(tmp_path), existing_names=["photo.jpg"]
        )
    assert saved == ["new.bin"]
    assert (tmp_path / "new.bin").read_bytes() == b"data"


# --- manifest / packaging ---


def test_plugin_manifest_fields():
    p = Plugin()
    assert p.id == "okdesk"
    assert p.api_version.startswith("1")
    assert p.display_name == "Okdesk"
    assert p.version == module_version()


def test_manifest_declares_token_auth():
    import json

    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["auth"] == ["token"]
    assert manifest["api_version"] == "1"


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
        assert manifest["auth"] == ["token"]
        assert manifest.get("update", {}).get("asset_name") == (
            "taskmanager-source-okdesk.zip"
        )
