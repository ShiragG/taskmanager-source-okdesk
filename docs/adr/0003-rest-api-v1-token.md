# REST API v1 with a single token instead of cabinet session

The cabinet SPA session (ADR-0001) depended on a non-documented JSON:API surface, per-user login/password, CSRF tokens and cookies, and broke whenever the SPA changed. Okdesk's documented REST API v1 (`https://pkz.okdesk.ru/api/v1`) is available for this account, so the module now authenticates with a single account `api_token` passed as the `?api_token=<token>` query parameter (never a header), read from `acces_key/key.txt` (cp1251).

Data surface (all read-only): `GET /issues/statuses/` (rows with `code`/`name`/`final`), `GET /issues/priorities/` (rows with `code`/`name`/`position`), `GET /issues/list` (paginated via `page[number]`/`page[size]`, max 50, no `X-Total-Count`; status filter via `status_codes[]`), `GET /issues/{id}` (card with HTML `description`), `GET /issues/{id}/comments`, `GET /issues/{id}/attachments/{id}` (returns a temporary `attachment_url` valid ~30 s). TLS certificate verification is disabled (`CERT_NONE`) because the account certificate does not pass default validation.

Auth is token-only: `plugin.json` declares `"auth": ["token"]`, `configure(..., auth_method="token")` treats `password` as the token and leaves `login` empty. The account URL is fixed (`https://pkz.okdesk.ru`); the previous `base_url` module setting is dropped. Rejected: keeping the cabinet session in parallel, and a login/password option (the account uses single-sign-on, not cabinet passwords).

**Status:** accepted
