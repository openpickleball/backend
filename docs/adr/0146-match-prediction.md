# 0146. Match predictions use only ratings the player can already see

- Status: Accepted
- Date: 2026-12-19
- Amended by: [ADR 0150](0150-no-external-ratings.md) (#746: no rating carries `imported_reliability`)
- Amended by: [ADR 0163](0163-reliability-path-with-every-rating.md) (#567: each player's rating carries `reliability_path`)
- Amended by: [ADR 0174](0174-finished-features-have-no-switch.md) (2026-12-28, #900: `MATCH_PREDICTIONS_ENABLED` is gone and predictions are always on)
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: order and chances rest on the stored ratings, and the ratings beside them are shown ones)
- Amended by: [ADR 0178](0178-load-parameter-set-v2.md) (#881: parameter set `v2` is loaded, so the engine's default rating is 3.0, not 3.5)

This answers the questions in issue #261. The operation is built (see As built).

## Context

Players want to ask "what are my odds against this pair?" The engine answers that (`predict_win_probability`). The API does not.

Privacy is the hard part, because a prediction can be turned back into ratings. The engine averages each team's ratings and uses only the gap between the two averages. Its formula and parameters are public. So anyone who knows every rating in a match but one can work out the last one. We tried it on engine 1.0.0 with made-up ratings:

- One whole-percent answer for a best of 3 put a gap of 0.27 within about 0.01. Rounding hides very little when teams are close.
- A wider gap is harder to read from one answer, but asking again with the 18 game formats this record offers narrowed a gap of 0.61 from "at least 0.45" to within about 0.02.

Rounding and limits on requests therefore do not protect a hidden rating. Only refusing to answer does.

Issue #261 was written when a player could hide their current ratings. That changed. Today every signed-in Account sees the singles and doubles ratings of every player whose Account is active, players aged 13 to 17 included, and no setting hides them ([ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md)). Two things are still hidden:

- **Category stats** (mixed, men's, and women's doubles). They show a player's gender division, so they follow that setting.
- **Everything about a player whose Account is inactive or deleted.** Their ratings stay in the database and in the engine's snapshot.

The engine guards neither. It answers for any OPEN Code in its snapshot, and for a code it has never seen it assumes the default rating, 3.5, with no error. The backend has to check first.

## Decision

### What a player can ask

- **The operation.** A `GET` with query parameters, for signed-in Accounts only, so a read-only client can call it. It takes two teams of OPEN Codes.
- **The player must be in the match.** One of the codes is the caller's own Player. That is the question in the issue, and it keeps OPEN from giving odds on other people's matches, minors' matches included. This is a limit on purpose, not secrecy: the ratings are visible and the engine is public. *Alternative: any players the caller can see. It would also serve organizers and spectators.*
- **Singles or doubles only.** Doubles uses each player's overall doubles rating, and the answer never says which category the four would play in. A category prediction would use category stats, and so could show a gender division. *Alternative: allow a category when every player shows their division. More rules, for a number that is not an official rating.*
- **Game format.** Games to 11, 15, or 21, win by 1 or 2, and best of 1, 3, or 5, as for a recorded match. No score cap: it can be any number, and the engine's work grows quickly with it.
- **Side-out scoring only, for now.** Parameter set `v1` was fitted on 1,601 matches, all of them side-out. Its adjustment for side-out pulls the odds toward even. Rally has no such adjustment, so its odds come out far more certain with nothing to support them: for a rating gap of 0.1 and a best of 3 to 11, win by 2, 80% against 66%. Rally can follow when a published set is fitted on rally matches. *Alternative: answer for rally too, with a warning.*
- **Singles has weak evidence too.** All 1,601 matches were doubles. Singles uses the side-out adjustment fitted on them, and nobody has checked it on singles. We still offer it, because singles is an official rating and its ratings already rest on the same parameters. A singles answer says that its odds have not been checked on singles matches. *Alternative: doubles only, until a set is fitted on singles matches.*

### Who it answers about

- **Every player must be visible, or there is no answer.** Each player must pass the check the rating lookup uses (`shown_to_signed_in`), on every request. If one does not, the whole request gets the same 404 as an unknown or malformed code. It does not say which code, or why. This covers a hidden partner, whose rating could otherwise be worked out from the other three. If a later decision hides a rating, this operation must hide it too.
- **Same answer, same work.** A malformed code gets the 404 first, as [ADR 0008](0008-public-identifiers.md) does for a code in a path. This record extends that rule to these query parameters. Then a request that is wrong in itself (team size, a repeated code, a format not offered, the caller not in it) gets a 422 before any other player is read. All the players are then read in one query. No rating is read and no engine is called before the 404, so neither the error nor the work done tells a hidden player from an unknown code.
- **Players aged 13 to 17** are answered for like adults, since every signed-in player already sees their singles and doubles ratings. No age is read, so nothing changes on a birthday. *Alternative: refuse for them. The refusal would tell the caller that a player is a minor.*
- **Inactive and deleted Accounts** get the 404.
- **A player with no rating in the format.** The answer has no percentage and says which player has no rating. The rating lookup already shows that. *Alternative: let the engine assume 3.5. That would invent a rating.*
- **Partner Applications** may not use it. No partner operation is added and no partner scope covers it. A partner can read the same ratings (ADR 0086, ADR 0123) and run the open engine. An assistant that signs in as the player (#250, #264) is different: it may call this operation once #250 decides how, and sees only what the player sees. *Alternative: a partner operation under `ratings:read`, if a platform asks for one.*

### Which ratings

- **The stored ratings, not the engine's snapshot.** The issue suggested building the engine from `EngineSnapshot`. Instead, `engine_adapter` makes an empty engine, adds only the two or four players with their stored ratings (`add_player`), and calls `predict_win_probability`. The engine still does all the math (hard rule 2). Four reasons:
  - It uses exactly the ratings the caller can see. The snapshot holds them unrounded, and holds every player, deleted ones included.
  - The snapshot's cost grows with OPEN. At 5,000 players and 25,000 matches it was 18 MB and took 0.7 seconds to load on a development computer, before any database time. The small engine took 0.2 milliseconds.
  - A snapshot that cannot load does not stop it.
  - It does not depend on the snapshot's layout, which #703 plans to change.

  It works because the prediction reads only the ratings, never reliability or rating deviation. A test must give a small and a full engine the same ratings and expect the same answer, so an engine upgrade that changes this fails the test. Against the real snapshot the two can differ by a fraction of a percentage point, because stored ratings are rounded to three decimals. *Alternative: the snapshot, kept loaded in each worker. Slower, more memory, and stale between reloads.*
- **After an engine or parameter change**, stored ratings can come from the old one until the recompute. If any of them names another engine version, config version, or parameter fingerprint than the one loaded, the answer is a fixed 503 that says to try later. It comes after the visibility check, and after the check for a player with no rating. *Alternative: predict from mixed ratings, which would be wrong without saying so.*

### What the answer says

- **The caller's team's chance to win**, as a whole percent from 1 to 99. A model should not claim certainty. Rounding is there for honest precision, not privacy. The expected point share is left out: one number answers the question.
- **Each player's rating with the labels the rating lookup gives it:** reliability, imported reliability apart from it, reliability level, provisional, established, and `demonstration: true`. The prediction ignores reliability, so the labels are how a reader learns that a rating is weak. The prediction also carries `demonstration: true`, and is provisional when any rating in it is.
- **Plain words with it:** an estimate from demonstration ratings, not a promise.

### Cost and storage

- **No cache.** The work is a few small queries and the engine call. Answers carry `Cache-Control: no-store`, so none outlives a deactivated Account.
- **The usual per-Account throttle** (`account_throttle`). A tighter one would protect nothing, since the ratings can be read directly. *Alternative: its own throttle, as rankings have, needed only if it read the snapshot.*
- **Nothing is stored** about who asked or about whom. Query strings already stay out of the logs (ADR 0076).

## Privacy Policy

Version 22 (effective December 19, 2026) covers the facts a prediction shows: it says every signed-in player sees current singles and doubles ratings, players aged 13 to 17 included, while the account is active. It does not mention predictions. It does describe the other things OPEN works out from ratings and matches, such as stats, so it should describe this too. Before this ships, a published version should say something like: "OPEN can estimate the chance of winning a match you would play in, from the players' current ratings. It doesn't store the estimate." No new personal data is collected.

## Consequences

- A signed-in player learns nothing about a rating that they could not already look up.
- An organizer, a spectator, or an Account with no Player cannot ask.
- The operation can now be built, and after it the assistant tool (#264), which also waits on #250 and #251.
- This record must be reviewed if an official rating can ever be hidden again, or if the engine starts to use more than ratings in a prediction.

## As built

- The operation is `get_match_prediction`, `GET /api/v1/me/match-prediction`, tag `ratings`, on `apps.ratings.api.me_router` (`account_auth`, `account_throttle`). The service is `apps/ratings/predictions.py`; the engine call is `engine_adapter.predict_match_win`.
- The query parameters are `format` (`singles` or `doubles`), `team` and `opponents` (repeated OPEN Codes), `scoring_type` (`side_out` only, the default), `game_target` (11, 15, or 21, default 11), `win_by` (1 or 2, default 2), and `best_of` (1, 3, or 5, default 1). A value not offered, rally included, gets the usual 422 `invalid_choice`.
- `team` and `opponents` use `PublicCodePath`, so a malformed code gets the 404 before any other input's 422.
- Unset, the setting `MATCH_PREDICTIONS_ENABLED` is off with DEBUG off. With DEBUG on it is on (#840, since 2026-12-25). It is off in tests. While it is off, every request gets the same 404, before sign-in, input, or any query of the operation. Turn it on in production only once a published Privacy Policy describes predictions.
- A rating from another engine version, config version, or parameter fingerprint gets a 503 with fixed text that says to try later, raised as `HttpError` like every other 503, so its code is `error`.
- The answer carries `win_percent`, `players` (each with `side` and `rating`), `unrated`, `provisional`, `demonstration`, and `note`.
