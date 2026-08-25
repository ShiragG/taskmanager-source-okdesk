# Hard 2 requests per second

Okdesk's lowest tariff documents 2 API requests/s (higher plans 5); bursts can get the account blocked. We talk to the cabinet, not REST, but list + card + comment files is still a burst. The client therefore sends every HTTP call to that company URL sequentially with a minimum 500 ms gap. On HTTP 429 it honors `Retry-After` or a short backoff, retries once, then errors instead of hammering. The interval is not a Module setting — too easy to turn up and get banned.

**Status:** accepted
