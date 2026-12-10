# 0122. Sign-up closed until the pilot opens

- Status: Accepted
- Date: 2026-12-09

This answers part of issue #68.

## Context

Production holds made-up data only. Before real players join, the pilot notice has a public comment period, the production database is recreated, and the policies are published (#68). Since #304 the PWA is hosted at `app.openpb.org`, so anyone who finds it can sign up. Until now nothing could keep sign-up closed: OPEN's adapter did not override allauth's `is_open_for_signup`, so it was always open.

## Decision

- **One setting.** `SIGNUP_OPEN` (a `_flag()`) decides whether a new Account may sign up. Unset or empty, it is open with DEBUG on and closed with DEBUG off, so a production deploy that forgets it stays closed. Any value that is not a true or false word stops startup, naming the variable and never the value.
- **Through allauth.** `AccountAdapter.is_open_for_signup` returns the setting, read on each call. allauth's sign-up then answers 403, and so do OPEN's age check and password check, which ask the adapter in sign-up's order. allauth's config (`GET /_allauth/{client}/v1/config`) reports `account.is_open_for_signup`, so the PWA can show that sign-up is closed.
- **Nothing else closes.** Login, password reset, email verification of an earlier sign-up, and every API operation keep working. A superuser can still add an Account in the admin.
- **Opening is a reviewed change.** Production sets `SIGNUP_OPEN` to `"false"` in `.do/production.yaml`. Deploy changes only the image in the live spec, so a maintainer applies the value to the live spec by hand, like any spec change. It turns `"true"` only after the pilot notice's comment period ends: first in a pull request a maintainer reviews, then by the same edit to the live spec. There is no staff toggle in the admin or the Operations page.
- **Tests run open.** The test overrides set it true whatever `.env` says, and the tests that need it closed close it with the `settings` fixture.

## Consequences

- The first production deploy of this change closes sign-up, even before the live spec carries the value, because DEBUG is off there. Any made-up Account already there keeps working.
- A rollback to a release from before this change opens sign-up again, with no startup error, because that release ignores the setting.
- A closed sign-up gets allauth's 403 whether or not the address is taken, so it reveals nothing about which addresses have Accounts.
- Opening sign-up needs a spec change and a new deployment. That is slower than a toggle, but it leaves a reviewed record of when and why it opened.
- The PWA must read `is_open_for_signup` and show a closed state instead of a form that always fails. That change belongs to the frontend repository.
