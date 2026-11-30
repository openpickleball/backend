# 0082. Holding an Account until it accepts new agreement versions

- Status: Proposed
- Date: 2026-11-30

This answers the first task of issue #237. It waits on the project owner's decision (see Open question). Nothing in it is built yet.

## Context

Sign-up records which version of the Terms of Service and the Privacy Policy an Account accepted (#222, ADR 0026): one `accounts.AgreementAcceptance` row per agreement, with the version from settings (`TERMS_OF_SERVICE_VERSION`, `PRIVACY_POLICY_VERSION`) and the time. When openpb.org publishes a new version and the setting moves with it, existing Accounts have accepted only the old one. Accounts made before #222, and Accounts made by staff or `createsuperuser`, have no row at all.

The project owner decided on 2026-11-24 that a new version is accepted again at the player's next sign-in. The issue's acceptance criteria say that after a version bump, an Account that accepted only the old version must accept the new one before it can use the API, and that each acceptance is recorded with the agreement, version, and time.

This record decides how such an Account is held, and what still works while it is held. Two places can hold it:

- **allauth's headless login flow.** allauth runs a list of login stages after the password (`AccountAdapter.get_login_stages()`: email verification, then MFA). A stage that is not done answers 401 with a flow marked `is_pending` (for example `{"id": "mfa_authenticate", "is_pending": true}`), and the session is not signed in until every stage is done. Both headless clients already handle this for MFA: the browser client keeps the pending login in its session cookie, and the app client keeps it in the session its `X-Session-Token` names.
- **OPEN's first-party API.** Every first-party operation is protected by `account_auth` (`config/auth.py`), which already refuses some signed-in Accounts with a 403 and a stable code: `mfa_required` for an Account that must use two-factor authentication and has no method, and for any Account with a method whose session did not pass it (ADR 0043). Both clients go through the same check (`SessionTokenAuth` for the app client, `SessionAuth` for the browser client).

## Options

### A. A pending stage in allauth's login flow

OPEN adds its own login stage (for example `accept_agreements`) after the MFA stage. An Account that has not accepted the current versions gets allauth's 401 with that flow pending, on both clients, and OPEN serves an endpoint under `/_allauth/{client}/v1/` that records the acceptance and finishes the stage. allauth has no headless endpoint for a stage it does not know, so OPEN writes and maintains that view for both clients, as it does for the MFA views.

- It matches the owner's words most closely: the question comes at sign-in, before the Account is signed in.
- It holds nothing already signed in. A session that signed in before the version bump keeps working until it ends, up to `SESSION_MAX_AGE_DAYS` (or the shorter organizer lifetime, ADR 0057). The acceptance criterion ("before it can use the API") would not hold for those sessions unless OPEN also ends every session at a bump, which signs every player out of every device.
- A held Account is not signed in, so nothing that needs a signed-in session works: not account deletion (#116), not the data export (#39), not the session list, and not the reauthentication both of those need. Only abandoning the flow (allauth's logout, which clears the pending login) works. Keeping deletion and export open would mean serving them inside a pending login, which allauth does not support.
- The pending login lasts allauth's `ACCOUNT_LOGIN_TIMEOUT` (15 minutes by default; OPEN does not change it), so a player who reads the documents slowly starts the login again.
- Passkey login (`auth/webauthn/login`) runs the same stages, so it is covered.

### B. A 403 with its own code on first-party operations (recommended)

`account_auth` gains a second check after the MFA check: an Account that has not accepted at least the current version of each agreement (see Proposed decision, item 1) gets 403 with code `agreements_required` (a fixed message, the shape of `mfa_required`) on every first-party operation, except the few listed below. The check reads the Account's acceptance rows, which can share the query the MFA check already runs. allauth's sign-in is unchanged: the player signs in, and the first API call tells the client to ask.

- It holds every session, old and new, on its next request, so the acceptance criterion holds without ending any session. A version bump takes effect on the next request after the setting changes.
- Both clients get the same answer from the same code path, as with `mfa_required`. The app and the web app each handle one more stable error code.
- allauth's own endpoints are not behind `account_auth`, so logout, the session list, password change, MFA, email management, and reauthentication keep working without any exemption.
- It differs from the owner's words in one way: a player already signed in when the version changes is asked at their next API call, not at their next sign-in.

### C. Both

The login stage for new sign-ins and the 403 for sessions that already exist. It asks at sign-in and holds old sessions, but it is two paths to build, test, and keep in step on both clients, and the stage still blocks deletion and export at sign-in.

### Not considered further

- **A notice without a hold** (a flag in a response, a banner in the app). It does not meet the acceptance criterion.
- **Ending every session at a version bump**, so that option A alone covers everyone. It signs every player out of every device for a document change, and it still blocks deletion and export behind the new terms.

## Proposed decision

Option B, pending the owner's decision.

1. **Who is held.** An Account is held when, for either agreement, it has no `AgreementAcceptance` row whose version is at least the current one in settings (so rolling a setting back does not hold an Account that accepted the newer version). This includes Accounts with no rows at all (made before #222, or by staff or `createsuperuser`). Only the agreement that changed is asked for again: an Account that accepted the current Terms of Service but an old Privacy Policy is asked for the Privacy Policy only.
2. **What the hold is.** `account_auth` refuses a held Account with 403 `agreements_required`, after authentication, after the CSRF check for the browser client, and after the MFA check, so the answers already defined keep their order: no Account is 401, a missing CSRF token is 403 from the CSRF check, and an Account that needs MFA first gets `mfa_required`. Operations open to anyone (`auth=None`, such as the public ratings reads) are not affected, and neither are partner operations, which use partner tokens and not `account_auth` (ADR 0067).
3. **What keeps working while held.**
   - Everything under allauth's headless API on both clients: logout, the session list and ending sessions, password change and reset, MFA, email management, and reauthentication. None of these is behind `account_auth`.
   - Account deletion (`delete_current_account`, #116, ADR 0048), with its reauthentication requirement unchanged. Leaving must never need agreeing to new terms first.
   - The data export (`request_data_export` and `download_data_export`, #39, ADR 0051), with their reauthentication and key rules unchanged. Players can always export their data (hard rule 7).
   - Reading the current Account (`get_current_account`), so a client can show who is signed in while it asks.
   - Two new operations: one that reads the current versions and which ones the Account still has to accept, and one that records the acceptance.
   These operations use an `account_auth` variant that skips only the agreements check, never the MFA check. The variant keeps the two security scheme names (`SessionTokenAuth`, `SessionAuth`). A test lists the exempt operations by `operation_id`, so a new exemption is a visible change, and the test that every signed-in operation uses `account_auth` accepts the variant for those operations only.
4. **Recording the acceptance.** The accept operation takes the same booleans as sign-up (`accepted_terms`, `accepted_privacy`). Each agreement the Account still has to accept must be JSON `true` (a strict boolean, so `"true"` is refused), or it gets the API's 422 `validation_error` with one `errors` item on that field and the sign-up's fixed messages ("Accept the Terms of Service.", "Accept the Privacy Policy."). It writes one new `AgreementAcceptance` row per such agreement, with the version in settings when the request arrives and the time, in one transaction, and leaves the older rows in place as the history (ADR 0026 already allows one row per version). Accepting again when nothing is pending changes nothing and succeeds. The operation locks the Account row first, so two accepts at the same moment both succeed and write one row per agreement, never a 500 from the unique constraint. As at sign-up, the request does not name a version, so a player who read a page that changed while they read it accepts the version in settings; the window is small because the setting moves in the same release as the page.
5. **Both clients.** The accept and read operations live in OPEN's API at `/api/v1/` like every other first-party operation, so the app client sends its `X-Session-Token` and the browser client its session cookie and CSRF token, with no allauth view to override. Tests drive each exempt operation, a held operation, and the acceptance on both clients, and the OpenAPI document lists the new operations and the 403 on the held ones.
6. **Audit and data.** An acceptance records no Audit Event beyond the row, which already holds the agreement, version, and time. The rows stay in the personal data inventory and the data export as they are now. Account deletion keeps deleting them (ADR 0048).

## Open question for the owner

The owner decided that a new version is accepted "at the player's next sign-in". Option B asks a player who is already signed in at their next API request instead, which is sooner than their next sign-in. Option A asks exactly at sign-in, but leaves sessions that were signed in before the change working until they end (up to `SESSION_MAX_AGE_DAYS`), and while it asks, the player cannot delete their Account or export their data without accepting first.

Which should OPEN do?

1. **Option B** (recommended): hold every signed-in Account on its next API request, with deletion, export, and allauth's account endpoints still open.
2. **Option A**: hold only at sign-in, and accept that existing sessions keep working until they end, and that deletion and export wait behind the new terms during that sign-in.
3. **Option C**: both.

Two smaller choices go with it, and the proposal above takes the first answer of each:

- Ask again only for the agreement that changed, or for both whenever either changes.
- Whether staff and superuser Accounts are held on the API like any other Account. The admin site is not behind `account_auth`, so it stays open either way.

## Consequences (if option B is accepted)

- A version bump in settings holds every Account that has not accepted it on its next first-party API call. The web app (openpickleball/frontend) must handle `agreements_required` by showing the changed documents and calling the accept operation, on every screen that calls the API.
- Accounts with no acceptance rows (made before #222, or by staff) are held until they accept, which also fills the record for them.
- Each first-party request reads the acceptance rows. The check should share the MFA check's query, or the cost is one more indexed query per request.
- The rest of #237 (the accept operation, the hold, and the tests on both clients) is built after the owner decides, and this record's status moves to Accepted in that pull request.
