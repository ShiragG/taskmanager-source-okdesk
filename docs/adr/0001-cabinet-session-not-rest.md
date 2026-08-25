# Cabinet session instead of official REST

Okdesk's documented REST API requires an administrator-issued `api_token`. This module authenticates as the user does in the web cabinet SPA: GET `/users/sign_in` (empty CSRF meta), GET `/web_api/layouts/auth` for top-level `csrfToken`, POST `/web_api/sessions` JSON `{ user: { login, password, remember_me } }` with browser User-Agent and XHR headers, keep cookies in memory. Subsequent catalog/list/card/file calls go to cabinet JSON:API (`/collections/issue_statuses`, `/collections/priorities`, `/entity_workspaces`, `/issues/view_types/tables`, `/issues/{id}`, attachments and `history_events`) — not `/api/v1/*` and not Devise POST `/users/sign_in`. The client never PATCH/DELETE `/entity_workspaces*` (those persist list filters). Rejected: REST `api_token` (user may not be admin) and scraping HTML cards as the primary parser. 2FA is out of scope: if the session response asks for a second factor, raise `SourceModuleError`.

**Status:** accepted
