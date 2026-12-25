# 0099. Self-reported matches count toward reliability at launch, for now

- Status: Superseded by [ADR 0161](0161-adopt-engine-1-1-0.md) (engine 1.1.0 is adopted, so the temporary period is over)
- Date: 2026-12-05

This answers issue #418 (the maintainer's decision of 2026-12-05). It amends [ADR 0024](0024-engine-match-type-confirmers-and-rating-format.md) (how the match type sets weight and "established") and [ADR 0095](0095-install-the-engine-from-pypi.md) (the engine pin).

## Context

openpickleball/.github#14, as amended, lets confirmed self-reported matches count toward ratings at their lower weight. The backend counts them: `Match.objects.counted()` holds every confirmed match, whatever its match type, and the engine rates it at the self-reported weight once both teams have confirmed it (ADR 0024).

The app launches on engine 1.0.0. openpickleball/engine#164 adds a rule that keeps reliability below 60 until a player has at least 3 tournament, league, or rec verified matches in the format. That rule is merged on the engine's main branch (engine PR #192) but is in no release yet. So on engine 1.0.0, a player with only self-reported matches earns reliability like any other player and can show reliability above 60.

Engine 1.0.0 still labels that player's rating not established, since `established` needs 3 verified matches in the format. The app shows `established` next to every rating and labels a rating that is not established as provisional.

## Decision

- **Temporary launch choice.** On engine 1.0.0, confirmed self-reported matches count toward reliability as the engine computes it. The backend changes nothing about this and computes nothing about reliability (hard rule 2).
- **Why.** It gets players logging matches at launch, which gives the engine more data to tune on. Reliability is still earned by logging more matches.
- **What stays.** `established` still needs 3 verified matches in the format. A player with only self-reported matches stays provisional throughout, and a test pins that (`apps/ratings/tests/test_self_reported_counts.py`).
- **Players are told.** Wherever reliability is described to players (the API's rating schemas and rating operations, and `CONTEXT.md`), one plain line says that the reliability rules for players with only self-reported matches will tighten later, so their reliability may drop.
- **End trigger.** The temporary period ends when the pilot ends or when engine 1.1.0 is adopted, whichever comes first. Then the backend moves the pin to the engine release with the engine#164 cap (`docs/engine.md`, "Upgrading the engine") and runs `recompute_ratings`, so every stored rating follows the cap. Those tasks stay open on #418.

## Consequences

- Until the trigger, a player with only self-reported matches can show reliability above 60 while their rating is labeled provisional. The app must show `established` next to every rating.
- When the period ends, the recompute lowers the reliability of players with only self-reported matches. Their ratings may move too, as with any engine upgrade. The line players see warns them in advance.
- Any next engine release brings the cap back, since engine PR #192 is on the engine's main branch. An engine fix needed before the trigger would bring the cap with it, unless the engine makes the cap switchable in its configuration. That is engine work, not backend work.

## Alternatives considered

- **Wait for an engine release with the cap before launch.** Not chosen: launch, and the match data the engine needs to tune on, would wait for an engine release.
- **Keep reliability low for self-reported players in the backend.** Rejected: the backend never computes or changes a rating or reliability (hard rule 2). The rule belongs in the engine.
- **Leave self-reported matches out of ratings until the cap ships.** Rejected: openpickleball/.github#14 as amended counts them, and players would have no reason to log matches.
