# 0096. The engine version in the rating status

- Status: Proposed
- Date: 2026-12-05

This answers issue #482. It amends [ADR 0069](0069-public-rating-status.md) (what the public rating status returns).

## Context

`GET /api/v1/status/ratings` (ADR 0069) reports `spec_version` but not the engine version. Every rating row and replay already stores `engine_version` (ADR 0025), and the engine now installs from PyPI at one exact version (ADR 0095). The public status gave no way to see which engine produces the ratings.

## Decision

- The response also returns `engine_version`, a string, next to `spec_version`. It is never null.
- It is read on each request through `apps.ratings.engine_adapter.engine_version()`, the function live updates and replays use for their provenance. It is never a typed constant, and only the adapter imports the engine.
- It names the engine installed now, which computes new rating changes. It is not the provenance of every stored rating.
- ADR 0069's `last_replay_as_of` and `last_replay_config_version` are null before the first replay. `spec_version` and `engine_version` are never null.

## Consequences

- After an engine upgrade and before the recompute (`recompute_ratings`), stored ratings and the last replay still carry the older engine version, so this field can differ from them. The status page should not read it as the version behind every stored rating.
- Anyone can see the exact engine version. It is public in the pin (`pyproject.toml`) already, and holds no personal data.

## Alternatives considered

- **The last replay's `engine_version`.** It answers "which engine made the last replay", not "which engine runs now", and is null before the first replay.
- **A setting.** It could drift from the installed package. Reading the package cannot.
