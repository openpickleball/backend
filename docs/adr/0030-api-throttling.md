# 0030. API throttling per Account and per client IP

- Status: Proposed
- Amended by: [ADR 0031](0031-rating-lookup-and-history.md) (the rating lookup of #53 needs sign-in and the per-Account throttle; no public operation is mounted yet)
- Amended by: [ADR 0037](0037-organizer-reports.md) (reporting an Organizer has its own day throttle, `API_ORGANIZER_REPORT_THROTTLE_PER_DAY`, in place of the Account throttle)
- Amended by: [ADR 0051](0051-player-data-export.md) (a data export request has its own day throttle, `API_DATA_EXPORT_THROTTLE_PER_DAY`, counting only requests with a recent reauthentication; one without counts against the Account throttle's windows)
- Amended by: [ADR 0054](0054-organizer-self-service.md) (inviting an Organizer member has its own day throttle, `OrganizerInviteThrottle` from `API_ORGANIZER_INVITE_THROTTLE_PER_DAY`, in place of the Account throttle)
- Amended by: [ADR 0055](0055-club-self-service.md) (inviting a Club admin has its own day throttle, `API_CLUB_INVITE_THROTTLE_PER_DAY`, in place of the Account throttle)
- Amended by: [ADR 0074](0074-player-rankings.md) (player rankings have their own minute and day throttle, `RankingThrottle` from `API_RANKING_THROTTLE_PER_MINUTE` and `API_RANKING_THROTTLE_PER_DAY`, in place of the Account throttle)
- Amended by: issue #119, 2026-11-29 (partner operations share a per Partner Application throttle, `API_PARTNER_THROTTLE_PER_MINUTE` and `API_PARTNER_THROTTLE_PER_DAY`)
- Amended by: [ADR 0091](0091-partner-bulk-match-submission.md) (a bulk match request counts once against the partner throttle, whatever its number of matches; no per-match budgeting)
- Amended by: [ADR 0160](0160-simulating-how-a-score-moves-a-rating.md) (score simulations have their own minute and day throttle, `RatingSimulationThrottle`, in place of the Account throttle)
- Date: 2026-11-24
- Amended by: [ADR 0140](0140-public-rating-card.md) (#96: the public rating card, outside the API, has its own per-IP limits)
- Amended by: [ADR 0171](0171-players-report-clubs-and-moderators-act-on-them.md) (#888: reporting a Club has its own day throttle, `API_CLUB_REPORT_THROTTLE_PER_DAY`, in place of the Account throttle)
- Amended by: [ADR 0172](0172-a-club-has-a-picture.md) (#885: uploading and reporting a Club's picture have their own day throttles, `API_CLUB_PICTURE_THROTTLE_PER_DAY` and `API_CLUB_PICTURE_REPORT_THROTTLE_PER_DAY`, in place of the Account throttle)
- Amended by: [ADR 0173](0173-players-join-clubs.md) (#884: a Club's member list has its own throttle, with player search's fixed limits, in place of the Account throttle)
- Amended by: [ADR 0175](0175-a-club-ranks-its-members.md) (#886: a Club's member list and its ranking share one throttle, `ClubMembersThrottle`, in place of the Account throttle)
- Amended by: [ADR 0176](0176-a-club-lists-its-matches.md) (#887: a Club's match list shares `ClubMembersThrottle` too, so three operations count together)
- Amended by: [ADR 0191](0191-what-ends-an-ai-assistants-access.md) (#944: listing the linked apps and removing one each have their own throttle, `LinkedAppsThrottle`, counted by session, in place of the Account throttle)
- Amended by: issue #933, 2026-12-30 (when Valkey does not answer, a counted request gets a 503 with `Retry-After`, not a 500, and the cache waits 2 seconds, not 5)
- Amended by: [ADR 0192](0192-reads-of-an-ai-assistant.md) (#946: seven reads also take an AI assistant's API token, and count those requests in limits of their own, `API_ASSISTANT_THROTTLE_PER_MINUTE` and `API_ASSISTANT_THROTTLE_PER_DAY`, in place of the Account throttle)

## Context

Issue #34: one client must not be able to overload the service. First-party operations need sign-in, so they can be limited per Account. The public ratings endpoint (#53) will need no sign-in, so its only key is the client IP.

ninja's built-in throttles do not fit. `AuthRateThrottle` keys on a hash of `str(request.auth)`, the Account's email. Their read and write of a count is not atomic, so parallel requests can exceed a limit. ninja asks every throttle on an operation, so a request one throttle refuses still counts against the others. ADR 0018 built player search's own throttle to avoid these problems.

The app runs on DigitalOcean App Platform. Its proxy puts the ingress address in `X-Forwarded-For` and sets `do-connecting-ip` to the client IP. A client can send any `X-Forwarded-For` value.

## Decision

- Throttles are fixed-window counters in `config/throttling.py`, built like ADR 0018's: `cache.add` then `cache.incr` in the default cache (Valkey), a minute window and a day window, keys of scope, window, bucket, and window index. A request the minute window refuses does not count toward the day. Nothing about a request is kept on the shared throttle object.
- Every first-party operation that needs sign-in shares one per-Account throttle, keyed by the Account's id, never its email. Each router passes it next to its `auth`. A request refused by `auth` (401) is not counted.
- Player search keeps only its own throttle and fixed limits (ADR 0018). ninja lets an operation's own throttle replace its router's, and a test pins that.
- The health checks are never throttled, so a platform probe is never refused.
- A public operation uses the client IP throttle. The IP comes only from the header named by the `CLIENT_IP_HEADER` setting, default `do-connecting-ip`. `X-Forwarded-For`, `Forwarded`, and `REMOTE_ADDR` are never read, and settings refuse `X-Forwarded-For` and `Forwarded` as the header (and `Content-Type` and `Content-Length`, which never reach Django as `HTTP_` headers). A missing or invalid value, a comma list included, falls into one shared bucket. An IPv4-mapped IPv6 address counts as its IPv4 address. Other IPv6 addresses count by their /64, so a client cannot escape the limit by changing addresses inside its /64.
- Rates come from settings, read on each request: `API_ACCOUNT_THROTTLE_PER_MINUTE` (default 120), `API_ACCOUNT_THROTTLE_PER_DAY` (10,000), `API_CLIENT_IP_THROTTLE_PER_MINUTE` (60), and `API_CLIENT_IP_THROTTLE_PER_DAY` (3,000). Each is a whole number from 1 to 1,000,000.
- Every partner operation (`PartnerAuth`, ADR 0067) shares one per-application throttle, `partner_throttle` (#119). It keys by the access token's Partner Application, never the token or an Account. All of an application's tokens share one budget, and two applications never share one. Its rates are `API_PARTNER_THROTTLE_PER_MINUTE` (default 120) and `API_PARTNER_THROTTLE_PER_DAY` (10,000). These are the Account throttle's defaults: neither #119 nor an ADR set others. On an operation that also takes `account_auth`, a request authenticated by an Account goes to the Account throttle and spends that Account's one budget. Any other auth is counted in one shared fallback bucket. django-oauth-toolkit 3.4.1 has no ninja throttle, so the throttle is OPEN's.
- Past a limit the answer is 429 with code `throttled`, no items, and a `Retry-After` header with the whole seconds until the refusing window ends, or until a later window ends when that window is already full, at least 1. CORS exposes `Retry-After`, so a browser client on an allowed origin can read it. The OpenAPI document shows this 429 on every throttled operation.

## Unverified header trust

Whether App Platform replaces or strips a `do-connecting-ip` header that the client itself sends is not verified. If it passes a client's value through, a client can choose its own bucket and escape the per-IP limit. A deploy-time check on #61 must show that the proxy overwrites the header. #53, the public ratings endpoint, must not go public before that check passes.

## Consequences

- One budget covers all of an Account's first-party requests except search. A client app that polls one operation uses up the budget for the others.
- Fixed windows allow up to about twice a limit within seconds across a window edge. Accepted, as in ADR 0018.
- If the client IP header is missing in production, every public request shares the fallback bucket, so one busy client can block the rest. That is an outage, not a way around the limit.
- The counters live in Valkey. If Valkey is down, every throttled operation fails, which is every first-party operation that needs sign-in, not only search. The health checks still answer. Clearing the cache resets the counters.
- A request that cannot be counted is refused, never let through (#933). It gets a 503 with code `unavailable`, `Retry-After: 30`, and `Cache-Control: no-store`. The same holds for allauth's endpoints (sign-in, password reset) and for `/oauth/`, each in its own error format. A social login callback goes back to the web app. Only redis-py's connection errors and timeouts count. Its connection errors include a refused password, so a wrong or rotated password in `REDIS_URL` gives the 503 too: nobody can use the service, and the client did nothing wrong. Any other error, such as the one a full Valkey answers, stays a 500.
- A request waits at most 2 seconds for each connect to Valkey and for each answer. It was 5. Production runs two web workers with no threads, so two requests that wait hold the whole API that long. Two seconds still survive one lost connection packet, which TCP sends again after 1 second. The readiness query and the Operations page use the same bound, and a command normally takes about a millisecond. The broker's timeouts did not change.
- The client IP, with IPv6 cut to its /64, is held in cache keys. A key expires 60 seconds after its window ends (personal data inventory). Every key gets an expiry, even when Valkey evicts it between the existence check and the increment.
- A client that holds more than one /64 (a /56 or /48 delegation, or a 6to4 address) gets one bucket per /64. Revisit the prefix length, or add a coarser window, before a public operation goes live (ADR 0031).
- One budget covers all of a Partner Application's partner requests, across all its tokens. Bulk submission tuning is #72: a bulk request counts once (ADR 0091). Edge or CDN rate limits are out of scope.

## Alternatives considered

- **ninja's built-in throttles.** Rejected for the reasons in Context.
- **A per-Account throttle on search as well.** ninja would ask both throttles, and each would count requests the other refuses (ADR 0018).
- **Take the client IP from `X-Forwarded-For`.** On App Platform its last entry is the ingress, and a client can put any value before it.
- **Refuse a request with no valid client IP.** Safer against a missing header, but a proxy change would turn every public request into an error. The owner chose the shared bucket.
