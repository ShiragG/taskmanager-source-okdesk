# Okdesk — Source module

Optional Source module for TaskManager that reads Source items from a company Okdesk web cabinet (session login) and maps them to draft Task fields for Import / Refresh from source.

## Language

**Source module** (модуль источника):
This package: an in-process plugin identified as `okdesk`, display name «Okdesk».
_Avoid_: integration, connector, TaskManager plugin host

**Source item** (элемент источника):
An Okdesk issue (`id` and related fields) before Import into TaskManager.
_Avoid_: заявка, Task, ticket

**Cabinet session** (сессия кабинета):
In-memory cookies after SPA login: GET `{base_url}/users/sign_in`, GET `/web_api/layouts/auth` for `csrfToken`, POST `/web_api/sessions` with `{ user: { login, password, remember_me } }`. Not an official REST `api_token`. HTTP User-Agent is a browser Chrome string (QRATOR). Catalog/list/card use cabinet JSON:API (`/collections/issue_statuses`, `/collections/priorities`, `/entity_workspaces`, `/issues/view_types/tables`, `/issues/{id}`) — never `/api/v1/*` and never PATCH/DELETE `entity_workspaces` (saved filters).
_Avoid_: JWT, api_token, REST key, Devise form POST `/users/sign_in`

**Module setting** (настройка модуля):
Non-secret `base_url` from `plugin.json` `settings`; the host stores it in SQLite and calls `set_settings` before `configure`.
_Avoid_: credentials, host-wide Settings

**Credentials** (учётные данные):
Login and password for this Source module. Live cabinet values do not belong in this repository or its tests.
_Avoid_: API token as the field name, real company host, real login, real issue or workspace ids in git

**Draft fields**:
Mapped snapshot for TaskManager: `external_id` = JSON:API issue id; Number = `sequentialId` when present; Description = title + body without comments; Priority from catalog `position` (first → 10, last → 0); Source status id = status code; link name `Okdesk`, URL `/issues/{sequentialId}`. Comment and deadline are out of scope.
_Avoid_: Task, Project, Archive, Workflow status

**Host contract**:
The method surface and `api_version` expected by TaskManager's SourceHost; this module does not import TaskManager packages.
_Avoid_: shared library, taskmanager-source-api

**Module version**:
The release identity of this Source module; sole source is `plugin.json` `version` (User-Agent, Plugin.version, and package metadata read it). Bump on behavioural changes — see README.
_Avoid_: separate versions in code constants or pyproject as authoritative
