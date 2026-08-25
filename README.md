# taskmanager-source-okdesk

Source module «Okdesk» for [TaskManager](https://github.com/ShiragG/TaskManager).
Talks to a company Okdesk cabinet (`https://company.okdesk.ru`) via a web-cabinet SPA session (login/password + cookies), not official REST `api_token`.

## Version

**Single source of truth:** `plugin.json` → `version`.

When you change module behaviour or the host contract surface, **bump `version` in `plugin.json`**.
`User-Agent`, runtime `Plugin.version`, and the package metadata in `pyproject.toml` (via hatch) all read that field — do not set a separate version elsewhere.

## Build zip

```bash
python scripts/build_zip.py
# → dist/taskmanager-source-okdesk.zip
```

Install into TaskManager: Settings → modules → GitHub URL `https://github.com/ShiragG/taskmanager-source-okdesk` → download, or copy the zip to `modules/okdesk.zip`. Set the company URL on the module card, then login/password.

## Tests

```bash
uv sync --group dev
uv run pytest -q
```

## Contract

`plugin.json` `api_version` major must match TaskManager host (`1`).
No dependency on the `taskmanager` package.
HTTP is stdlib `urllib` only (frozen host cannot load native extensions from the zip).
