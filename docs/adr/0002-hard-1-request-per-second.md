# Hard 1 request per second

Okdesk's lowest tariff documents 2 API requests/s (higher plans 5); bursts can get the account blocked. We talk to REST API v1, and list + card + comment files is a burst. The client therefore sends every HTTP call to that company URL sequentially with a minimum 1000 ms gap (1 req/s). On HTTP 429 it honors `Retry-After` or a short backoff, retries once, then errors instead of hammering. The interval is not a Module setting — too easy to turn up and get banned.

**Status:** accepted
