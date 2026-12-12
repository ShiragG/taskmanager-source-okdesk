# Hard 200 ms between requests

Okdesk's higher plans document 5 API requests/s. The client sends every HTTP call to that company URL sequentially with a minimum 200 ms gap (5 req/s). On HTTP 429 it honors `Retry-After` or a short backoff, retries once, then errors instead of hammering. The interval is not a Module setting.

**Status:** accepted
