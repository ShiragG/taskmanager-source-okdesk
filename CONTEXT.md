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
In-memory Devise cookies after login/password against `{base_url}/users/sign_in`. Not an official REST `api_token`.
_Avoid_: JWT, api_token, REST key

**Module setting** (настройка модуля):
Non-secret `base_url` from `plugin.json` `settings`; the host stores it in SQLite and calls `set_settings` before `configure`.
_Avoid_: credentials, host-wide Settings

**Draft fields**:
Mapped snapshot for TaskManager: Number/`external_id` = issue id; Description = title + body without comments; Priority from Okdesk codes; Source status id = status code; link name `Okdesk`. Comment and deadline are out of scope.
_Avoid_: Task, Project, Archive, Workflow status

**Host contract**:
The method surface and `api_version` expected by TaskManager's SourceHost; this module does not import TaskManager packages.
_Avoid_: shared library, taskmanager-source-api

**Module version**:
The release identity of this Source module; sole source is `plugin.json` `version` (User-Agent, Plugin.version, and package metadata read it). Bump on behavioural changes — see README.
_Avoid_: separate versions in code constants or pyproject as authoritative
