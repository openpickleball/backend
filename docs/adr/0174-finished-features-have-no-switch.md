# 0174. A finished feature has no switch

- Status: Proposed
- Date: 2026-12-28

This is the decision record for issue #900. It amends [ADR 0107](0107-profile-pictures-behind-a-setting.md), [ADR 0145](0145-rating-change-emails.md), [ADR 0146](0146-match-prediction.md), [ADR 0149](0149-rating-card-only-on-linked-apps.md), [ADR 0160](0160-simulating-how-a-score-moves-a-rating.md), [ADR 0172](0172-a-club-has-a-picture.md), and [ADR 0173](0173-players-join-clubs.md). Each of them put a finished feature behind a setting. The rest of each record stays.

## Context

Seven settings held back finished features in production: `MATCH_PREDICTIONS_ENABLED`, `RATING_SIMULATIONS_ENABLED`, `RATING_CARDS_ENABLED`, `RATING_CHANGE_EMAILS_ENABLED`, `PROFILE_PICTURES_ENABLED`, `CLUB_PICTURES_ENABLED`, and `CLUB_MEMBERS_ENABLED`. Most waited for a Privacy Policy that describes the feature.

Each one made two versions of the same feature. The off version had its own answers, tests, and documentation, and nobody would use it again after the launch. OPEN has no real players yet, so holding back a feature protects nobody today.

## Decision

- **A finished feature is on wherever the code runs.** The seven settings are gone, and so are the answers a feature gave while it was off. A variable left in an environment does nothing.
- **What must come first is a condition of the release.** The policy, the message to players, and the storage are steps in `docs/runbook.md`, not a setting.
- **A setting that describes an environment stays.** `STATUS_CHECKS_ALERT_ENABLED`, `OPEN_SANDBOX`, `DATABASE_POOLED`, `CSP_REPORT_ONLY`, and `SENTRY_ENABLE_LOGS` are examples. So do the sign-in providers, which need credentials.
- **Every other rule stays.** Who may see, join, upload, or ask is decided as before.
- **The app starts without a picture bucket.** With DEBUG off and no bucket, every picture call is refused, and an upload answers 503. Setting one of the other storage variables without the bucket still stops startup, because that is a mistake.
- **`repair_club_members` replaces `prepare_club_members`.** It removes the memberships of deleted players and hides the Clubs of players aged 13 to 17. Both are right at any time. The earlier command also made the memberships match the home clubs. That was right only before the first join, and now a player can join from the first minute.

## Consequences

- Turning a feature off in production now needs a new release or a rollback. There is no variable to change in a hurry.
- The release before this one still reads the variables. A rollback to it turns off every feature whose variable is not set, and `docs/runbook.md` has the effects.
- For some minutes of the deploy, the release before this one runs on the new database. It can let a player aged 13 to 17 show their home club. No member list, search, or count includes that player, because it also needs `search_visibility`, which is locked before 18. The repair command then hides the setting.
- A home club changed in those minutes leaves the earlier membership. OPEN cannot tell it from a Club the player chose, so the player settles it.

## Alternatives considered

- **Keep the switches until each policy is published.** Refused: they are dead code soon after, and each one doubles what to test.
- **Refuse to start without a bucket.** Refused: a copy of OPEN with no pictures would not start at all, and sign-in and ratings do not need pictures.
- **Use local files without a bucket.** Refused: a container's files are lost at the next deploy, and a deletion would look done when it is not.
- **Repair the memberships every day.** Refused: only a release from before Club members makes the wrong rows, so a daily task would find nothing.
