# Architecture decision records

Each file in this directory records one significant decision about how the backend is built, and why. Records explain the reasoning to future contributors, so that a decision can be questioned on its merits instead of guessed at.

## When to write one

Write a record when a choice is hard to reverse or affects more than one part of the system. Examples: language and framework, database, how the backend calls the engine, authentication, API versioning, how the Ledger is stored, data retention and deletion.

Small, local choices belong in code comments or the pull request description.

## How to write one

1. Copy the template below into a new file named `NNNN-short-title.md`, using the next unused number.
2. Set the status to `Proposed` and open a pull request linked to an issue.
3. When the pull request merges, change the status to `Accepted`.
4. Never edit the decision of an accepted record. To change it, write a new record and set the old one's status to `Superseded by NNNN`.

## Template

```markdown
# NNNN. Title

- Status: Proposed | Accepted | Superseded by NNNN
- Date: YYYY-MM-DD

## Context

What problem or question needs a decision, and what constraints apply (charter, privacy, security, volunteer capacity).

## Decision

What we chose, stated plainly.

## Consequences

What becomes easier, what becomes harder, and what we will need to revisit.

## Alternatives considered

Each option we rejected, and why.
```

## Planned records

Many decisions are already made in GitHub issue #1 (the backend plan). Records turn them into permanent documents. Choices from issue #1 that may deserve a record later: how the append-only Ledger is enforced, and incremental updates versus replay (Q6). Engine pinning (Q4) is recorded in ADR 0095. The partner Application model (Q3) is recorded in ADR 0010.

## Index

Add each record here when it merges.

