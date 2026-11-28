---
paths:
  - "apps/outbound_http/**"
  - "apps/webhooks/**"
  - "apps/**/tasks.py"
---

## Outbound HTTP

- Every HTTP request to a URL a partner or organizer gives (webhooks, #84 and #86; the Organizer evidence checks, #373) goes through `apps/outbound_http/client.py` (#120, ADR 0065). Never call `requests`, `urllib3`, `httpx`, or `urllib` directly for such a URL. Check a URL at registration with `validate_destination(url)`, and send with `request(method, url, headers=..., body=...)`. A registration check is never trusted later: `request` resolves and checks again.
- The client allows only `https`, no credentials, and port 443 unless `OUTBOUND_HTTP_ALLOWED_PORTS` lists another. It refuses IP literals in unusual forms (decimal, octal, hex, short, full-width) and IPv6 zone ids before any name is resolved. `is_allowed_address` in `apps/outbound_http/addresses.py` allows only globally routable unicast addresses, judges IPv4-mapped, IPv4-compatible, and NAT64 addresses by the IPv4 address inside them, and refuses site-local, Teredo, 6to4, and NAT64 local-use addresses outright. Never weaken a refusal; a test covers each one.
- Each request resolves the name once, refuses it if any address is refused, and connects to the checked address with the name kept for SNI, the certificate check, and the `Host` header, through a new pool closed afterwards. It refuses a `%` in the path or query that does not start a two-hex-digit escape (urllib3 percent-encodes some characters in the target). It follows no redirect (a 3xx is returned), retries nothing, uses no proxy, and verifies certificates against certifi. A caller cannot set `Host`.
- `OUTBOUND_HTTP_CONNECT_TIMEOUT_SECONDS`, `OUTBOUND_HTTP_READ_TIMEOUT_SECONDS`, `OUTBOUND_HTTP_TOTAL_TIMEOUT_SECONDS` (a wall-clock deadline over connect, TLS, headers, and body; name resolution is outside it), `OUTBOUND_HTTP_ALLOWED_PORTS`, and `OUTBOUND_HTTP_MAX_RESPONSE_BYTES` are fixed in `config/settings.py`, never read from the environment.
- Errors and log lines carry only a reason code (`RefusalReason`, `FailureReason`), never the URL, its path or query, the host, or an address: webhook URLs hold secrets. Never put such a URL in a log line, an Audit Event, or an exception message. Callers catch `OutboundHTTPError`.
- Tests never open a real socket. `apps/outbound_http/tests/conftest.py` replaces `socket.getaddrinfo` and `urllib3.HTTPSConnectionPool` for every test there; a caller's tests mock the client's `request` or the same two seams.
