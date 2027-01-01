# 0181. Pilot ratings name a published pilot spec

- Status: Proposed
- Date: 2026-12-31
- Amends: [ADR 0025](0025-rating-state-history-and-replay-provenance.md) (what `OPEN_RATING_SPEC_VERSION` names before an official spec exists)

This is the decision record for issue #982. The project owner decided it on 2026-12-31.

## Context

Every rating state, history row, and replay stores a spec version, and the API, the webhooks, and the data export send it. It was `1.0.0rc1`, a placeholder. ADR 0025 says that rating-spec has a tag of that name. Before `pilot-1`, it had no tag at all, and its changelog says that no official version has been published. The value looks like a nearly approved 1.0.0.

Only the governing board can approve an official spec, and it is not seated. So the whole pilot would run with the placeholder. Rating history is append-only (hard rule 3), so each row from a pilot match would name a spec that does not exist, for good.

## Decision

- **`OPEN_RATING_SPEC_VERSION` is `pilot-1`.** It names [the pilot spec](https://github.com/openpickleball/rating-spec/blob/main/pilot/pilot-1.md) in openpickleball/rating-spec: engine 1.2.0, parameter set `v2`, which matches count, and the shown rating. It is not an official version, and the file and the API say so.
- **The setting names only what is published.** The tag exists in rating-spec before a release that names it is deployed.
- **A change of method changes the name.** A new engine version, a new parameter set, or a change to which matches count or to the shown rating needs the next pilot spec, published first. The setting changes in the same pull request as the method, and the recompute follows (`docs/engine.md`).
- **Two checks hold this.** `PUBLISHED_SPECS` in `scripts/check_rating_spec.py` records each spec's tag, commit, engine version, parameter set, and parameter fingerprint. A required test fails when the setting, the installed engine, or the parameter set does not match that record. The script compares the record with the real tags, every day and on every push to `main`. It is not a required check, because it depends on another repository.
- **The field keeps its name and type.** `spec_version` stays a string that is never null. Its descriptions say that a pilot spec is not an official version.
- **It must be live before any match counts in production.** On 2026-12-31 the public status showed no rating update yet.

## Consequences

- Anyone can look up the method behind a pilot rating by its `spec_version`.
- An engine upgrade in the pilot needs one more step, a new pilot spec, even when it changes no rating.
- The first replay under a new spec name sends one `rating.updated` webhook for every singles and doubles rating of every linked player, even when no number changed, because the webhook shows `spec_version`.
- A replay stored under `1.0.0rc1` keeps that value. It changes no rating when no match had counted.
- When the board approves an official spec, the setting becomes that version (#548).

## Alternatives considered

- **Send null until a spec is published.** Rejected: it is honest but says nothing about the method, and it changes the field's type for partners' apps.
- **Keep `1.0.0rc1` and explain it.** Rejected: the misleading value would still be stored for good.
- **A name such as `1.0.0-pilot.1`.** Rejected: it reads as a draft of 1.0.0, and nobody has approved one.
