# Okdesk — Source module

Optional Source module for TaskManager that reads Source items from the company Okdesk account via REST API v1 (single `api_token`) and maps them to draft Task fields for Import / Refresh from source.

## Language

**Source module** (модуль источника):
This package: an in-process plugin identified as `okdesk`, display name «Okdesk».
_Avoid_: integration, connector, TaskManager plugin host

**Source item** (элемент источника):
An Okdesk issue (`id` and related fields) before Import into TaskManager.
_Avoid_: заявка, Task, ticket

**API token** (токен):
The account-scoped secret passed as the `?api_token=<token>` query parameter (never a header). It lives in `acces_key/key.txt` (cp1251) and is stored encrypted in TaskManager's `password_ciphertext` slot with an empty `login`. TLS certificate verification is disabled (`CERT_NONE`); the User-Agent is a browser Chrome string. All data goes through REST v1 (`/api/v1/issues/list`, `/issues/{id}`, `/issues/{id}/comments`, `/issues/statuses/`, `/issues/priorities/`, `/issues/{id}/attachments/{id}`) — never the web cabinet SPA (`/users/sign_in`, `/web_api/*`).
_Avoid_: cabinet session, login/password, CSRF, `set_settings`

**Credentials** (учётные данные):
The api token for this Source module. Live token values do not belong in this repository or its tests.
_Avoid_: real company token, real issue or attachment ids in git

**Draft fields**:
Mapped snapshot for TaskManager: `external_id` = issue `id`; `number` = same `id`; Description = title + HTML-cleaned `description` (comments not merged); Priority from the `/issues/priorities/` catalog `position` (first → 10, last → 0); Source status id = status `code`; link name `Okdesk`, URL `/issues/{id}`; History from `/issues/{id}/comments` (author, `published_at`, HTML-cleaned `content`). A picture in a comment and any other file attached to that comment are files in the source files folder and are fetched with that snapshot. An issue file that is not attached to a comment is not part of the snapshot. Comment field on the Task is out of scope.
_Avoid_: Task, Project, Archive, Workflow status

**Host contract**:
The method surface and `api_version` expected by TaskManager's SourceHost; this module does not import TaskManager packages.
_Avoid_: shared library, taskmanager-source-api

**Module version**:
The release identity of this Source module; sole source is `plugin.json` `version` (User-Agent, Plugin.version, and package metadata read it). Bump on behavioural changes — see README.
_Avoid_: separate versions in code constants or pyproject as authoritative
