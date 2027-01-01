# 0187. Sign-up and a login can tell if an address has an Account

- Status: Proposed
- Date: 2027-01-01
- Amends: [ADR 0014](0014-headless-account-authentication.md), [ADR 0017](0017-signup-age-screen.md), and [ADR 0094](0094-keep-signup-details-until-the-player-exists.md) (sign-up's own answer still does not say whether an address is taken, but a login after it can)

This answers part of issue #978.

## Context

Sign-up gives the same answer whether or not an Account has the address (ADR 0014). Someone can still find out: they sign up with the address and a password of their own, then log in with both, and the login's answer differs. The time sign-up takes may tell the same, because OPEN does less work for a taken address.

## Decision

OPEN accepts this. Nothing in the code changes. The reasons:

- **Only the existence of an Account is learned.** The answers give no name, no rating, and no access to the Account.
- **Each address costs a sign-up, and a login for a sure answer. Both are limited.** One client IP address gets 20 sign-ups and 30 logins a minute, and 10 failed logins a minute (`ACCOUNT_RATE_LIMITS`, ADR 0047).
- **The owner of a taken address is told.** They get an email that someone tried to sign up with it, at most one every 3 minutes.
- **Hiding it would confuse new players.** A player who has not verified their address yet, and logs in with the correct password, is told to verify it. To hide the difference, OPEN would have to tell them that the password is wrong.

## Consequences

- This is a real gap. Sign-up is built not to tell whether an address has an Account, and this is a way around that. Someone who wants to know about one address can find out.
- The limits slow down a long list of addresses. They do not stop it, and someone with many IP addresses gets more tries.
- Checking an address that has no Account creates an unverified one, and sends that address a verification email.
- Sign-up's own answer and the password reset request's answer stay the same for every address. Keep them so: this record covers only the login after a sign-up and the time sign-up takes.

Look at this again when:

- the sign-up or login limits show signs that someone tests many addresses (the Security tab of the Operations page counts what each limit refused), or
- allauth offers a way to hide it that does not confuse players who have not verified.

## Alternatives considered

- **Answer a login to an unverified Account as a wrong password,** and email the verification link again. Rejected for now, for the reason above.
- **Only make sign-up do the same password work for a taken address.** Rejected. It would gain little while the login's answer says the same, and other work would still differ.
