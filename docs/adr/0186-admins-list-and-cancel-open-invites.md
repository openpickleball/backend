# 0186. Admins list and cancel open invites

- Status: Proposed
- Date: 2027-01-01
- Amends: [ADR 0054](0054-organizer-self-service.md) and [ADR 0055](0055-club-self-service.md) (an invite to a member's or a Club admin's address is stored too, and a removal also holds for the invites that are open at that moment)

This answers part of issue #978.

## Context

An Organizer Invite or a Club Invite is open for days. The admins share the work of deciding who joins, so each of them needs to see what is open and to take one back. And when an admin removes a person, that decision holds until somebody invites the person again.

## Decision

- **Every admin sees every open invite** of their Organizer or Club, newest first: who sent it, the role it gives, when it was sent, and when it ends. The rules are those of the member list: an admin with two-factor authentication, and the sender shown by Player code and display name.
- **Every admin can cancel any of them,** with a recent two-factor step. Its link stops working at once. One Audit Event records who did it. The admins of a Club that is taken down can list and cancel too, since both only take away.
- **The list never shows the invited address.** An address belongs to the person invited, who has agreed to nothing yet. No other answer of OPEN's shows one, and the audit log does not either. An admin can tell invites apart by sender, role, and time.
- **An invite is named by an opaque handle,** a keyed hash of its key's hash. It is not stored, and it says nothing about the row or the address. An unknown, used, expired, or malformed handle, and one of another Organizer's or Club's invite, all get the same 404.
- **A removed Account cannot accept an invite that was open at its removal,** whatever login address it has later. Each such invite stores the Account's row id. Anyone else can still accept it, and a new invite to the removed person works. Demotion does not do this, because the person is still a member.
- **An invite to a member's own address is stored like any other.** It is listed, it counts toward the limit, it can be canceled, it expires, and it is recorded. So the list and the limit answer alike for every address, and ADR 0054's rule holds: an admin is never told whether an address is a member's. Only the email differs. None goes to a member, and the invite's key is kept nowhere, so nobody can accept it.

## Consequences

- An admin who invites somebody who is a member already sees an open invite that nobody will accept. It ends on its own, or they cancel it.
- A mistyped address can be taken back at once, but the list does not say which address an invite went to.
- Removing a person also locks the open invites there. Account deletion locks all the invites it writes in one order, before the memberships.

## Alternatives considered

- **Show the address, or part of it.** Rejected, for the reason above. Part of an address is often enough to know the rest.
- **Delete every open invite when someone is removed.** Rejected. Most of them are for other people.
- **Leave a member's address out of the list and the limit.** Rejected. Then the answers would differ by address.