- [0001. Why Django](0001-django.md) (issue #16)
- [0002. Player identity: no unclaimed players, and no opt-out](0002-player-identity.md) (issue #18)
- [0003. Email identity for Accounts](0003-email-identity-for-accounts.md) (issue #3)
- [0004. Settings from the environment, secure by default](0004-settings-from-the-environment.md) (issue #4)
- [0005. API versioning and error format](0005-api-versioning-and-error-format.md) (issue #5)
- [0006. Celery queues and broker](0006-celery-queues-and-broker.md) (issue #9)
- [0007. An append-only audit log enforced in the database](0007-append-only-audit-log.md) (issue #17)
- [0008. Public identifiers: OPEN Codes](0008-public-identifiers.md) (issue #92)
- [0009. Personal data: what OPEN collects and how it is protected](0009-personal-data.md) (issue #93)
- [0010. Partner applications: a swapped OAuth Application model](0010-partner-application-model.md) (issue #22)
- [0011. Duplicate match detection](0011-duplicate-match-detection.md) (issue #25)
- [0012. Match submission permissions](0012-match-submission-permissions.md) (issue #79)
- [0013. Match confirmation and changes](0013-match-confirmation-and-changes.md) (issue #26)
- [0014. Headless account authentication](0014-headless-account-authentication.md) (issue #30)
- [0015. First-party match endpoints](0015-first-party-match-endpoints.md) (issue #31)
- [0016. Email through an outbox and the email queue](0016-email-outbox.md) (issue #35)
- [0017. The signup age screen and the 13-and-older rule](0017-signup-age-screen.md) (issue #114)
- [0018. Player search by display name](0018-player-search-by-display-name.md) (issue #191; amended for search by region and city, #384)
- [0019. Gender division required at signup](0019-gender-division-required-at-signup.md) (issue #215)
- [0020. An age check before the rest of signup](0020-signup-age-check.md) (issue #223)
- [0021. Organizers are the only trusted submitters](0021-organizers-are-the-trusted-submitters.md) (issue #227)
- [0022. First and last name and a place at signup](0022-name-and-place-at-signup.md) (issue #221)
- [0023. Birth year and month and gender division are set once](0023-birth-and-division-set-once.md) (issue #225)
- [0024. Engine match type, confirmers, and a stored rating format](0024-engine-match-type-confirmers-and-rating-format.md) (issue #44)
- [0025. Rating state, rating history, and replay provenance](0025-rating-state-history-and-replay-provenance.md) (issue #45)
- [0026. Accepting the legal agreements at signup](0026-legal-agreements-at-signup.md) (issue #222)
- [0027. Live rating updates and the engine snapshot](0027-live-rating-updates-and-engine-snapshot.md) (issue #46)
- [0028. Rating replays after match changes](0028-rating-replays-after-match-changes.md) (issue #47)
- [0029. Moderator review in the admin](0029-moderator-review-in-the-admin.md) (issue #40)
- [0030. API throttling per Account and per client IP](0030-api-throttling.md) (issue #34)
- [0031. Rating lookup, rating history, and a setting for current ratings](0031-rating-lookup-and-history.md) (issue #53)
- [0032. Submission batches and moderator bulk void](0032-submission-batches-and-bulk-void.md) (issue #205)
- [0033. Audit access changes from the admin and services, with an explicit actor](0033-audit-access-changes-from-the-admin.md) (issue #158)
- [0034. Match and player issues are settled at the lowest level](0034-lowest-level-resolution.md) (issue #265)
- [0035. A stored match type, and what may change on an Event with matches](0035-stored-match-type-and-event-changes.md) (issue #163)
- [0036. CSV results files](0036-csv-results-files.md) (issue #71)
- [0037. Players report Organizers to OPEN Moderators](0037-organizer-reports.md) (issue #271)
- [0038. Postgres connection pool](0038-postgres-connection-pool.md) (issue #60)
- [0039. A password check before the rest of signup](0039-signup-password-check.md) (issue #289)
- [0040. Security headers, cookies, and a body limit](0040-security-headers-and-cookies.md) (issue #102)
- [0041. Players are told about matches a trusted submitter records](0041-recorded-match-notices.md) (issue #208)
- [0042. Health probes from the platform](0042-health-probes-from-the-platform.md) (issue #61)
- [0043. Two-factor authentication with TOTP and recovery codes](0043-mfa-totp-and-recovery-codes.md) (issue #99)
- [0044. OPEN branding and logo in emails](0044-email-branding.md) (issue #306)
- [0045. A private, MFA-only, fully audited admin](0045-harden-the-admin.md) (issue #101)
- [0046. Encrypt personal data fields and audit staff access](0046-encrypt-personal-data-fields.md) (issue #115)
- [0047. Account security: login limits, breached passwords, session lifetimes, and sign-in alerts](0047-account-security-limits-and-sessions.md) (issue #100)
- [0048. Account deletion: what goes, what stays, and how a Player is shown](0048-account-deletion.md) (issue #116)
- [0049. Flag unusual submissions from trusted submitters](0049-flag-unusual-submissions.md) (issue #206)
- [0050. An Account reads its own Organizer memberships](0050-own-organizer-memberships.md) (issue #301)
- [0051. Player data export](0051-player-data-export.md) (issue #39)
- [0052. Plausibility checks: Event dates and a player's daily matches](0052-plausibility-checks-event-dates-and-player-daily-matches.md) (issue #207)
- [0053. A match shows its Event, Organizer, and Club](0053-match-shows-event-organizer-and-club.md) (issue #302)
- [0054. Organizer self-service: create, invite members, request verification](0054-organizer-self-service.md) (issue #229)
- [0055. Club self-service: profiles, admins, and Club Organizer Grants](0055-club-self-service.md) (issue #230)
- [0056. Passkeys (WebAuthn) for the browser client](0056-passkeys.md) (issue #117)
- [0057. Organizer and Club admin security](0057-organizer-and-club-admin-security.md) (issue #232)
- [0058. The full recompute command](0058-full-recompute-command.md) (issue #48)
- [0059. Moderator removal of an under-13 player's personal data](0059-moderator-removal-of-an-under-13-player.md) (issue #190)
- [0060. Scheduled replays for reliability decay](0060-scheduled-replays-for-reliability-decay.md) (issue #52)
- [0061. A PWA for the MVP, and the openpb.org subdomain layout](0061-pwa-and-subdomain-layout.md) (issue #182)
- [0062. The display name is built from the signup names](0062-display-name-from-signup-names.md) (issue #354)
- [0063. The API's hosts, their routes, and where the admin answers](0063-api-hosts-routes-and-admin.md) (issue #183)
- [0064. Vetting Organizers and Partner Applications](0064-organizer-and-application-vetting.md) (issue #370)
- [0065. One SSRF-safe client for outbound HTTP requests](0065-outbound-http-client.md) (issue #120)
- [0066. A read-only Operations page for staff](0066-staff-operations-page.md) (issue #141)
- [0067. Bearer token authentication for partner operations](0067-partner-bearer-authentication.md) (issue #27)
- [0068. Client credentials tokens: scopes, Scope Sets, and lifetimes](0068-client-credentials-scopes-and-token-lifetime.md) (issue #28)
- [0069. A public rating status for the status page](0069-public-rating-status.md) (issue #140)
- [0070. The legal name is derived from the first and last name](0070-derive-the-legal-name.md) (issue #389)
- [0071. Player profile pictures](0071-player-profile-pictures.md) (issue #169)
- [0072. One list of a player's own matches, filtered by states from their side](0072-my-matches-state-filter.md) (issue #338)
- [0073. Player stats, and the match behind each rating change](0073-player-stats-and-the-match-behind-each-rating-change.md) (issue #359)
- [0074. Player rankings by rating format and area](0074-player-rankings.md) (issue #259)
- [0075. In-app notifications and web push for match notices](0075-in-app-notifications-and-web-push.md) (issue #369)
- [0076. Structured logs, request IDs, and a worker heartbeat](0076-structured-logs-and-worker-heartbeat.md) (issue #66)
- [0077. Leaving rankings: area, gender division, or all](0077-leaving-rankings.md) (issue #322)
- [0078. Partner records and head-to-head records](0078-partner-records-and-head-to-head.md) (issue #56)
- [0079. Peak ratings: a window peak and a lifetime high](0079-peak-ratings.md) (issue #174)
- [0080. A player's profile shows an age group and gender division](0080-profile-age-group-and-gender-division.md) (issue #404)
- [0081. Tell the old address when the login email changes](0081-tell-the-old-address-when-the-login-email-changes.md) (issue #420)
- [0082. Holding an Account until it accepts new agreement versions](0082-holding-an-account-until-it-accepts-new-agreement-versions.md) (issue #237)
- [0083. Interim platform player links, confirmed by Organizers](0083-interim-platform-player-links.md) (issue #82)
- [0084. A recent reauthentication before changing the login email](0084-reauthentication-before-changing-the-login-email.md) (issue #427)
- [0085. Partner match submission and reads of its own matches](0085-partner-match-submission-and-reads.md) (issue #32)
- [0086. Partner rating reads and the batch rating lookup](0086-partner-rating-reads.md) (issue #83)
- [0087. Database users and TLS to the data stores](0087-database-users-and-data-store-tls.md) (issue #103)
- [0088. A bound on the readiness query, and App Platform alerts](0088-readiness-query-bound-and-app-platform-alerts.md) (issue #66)
- [0089. Off-platform backups by a pull model, and the restore drill](0089-off-platform-backups-pull-model.md) (issue #67)
- [0090. Partner correction and void of its own matches](0090-partner-match-correction-and-void.md) (issue #33)
- [0091. Partner bulk match submission](0091-partner-bulk-match-submission.md) (issue #72)
- [0092. Checking a partner bulk request without recording it](0092-partner-bulk-check.md) (issue #296)
- [0093. One retry on the broker's sync pool, none on its waiting connection](0093-broker-sync-pool-retry.md) (issue #468)
- [0094. Keep signup details until the Player exists](0094-keep-signup-details-until-the-player-exists.md) (issue #476)
- [0095. Install the engine from PyPI](0095-install-the-engine-from-pypi.md) (issue #480)
- [0096. The engine version in the rating status](0096-engine-version-in-the-rating-status.md) (issue #482)
- [0097. Match and rating history visible to every signed-in player](0097-match-and-rating-history-visible-to-signed-in-players.md) (issue #459)
- [0098. A player previews their own profile as other signed-in players see it](0098-preview-own-profile-as-signed-in-players-see-it.md) (issue #440)
- [0099. Self-reported matches count toward reliability at launch, for now](0099-self-reported-matches-count-toward-reliability-at-launch.md) (issue #418, replaced by 0161)
- [0100. The my matches filter lists each match under its one viewer state](0100-my-matches-filter-on-viewer-state.md) (issue #445)
- [0101. The rating change on each of a player's own matches](0101-rating-change-on-my-matches.md) (issue #465)
- [0102. Stable codes for every 409, and the verification request form for its admins](0102-stable-409-codes-and-the-verification-request-form.md) (issue #470)
- [0103. Singles and doubles are the only official ratings](0103-singles-and-doubles-are-the-only-official-ratings.md) (issue #499)
- [0104. The email logo request stays out of OPEN's logs, and BACKEND_URL is optional](0104-email-logo-kept-out-of-logs-and-optional-backend-url.md) (issue #306)
- [0105. A two-factor reauthentication before an Account with MFA adds a login email or changes its MFA](0105-two-factor-reauthentication-before-adding-a-login-email.md) (issue #464)
- [0106. The rating change on a single match](0106-rating-change-on-a-single-match.md) (issue #500)
- [0107. Player profile pictures, behind a setting](0107-profile-pictures-behind-a-setting.md) (issue #169)
- [0108. A cache for the rating lookup, keyed by viewer class and cleared after commit](0108-rating-lookup-cache.md) (issue #54)
- [0109. Rating percentiles among players in rankings](0109-rating-percentiles.md) (issue #57)
- [0110. Three reliability levels, sent with every rating](0110-reliability-levels.md) (issue #488)
- [0111. SLSA provenance for release assets, with the generator called by tag](0111-slsa-provenance-for-release-assets.md) (issue #399, replaced by 0120)
- [0112. A coarse public status page, and detailed monitoring for maintainers only](0112-public-status-page-and-internal-monitoring.md) (issue #139)
- [0113. Partners rotate their own client secret, with a short overlap](0113-partner-client-secret-rotation.md) (issue #118)
- [0114. Where the partner sandbox runs](0114-where-the-partner-sandbox-runs.md) (issue #74)
- [0115. Log in with OPEN: authorization code with PKCE, consent in the PWA, and player-proven links](0115-log-in-with-open.md) (issue #75)
- [0116. Remembered Log in with OPEN consent, per application and scope](0116-remembered-link-consent.md) (issue #76)
- [0117. A player lists and removes the apps they linked](0117-player-removes-a-linked-app.md) (issue #77)
- [0118. Organizers grant a platform's application themselves](0118-organizer-application-grants-self-service.md) (issue #231)
- [0119. No derived legal name: the first and last name only](0119-no-derived-legal-name.md) (issue #507)
- [0120. GitHub attestations for release assets](0120-github-attestations-for-release-assets.md) (issue #399)
- [0121. Partner API versioning, deprecation, and changelog](0121-partner-api-versioning-and-deprecation.md) (issue #521; amended for the start of the promise, #916)
- [0123. Players aged 13 to 17 in partner sharing](0123-players-aged-13-to-17-in-partner-sharing.md) (issue #535)
- [0124. The public Organizer listing on openpb.org](0124-public-organizer-listing.md) (issue #539)
- [0125. The moderator bulk void runs in the background](0125-bulk-void-in-the-background.md) (issue #542)
- [0126. Organizers list, add, correct, and void their Event's matches](0126-organizer-match-management.md) (issue #566)
- [0127. Match notices go out as one hourly digest, within a daily email budget](0127-notice-digest-and-daily-email-budget.md) (issue #37)
- [0128. Approved apps submit matches directly](0128-approved-apps-submit-matches-directly.md) (issue #553)
- [0129. The API reference page at /api/v1/docs](0129-api-reference-page.md) (issue #578)
- [0130. Organizer members change matches they played in](0130-organizer-members-change-matches-they-played-in.md) (issue #596)
- [0131. Players dispute an organizer's void](0131-players-dispute-an-organizers-void.md) (issue #586)
- [0132. A player's age, the 50+ age group, and what partners see](0132-a-players-age-and-what-partners-see.md) (issue #563)
- [0133. Matches played more than 30 days ago are refused](0133-matches-older-than-30-days-are-refused.md) (issue #594)
- [0134. Partners register webhook endpoints, checked at registration](0134-webhook-endpoint-registration.md) (issue #84)
- [0135. Webhook events are written with the change, one row per endpoint](0135-webhook-events-outbox.md) (issue #85)
- [0136. Webhook events are signed, and Postgres says when one is due](0136-signed-webhook-delivery.md) (issue #86)
- [0137. OPEN turns off a webhook endpoint that keeps failing](0137-failing-webhook-endpoints-are-turned-off.md) (issue #87)
- [0138. Webhook test events exist only in the sandbox, which may reach the partner's machine](0138-webhook-test-events-in-the-sandbox.md) (issue #88)
- [0139. A deleted player shows as "Deleted player", an inactive one as "Inactive player"](0139-deleted-and-inactive-player-labels.md) (issue #659)
- [0140. A public rating card that any website can frame](0140-public-rating-card.md) (issue #96)
- [0141. The rating card script shows the hosted card in a frame](0141-rating-card-script.md) (issue #121)
- [0142. Generated Python and TypeScript clients for partners](0142-generated-partner-clients.md) (issue #523)
- [0143. Public network stats show rounded counts, and none under 10](0143-public-network-stats.md) (issue #580)
- [0144. Volunteers tune the engine on a de-identified copy of the counted matches](0144-de-identified-engine-dataset.md) (issue #485)
- [0145. One daily email about a player's rating changes, off until the Privacy Policy lists it](0145-rating-change-emails.md) (issue #58)
- [0146. Match predictions use only ratings the player can already see](0146-match-prediction.md) (issue #261)
- [0147. Signed-in players see a Club's Events, not who runs them](0147-club-events-list.md) (issue #260)
- [0148. Two matches of the same teams on one day both count](0148-repeat-matches-on-one-day.md) (issue #712)
- [0149. The rating card shows only on apps the player linked](0149-rating-card-only-on-linked-apps.md) (issue #717)
- [0150. OPEN takes no external ratings](0150-no-external-ratings.md) (issue #746)
- [0151. Social login: the shared setup](0151-social-login-shared-setup.md) (issue #176)
- [0152. The pilot reset recreates the database on the same cluster](0152-pilot-reset-recreates-the-database.md) (issue #711, superseded on 2026-12-28)
- [0153. Rules for community stats](0153-rules-for-community-stats.md) (issue #720; the match charts by month, weekday, and format, #722, the rating spread, #723, the ratings by age and by division, #733, and the live predictions and the upset rate, #735, are built)
- [0154. An organizer voids a whole results upload](0154-organizers-void-a-results-upload.md) (issue #761)
- [0155. Previewing a results file without recording it](0155-previewing-a-results-file.md) (issue #760)
- [0156. The rating change on a player's match list](0156-rating-change-on-a-players-match-list.md) (issue #787)
- [0157. The evaluation reads a private export with OPEN Codes and real dates](0157-evaluation-export.md) (issue #789; built, and the policy describes it since version 29, with the estimated ratings of a scoring export since version 32; no export may run yet, see its runbook)
- [0158. Passkeys in the admin](0158-passkeys-in-the-admin.md) (issue #466; built)
- [0159. The MCP server: how it signs in, where it lives, and its license](0159-mcp-server-access-home-and-license.md) (issue #250; accepted; assistants as their own kind of application, #942, ADR 0180, their sign-in rules, #943, ADR 0188, OPEN's metadata document, #947, ADR 0190, what ends their access, #944, ADR 0191, the token exchange, #945, ADR 0189, and the reads that take its token, #946, ADR 0192, are built)
- [0160. Simulating how a score would move a rating](0160-simulating-how-a-score-moves-a-rating.md) (issue #736; built)
- [0161. Adopt engine 1.1.0 and end the launch choice on reliability](0161-adopt-engine-1-1-0.md) (issue #418; built, and the recompute runs after the deploy)
- [0162. Store what the engine reports for each match](0162-store-what-the-engine-reports-for-each-match.md) (issue #55; built, and needs one replay after the deploy)
- [0163. Each current rating says what would raise its reliability](0163-reliability-path-with-every-rating.md) (issue #567; built, and a recompute after the deploy fills the ratings stored before it)
- [0164. Live prediction results and the upset rate](0164-live-prediction-results.md) (issue #735; built)
- [0165. What the operations dashboard measures, keeps, and shows](0165-what-the-operations-dashboard-measures-keeps-and-shows.md) (issue #803; accepted; the store, #804, the chart components, #805, and the overview with its first tabs, #806, are built; its own Consequences name what each later issue built)
- [0166. Explain a match's rating change from the newest calculation](0166-explain-a-rating-change-from-the-newest-calculation.md) (issues #501 and #702; built)
- [0167. The rating card and the rating change email do not say "Provisional"](0167-no-provisional-label-for-readers.md) (issue #864; built)
- [0168. Where a player stands in their age group or division](0168-where-a-player-stands-in-their-group.md) (issue #738; built)
- [0169. OPEN reports its own late or failing scheduled jobs](0169-open-reports-its-own-late-scheduled-jobs.md) (issue #142; built)
- [0170. No rating shown below 2.0: the backend keeps the real rating and sends a shown one](0170-shown-ratings-never-below-2.md) (issue #863; built)
- [0171. Players report Clubs, and moderators rename them or take them down](0171-players-report-clubs-and-moderators-act-on-them.md) (issue #888; built)
- [0172. A Club has a picture](0172-a-club-has-a-picture.md) (issue #885; built)
- [0173. Players join Clubs, and a Club lists its members](0173-players-join-clubs.md) (issue #884; built)
- [0174. A finished feature has no switch](0174-finished-features-have-no-switch.md) (issue #900; built)
- [0175. A Club ranks its members](0175-a-club-ranks-its-members.md) (issue #886; built)
- [0176. A Club lists its matches](0176-a-club-lists-its-matches.md) (issue #887; built)
- [0177. A Club's match list has the matches of its Events](0177-a-clubs-match-list-has-its-events-matches.md) (issue #905; built)
- [0178. Load parameter set v2, and never compare a v1 rating with a v2 one](0178-load-parameter-set-v2.md) (issue #881; built)
- [0179. Partners and results files may give a start time](0179-optional-start-time.md) (issue #941; built)
- [0180. AI assistants are their own kind of application](0180-ai-assistants-are-their-own-kind-of-application.md) (issue #942; built)
- [0181. Pilot ratings name a published pilot spec](0181-pilot-ratings-name-a-pilot-spec.md) (issue #982; built)
- [0182. Email players when their password or sign-in methods change](0182-email-players-when-their-sign-in-methods-change.md) (issue #976; built)
- [0183. Application logs go to Sentry from the pilot](0183-application-logs-go-to-sentry-from-the-pilot.md) (issue #956; built, off until the pilot opens)
- [0184. Email moderators when a review opens](0184-email-moderators-when-a-review-opens.md) (issue #977; built)
- [0185. Suspend an application when its owner stops being an admin](0185-suspend-an-application-when-its-owner-stops-being-an-admin.md) (issue #978; built)
- [0186. Admins list and cancel open invites](0186-admins-list-and-cancel-open-invites.md) (issue #978; built)
- [0187. Sign-up and a login can tell if an address has an Account](0187-sign-up-and-login-can-tell-if-an-address-has-an-account.md) (issue #978; accepts how it works today)
- [0188. The sign-in rules for AI assistants](0188-sign-in-rules-for-ai-assistants.md) (issue #943; built)
- [0189. The MCP server exchanges a player's token for a short one](0189-the-mcp-server-exchanges-a-players-token.md) (issue #945; built; seven reads accept the new token, #946, ADR 0192)
- [0190. Publish the OAuth server metadata for AI assistants](0190-publish-the-oauth-server-metadata-for-ai-assistants.md) (issue #947; built, and its production route is added by hand after the release)
- [0191. What ends an AI assistant's access](0191-what-ends-an-ai-assistants-access.md) (issue #944; built)
- [0192. What an AI assistant may read](0192-reads-of-an-ai-assistant.md) (issue #946; built)
