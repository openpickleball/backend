# 0104. The email logo request stays out of OPEN's logs, and BACKEND_URL is optional

- Status: Proposed
- Date: 2026-12-05
- Amended by: [ADR 0129](0129-api-reference-page.md) (#578: `BACKEND_URL` also sets the served OpenAPI document's `servers`, and the docs page redirects to it from any other host)

## Context

ADR 0044 puts the OPEN logo in every email as a PNG served from the API's origin, `BACKEND_URL`. Its Consequences say two things that #306 had to settle before the logo shipped.

- A reader who loads the logo "makes one request to OPEN's server for the logo, which shows their IP address and the time in the access logs." ADR 0009 says logs hold no personal data, and the personal data inventory treats a client IP as personal data elsewhere. The two records disagreed (#306, frontend#314).
- "Deployments need `BACKEND_URL`. Without it, settings refuse to start with DEBUG off." Production does not have the variable yet. A required setting would stop every component, the email worker included, on the first deploy without it, so no email would go out at all.

The project owner decided the logging question on #306 (2026-12-01): keep the logo request out of OPEN's logs, so ADR 0009 stays true.

## Decision

This amends ADR 0044's Consequences. ADR 0044's decision stands otherwise.

- **OPEN's logs record nothing about a logo request.** OPEN writes no access log line for the logo path, and no log record made while serving it holds the client IP. Today that holds without new code: gunicorn's access log is off (`gunicorn.conf.py`, ADR 0076), WhiteNoise serves the file before the views and logs nothing, `RequestIdMiddleware` logs only 4xx and 5xx responses with the path and never the IP, and Sentry collects no user data (`config/sentry.py`). A test pins it: serving the logo, with a client IP and a `do-connecting-ip` header, logs no record that holds either. Any request log or middleware added later must skip the logo path or leave the IP out.
- **The request still reaches App Platform's edge**, like any other request to OPEN's domains. App Platform may keep its own request data; OPEN's own logs record nothing about it. The request carries nothing that identifies the reader or the message: the URL is the same for every message and recipient.
- **`BACKEND_URL` is optional.** Empty, the default, means emails show the OPEN wordmark as text and no image; every email still sends. Set, it must be an exact origin, and https with DEBUG off; a bad value stops startup, naming the variable without echoing the value. Production sets it to `https://api.openpb.org`, the app's primary domain, whose `/static/` path reaches Django (ADR 0063). If the static files storage has no entry for the logo (collectstatic not run), the email shows the wordmark and the app logs `EmailLogoMissing` with no other value.
- **The client IP header check** (docs/deployment.md) turns gunicorn's access log on for a short time. While it is on, it also logs the IP of a reader who loads the logo. The check already says to turn it off right after, since it logs client IPs.

## Consequences

- ADR 0009's rule that logs hold no personal data stays true, and the personal data inventory needs no row for the logo request.
- The Privacy Policy can say the logo loads from OPEN's server and OPEN does not log who loaded it (frontend#314).
- A deployment without `BACKEND_URL` sends plain-text-branded emails instead of failing. Nothing warns about it: the wordmark is a correct email, not an error.
- A new request log, access log, or middleware that records the client IP must leave the logo path out, or the test fails.

## Alternatives considered

- Keep ADR 0044's wording and record access log IPs in ADR 0009 and the inventory, with a retention period. Rejected by the project owner: logs stay free of personal data.
- Require `BACKEND_URL` with DEBUG off, as ADR 0044 said. Rejected: a deploy before the variable is set would stop every email, the account emails included.
