# 0110. Three reliability levels, sent with every rating

- Status: Accepted
- Date: 2026-12-06
- Amended by: [ADR 0150](0150-no-external-ratings.md) (#746: there is no imported reliability to keep apart from the level)
- Amended by: [ADR 0079](0079-peak-ratings.md) (#174: a peak rating has no level, because the engine does not report `established` for one match; #866: the lowest reliability that counts for a peak is the same line, `RELIABLE_FROM`)

This answers issue #488. The project owner set the levels and their lines on 2026-12-06. It keeps hard rule 2 (the backend never recomputes reliability) and hard rule 5 (imported reliability stays apart). It adds a field to the responses of [ADR 0031](0031-rating-lookup-and-history.md), [ADR 0074](0074-player-rankings.md), and [ADR 0086](0086-partner-rating-reads.md), and to the data export of [ADR 0051](0051-player-data-export.md).

## Context

The OPEN standard requires any app that shows a rating to show its reliability. The player app drew reliability as a meter with one line, 60, past which a rating counted as reliable (openpickleball/frontend#458). The project owner wants three levels, so players can tell a brand-new rating from one that is nearly reliable. The levels are part of the rating method, so every app should draw the same ones, and each app should not keep its own copy of the lines.

Two words are already taken. `provisional` means a rating holds live updates not yet replayed (hard rule 3), and #418 also shows a rating that is not established as provisional to players. `established` is the engine's flag: OPEN-earned reliability at or above the engine's threshold (60.0 in parameter set `v1`) and at least 3 verified matches in the rating format.

## Decision

- **One enum, `reliability_level`, with three values.** `new`: reliability below 30. `building`: reliability from 30 up to, but not including, 60. `reliable`: reliability 60 or more and `established` true. A rating at 60 or more that is not established is `building`, so the level never says reliable while the engine says the rating is not established. This settles the overlap with #418.
- **The backend only labels the engine's output.** The level comes from the stored `reliability` and `established` of the same rating or history row, both the engine's own values (hard rule 2). `apps/ratings/reliability.py` holds the lines (`BUILDING_FROM`, `RELIABLE_FROM`) and `reliability_level()`. Nothing else in the backend decides a level.
- **The stored value, compared as is.** The stored reliability is compared exactly, with no further rounding and no tolerance, the way the backend compares stored values everywhere else. The engine reports reliability to one decimal place and tests its established threshold on that same reported value, so the level and `established` always read the same number. So 29.9 is `new`, 30.0 is `building`, and 59.6 is `building`. An app that rounds the number it shows (the player app rounds to a whole number, frontend#458) can show "60" next to `building`; it shows the level it is sent, and never derives one from the rounded number.
- **Where it appears.** Every rating and rating history item the API serves: the rating lookup, player search results, rating history, rankings, the partner rating lookup, partner player ratings and rating history, and the data export's ratings and rating history. The existing `reliability`, `established`, and `provisional` fields stay as they are.
- **Imported reliability gets no level.** `imported_reliability` never feeds `reliability_level` and has no level of its own (hard rule 5).
- **Stats means get no level.** The partner and opponent reliability means in player stats are means over several players. They have no `established` flag, so the rule for `reliable` cannot apply to them.

## Consequences

- Apps draw the levels from `reliability_level` and drop their own lines. The player app can retire its `RELIABLE_FROM` constant.
- Changing a line, or the established rule, changes what every app shows. It needs a new ADR, and the cached rating lookup's `KEY_VERSION` bumps with it (ADR 0108).
- The rating lookup's cached answer changed shape, so this change bumps `KEY_VERSION` to 2.
- The data export keeps `format_version` `"3"`: the field is only added, and a change that does not break readers keeps the version. A file built before this change has no `reliability_level`.
- On engine 1.0.0, `established` needs 3 verified matches. openpickleball/engine#164 proposes capping reliability below 60 until then, which would make the two agree on their own. The check stays, so the level never depends on that cap.
- Follow-up: whether the lines belong in the rating spec, so partner apps and other implementations use the same levels without reading this API, is left to the rating-spec repository.

## Alternatives considered

- **Two levels, reliable at 60.** Rejected by the project owner: players could not tell a brand-new rating from one that is nearly reliable.
- **Lines on the rounded value.** Rejected: the backend never rounds a stored value, and the engine tests its own threshold on the value it reports, not on a whole number.
- **`reliable` from reliability alone.** Rejected: a rating at 60 or more that is not established would be called reliable while the engine says it is not established.
- **Names `provisional` or `established` for a level.** Rejected: both already mean something else in the API.
