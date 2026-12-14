# 0065. One SSRF-safe client for outbound HTTP requests

- Status: Proposed
- Amended by: [ADR 0136](0136-signed-webhook-delivery.md) (#86: `request(read_body=False)` leaves the response body unread)
- Amended by: [ADR 0138](0138-webhook-test-events-in-the-sandbox.md) (#88: webhooks may reach the partner's own machine over http, in a sandbox only)
- Date: 2026-11-28

## Context

OPEN will send HTTP requests to URLs that others give it. Partners register webhook URLs (#84), and OPEN delivers events to them (#86). The automated checks for Organizer verification fetch an Organizer's website and event listings (#373, ADR 0064). Each of these URLs is chosen by someone outside OPEN.

A request to such a URL runs from inside OPEN's network. Without care, a URL can point it at a private address, the database, the cache, or the cloud metadata service at `169.254.169.254`, which can hand out credentials. This is server-side request forgery (SSRF).

A check at registration is not enough. A name that resolves to a public address when the URL is saved can resolve to a private one when the request is sent (DNS rebinding). A redirect can also send the request somewhere else after the check.

## Decision

- **One client.** Every request to a URL a partner or organizer gives goes through `apps/outbound_http/client.py`. No other code calls `requests`, `urllib3`, `httpx`, or `urllib` for such a URL. Registration uses `validate_destination(url)`, and sending uses `request(method, url, ...)`.
- **URLs.** Only `https`. No user info (credentials). Port 443, unless `OUTBOUND_HTTP_ALLOWED_PORTS` lists the port (empty by default). No tabs, spaces, control characters, or backslashes, and only ASCII in the path, query, and fragment. The fragment is never sent. A `%` in the path or query must start a two-hex-digit escape. urllib3 percent-encodes some characters in the target before sending it (`[` becomes `%5B`), and one bad escape would make it encode every `%`.
- **Hosts.** A host is a DNS name of letters, digits, and hyphens (internationalized names are IDNA-encoded first), or a canonical IP literal. A numeric host in any other form is refused before any name is resolved: decimal (`2130706433`), octal (`0177.0.0.1`), hex (`0x7f.0.0.1`), short (`127.1`), a last label that is all digits or starts with `0x`, a non-ASCII spelling that maps to digits (full-width digits and dots), and an IPv6 zone id.
- **Addresses.** An address is allowed only when Python's `is_global` is true and it is not multicast. IPv4 private, loopback, link-local, carrier-grade NAT, benchmarking, and reserved ranges are also listed in code, so a change to Python's tables cannot quietly allow them. The deprecated 6to4 relay range (`192.88.99.0/24`) counts as global in Python, so only that list refuses it. It is refused like 6to4 itself. IPv6 is an allowlist: an address must be in global unicast space (`2000::/3`), or in the NAT64 well-known prefix (`64:ff9b::/96`) with an embedded IPv4 address that passes the IPv4 rule. Inside `2000::/3`, Teredo (`2001::/32`) and 6to4 (`2002::/16`) are refused. Every other IPv6 form is refused, including site-local, unique local, IPv4-mapped (`::ffff:0:0/96`), IPv4-compatible (`::/96`), IPv4-translated (`::ffff:0:0:0/96`), the NAT64 local-use prefix (`64:ff9b:1::/48`), and an address with a zone id.
- **Connect to the checked address.** Each request resolves the name once with `socket.getaddrinfo`, refuses the whole request if any returned address is refused, and connects to the first checked address. The name is kept for TLS SNI, the certificate's host name check, and the `Host` header. Each request gets a new urllib3 connection pool, closed afterwards, so no connection is reused across resolutions. urllib3's pool reads no proxy from the environment.
- **TLS.** Certificates are verified against certifi's CA bundle, a direct dependency, so trust does not depend on the base image.
- **No redirects, no retries.** A 3xx response is returned to the caller with its status and headers and an empty body, never followed. If redirects are ever allowed, every hop goes through the same checks.
- **A total deadline.** The connect and read timeouts apply to each socket operation, so a server that sends one byte just inside the read timeout, or endless `100 Continue` responses, could hold a worker for days. `OUTBOUND_HTTP_TOTAL_TIMEOUT_SECONDS` (15) bounds the whole exchange, connect, TLS, headers, and body, by the wall clock: a timer shuts the connection's socket down when it passes, and the request fails as a timeout. Name resolution is outside the deadline. A `getaddrinfo` call cannot be stopped without leaving a thread behind, so it is bounded by the system resolver's timeout, and in a Celery task also by the task's time limit. A caller in a web request, such as a registration check, can wait up to the resolver's timeout.
- **Limits fixed in settings.** `OUTBOUND_HTTP_CONNECT_TIMEOUT_SECONDS` (3), `OUTBOUND_HTTP_READ_TIMEOUT_SECONDS` (5), `OUTBOUND_HTTP_TOTAL_TIMEOUT_SECONDS` (15), `OUTBOUND_HTTP_ALLOWED_PORTS` (empty), and `OUTBOUND_HTTP_MAX_RESPONSE_BYTES` (1 MiB) are set in `config/settings.py`, never read from the environment, like `PASSWORD_BREACH_API_URL`: a deployment setting must not widen what the client reaches. The client asks for an unencoded body (`Accept-Encoding: identity`), never decodes one, and raises `ResponseTooLarge` past the limit. A response that has no body (HEAD, 1xx, 204, 304) and a 3xx are never measured against it.
- **Headers.** The client sets `Host` and `Accept-Encoding`. A caller may not set those, `Content-Length`, `Transfer-Encoding`, or `Connection`, in any letter case, nor two names that differ only in case. Header names must be tokens and values visible ASCII, spaces, and tabs, so a value cannot add a header line. These refusals raise a `ValueError` with fixed text that never holds the name or value. Response header names are lowercased and looked up without regard to case.
- **No secrets in errors or logs.** Webhook URLs often hold secrets in the path or query. Errors and log lines carry only a fixed reason code (`DestinationRefused.reason`, `OutboundRequestFailed.reason`) or fixed text (`ResponseTooLarge`, the header and method `ValueError`s), never the URL, the host, or an address. urllib3's own exceptions, which name the host or address, are not chained. urllib3 logs the target, host, and address itself (at DEBUG for every request, and at WARNING for a malformed header or a certificate name mismatch), so a filter on its loggers drops their records while one of this client's requests runs, and Sentry ignores the `urllib3` loggers. Sentry also adds no trace headers to outbound requests (`trace_propagation_targets` is empty), so a partner never receives OPEN's Sentry key, release, or trace ids.

## Consequences

- #84, #86, and #373 send every HTTP request through this client and add no HTTP code of their own. Their tasks catch `OutboundHTTPError`. The DNS TXT lookup for #373's domain check (ADR 0064) is not an HTTP request and is outside this client.
- The fixed URL of the breached password check (ADR 0047) is chosen by OPEN, not by a partner or organizer, so it stays outside this client.
- A partner cannot use a plain http endpoint, a non-standard port, or an endpoint that redirects. #373's evidence checks get neither (the maintainer's decision on #373): an `http` link or a redirect is a failed check result with a plain reason, and the client is unchanged.
- A host with both a public and a private address is refused, even though the public one alone would be safe. That is the cost of not trusting a mixed answer.
- Only the first checked address is tried. If it is down, the request fails rather than trying the next one.
- 6to4 is refused whatever it embeds, and so are IPv4-mapped and IPv4-compatible forms of public addresses. A real endpoint almost never has one.
- Each request starts one short-lived timer thread for the deadline.

## Alternatives considered

- **requests or httpx.** Both can be made to connect to a checked address, but only through adapters or transports that reach into their internals. urllib3 takes the address, the SNI name, and the certificate name as plain pool arguments, is already installed (sentry-sdk and django-oauth-toolkit use it), and reads no proxy from the environment.
- **An egress proxy that enforces the rules.** It would also cover code that forgets the client, but it adds a service to run and secure on App Platform. The client can sit behind one later.
- **Checking the URL only at registration.** Refused: DNS rebinding makes a check at save time worthless at send time.
- **The base image's CA store.** Trust would change with the image. certifi pins it to a locked package.
- **Settings read from the environment.** Refused: a deployment value must not be able to widen what the client reaches.
