# taskmanager-source-okdesk

Source module «Okdesk» for [TaskManager](https://github.com/ShiragG/TaskManager).
Talks to the company Okdesk account (`https://pkz.okdesk.ru`) via REST API v1 with a single `?api_token=<token>` (token auth, no login/password).

## Version

**Single source of truth:** `plugin.json` → `version`.

When you change module behaviour or the host contract surface, **bump `version` in `plugin.json`**.
`User-Agent`, runtime `Plugin.version`, and the package metadata in `pyproject.toml` (via hatch) all read that field — do not set a separate version elsewhere.

## Build zip

```bash
python scripts/build_zip.py
# → dist/taskmanager-source-okdesk.zip
```

Install into TaskManager: Settings → modules → GitHub URL `https://github.com/ShiragG/taskmanager-source-okdesk` → download, or copy the zip to `modules/okdesk.zip`. On the module card choose the **Токен** auth method and paste the api token (the account URL is fixed).

## Tests

```bash
uv sync --group dev
uv run pytest -q
```

## Contract

`plugin.json` `api_version` major must match TaskManager host (`1`).
No dependency on the `taskmanager` package.
HTTP is stdlib `urllib` only (frozen host cannot load native extensions from the zip).
