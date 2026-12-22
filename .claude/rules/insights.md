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
