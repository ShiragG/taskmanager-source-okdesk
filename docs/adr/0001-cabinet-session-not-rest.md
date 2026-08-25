# Cabinet session instead of official REST

Okdesk's documented REST API requires an administrator-issued `api_token`. This module authenticates as the user does in the web cabinet: GET `/users/sign_in` for CSRF, POST login/password, keep cookies in memory (like Razr's JWT). Subsequent catalog/list/card/file calls go to cabinet JSON paths (`/issues/statuses`, `/issues/priorities`, `/issues/list`, `/issues/{id}`, comments and attachments) — not `/api/v1/*`. Rejected: REST `api_token` (user may not be admin) and scraping HTML cards as the primary parser (JSON after session is enough for v1). 2FA is out of scope: if the page asks for a second factor, raise `SourceModuleError`.

**Status:** accepted
