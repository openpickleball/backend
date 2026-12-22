---
paths:
  - "apps/insights/**"
---

## Community stats

ADR 0153 (#720) sets the rules, CS1 to CS25. They are the one protection every community chart has, so a way around them is a security bug (hard rule 8). The operations in `apps/insights` are in "API". What a player sees about their own matches (the activity calendar, summary, and season recap) is not a community stat, so these rules do not cover it.

- `apps/insights/disclosure.py` is the one way out (CS22, #721). No other code may merge, hide, round, or withhold a group, or turn a raw count into a published one. It reads no row, clock, or setting, and it never logs. A new import or a `raise` with anything but a fixed text fails a test.
- The caller reads the rows. A player chart takes `percentile_population(format)` and nothing wider (CS1), with each player's own settings as `True` or `False` (CS2). A match chart takes `Match.objects.counted()` (CS4). `matches_by_month` takes the caller's own fixed first and last month, never the first match's. A prediction chart counts each match once, for one team, never once per team: 100 matches entered for both teams would pass CS11's 200. Its groups are fixed, and one that is not passed shows as "fewer than 20".
- Never store, log, or return what goes in, or put it in a task's arguments or result. A release stores only the `Disclosure`, `METHODS_VERSION`, the engine and parameter versions, and its date. `Disclosure.large_enough` names hidden groups: store it for the next release's `previous`, and never return it to anyone (CS22).
- `previous` is the last release's `large_enough` for the same chart and format. Pass an empty one when there is none, or when that release was withdrawn (CS21).
- Give `METHODS_VERSION` a new value when a change to the module changes what it publishes. A rule changes only through a new record.
- Every rule has a test named for it (`test_csNN_`), and `test_every_rule_has_a_test` fails when one is missing. `test_disclosure_hidden_counts.py` looks for a hidden count that can be worked out: add a new player chart to it. `test_cs23_...` covers every operation under `/api/v1/insights/`, a new one included.
- Releases (`apps/insights/community.py`, #722): `CommunityRelease` has one row for each cadence, weekly or monthly, replaced in place. `release_charts(cadence, build)` is the only code that writes a release. It takes the advisory lock, then reads the row and the UTC day, and does nothing when the period has a release (CS21). Never add a way to force a second one. The one exception is the development seed (`apps/devdata/insights.py`, DEBUG only), which deletes the stored rows before it releases its own. `build` returns the `Disclosure`s, and an error in it leaves the last release. Read what goes into charts that can be compared in one query.
- The row stores `asdict()` of each `Disclosure.chart`, never of the `Disclosure`, and `large_enough` apart from it. The answer's query does not load `large_enough`. Log fixed text only.
- The weekly task (`apps.insights.tasks.release_weekly_charts`, the `ratings` queue) runs daily, so a failed Monday is repeated the next day. The runs after a release do nothing.
- `withdraw_chart()` (the `withdraw_community_chart` command, `docs/runbook.md`) deletes a chart and its `large_enough` from every release that has it, and keeps each release's date. The chart comes back with the next release: in the next period when the withdrawn one is from this period, or at the next daily run when it is older (this week's run failed or has not come yet).
- `matches_by_month` shows the 12 months that end with the release day's UTC month. A counted match can be dated the next day in UTC, so one in the next month is left out of that chart, and still counts by weekday and format.
