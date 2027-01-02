# 0191. What ends an AI assistant's access

- Status: Proposed
- Date: 2027-01-01
- Amends: [ADR 0117](0117-player-removes-a-linked-app.md) (the list and the removal use a simple id and have their own limits, and an assistant's consent alone links nothing), [ADR 0116](0116-remembered-link-consent.md) (each approval of an assistant writes a fresh consent, deleted after 90 days), [ADR 0190](0190-publish-the-oauth-server-metadata-for-ai-assistants.md) (the metadata names the revoke endpoint), and [ADR 0030](0030-api-throttling.md) (two operations leave the Account throttle)

This answers issue #944. It builds the rest of the sign-in rules of [ADR 0159](0159-mcp-server-access-home-and-license.md), sections 1 and 7, which the project owner accepted. It records the details that record left open.

## Context

An AI assistant reads OPEN as the player sees it. Before this, its refresh tokens could be renewed for as long as it used them, and a new password did not end them. Someone who briefly had an Account could connect an assistant of their own and keep reading after the player took the Account back.

A linked app was removed by its client id. An assistant's client id can be a web address, which is awkward in a path. The removal also shared the Account's request limit, so anything that used up that limit could stop a player from removing an app.

## Decision

### A connection lasts 90 days

- A connection is one sign-in of one assistant by one player. It ends 90 days after the player allowed it. A refresh, a second sign-in, or a new consent never moves that end. The 90 days are fixed in the code, not a setting.
- The time starts when the player allows it, not when the assistant exchanges the code.
- An access token never outlives the connection. In the last hour `expires_in` is shorter than usual. With less than a second left, the request is refused with `invalid_grant` and nothing is kept.
- After the end, a refresh gets `invalid_grant`, and the player connects again.
- django-oauth-toolkit keeps one family id on every refresh token of a sign-in. `partners.AssistantConnection` stores that id and the time the player allowed it, and nothing else: no Account and no application. A refresh token whose family has no connection is refused.
- The daily clean-up deletes connections and assistants' consents that are past 90 days.

### A change of password or a first two-factor method ends every assistant

- These end the access of every assistant of that player: a password reset, a password changed or first set, a password that staff set or turn off in the admin, and the first authenticator app or passkey.
- A second two-factor method ends nothing, and neither does removing one.
- It ends what a removal ends: access tokens, refresh tokens, codes not yet exchanged, the consent, and waiting requests. Platforms keep their access.
- It happens in the transaction of the change, through the signal of [ADR 0182](0182-email-players-when-their-sign-in-methods-change.md). When the ending fails, the change fails too.
- It locks the Account `FOR UPDATE`. An exchange, a refresh, or an approval that runs at the same time finishes before it and is ended, or waits for it and is refused. It does so for every Account, also one with nothing from an assistant: the player could allow a first one while the change runs.
- Each assistant that held something gets one Audit Event, `oauth_link.end`, with no actor and the name of the change.
- `manage.py changepassword` ends nothing, because it sends no signal (ADR 0182). Staff use the admin's password page.

### An email for each connection

- Each time an assistant exchanges a code for tokens, OPEN emails the player. A refresh sends nothing, and platforms send nothing.
- The email names the assistant, says when it connected and when its access ends, and links to the connected apps page. It tells a player who did not connect it to remove it and change the password.
- It is the one OPEN email with text that another person wrote: the assistant's name. Moderators reviewed the name, and the player saw it on the consent page. It is never in the subject.
- It holds no client id, return address, IP address, or token. There is no setting that turns it off.

### Connected apps

- Each linked app has an `id` in `GET /api/v1/me/linked-apps`, and `DELETE /api/v1/me/linked-apps/{app}` takes it. It is a keyed hash of the row id, like a passkey's id and a session's id. The client id still works, for app versions from before this.
- The removal looks only among the Account's own linked apps, so everything else is the same 404.
- An assistant's consent approves nothing by itself ([ADR 0188](0188-sign-in-rules-for-ai-assistants.md)), so an assistant is listed only while it has a live token or a code not yet exchanged. Each approval writes a fresh consent, so the date is the last time the player allowed it.
- The list and the removal each have a limit of their own, 30 requests a minute and 500 a day (`API_LINKED_APPS_THROTTLE_PER_MINUTE`, `API_LINKED_APPS_THROTTLE_PER_DAY`), counted by session. Someone signed in to the Account in another session cannot use them up.
- The server metadata names the revoke endpoint, which takes an assistant's own token with no secret.

## Consequences

- A player connects each assistant again at least every 90 days, and after each change of password.
- After a deploy, a refresh token that an assistant got before it has no connection and is refused. No assistant is approved yet.
- A few rare deadlocks are known. In each, two requests wait for each other, and the database ends one of them. That request fails whole and can be sent again, and it never leaves access behind.
  - One request locks a player's account and then needs the tokens of an assistant, such as a removal of it, a change of password, or the deletion of the account. At that moment one of those tokens is revoked, or a used refresh token is sent again. No staff are needed for this one.
  - The same, at the moment a moderator suspends or revokes that assistant, or withdraws its linking. It can be any player of that assistant, and also the moderator, even with no token from it, only a consent, a code, or a waiting request. If the suspension shows an error, send it again.
  - Staff set a moderator's password while that moderator tries to remove those staff's own Player as under 13, which is always refused.
- The id depends on `SECRET_KEY`. After a new key the ids change, and the page loads the new ones with the list.

## Alternatives considered

- **Put the end on each refresh token.** Not chosen: the token is django-oauth-toolkit's model, and each refresh makes a new row.
- **Date a connection by its first refresh token.** Not chosen: used refresh tokens are deleted after about 30 days.
- **Give applications an OPEN Code.** Not chosen: it needs a new column on a security-critical model, filled for rows that the release before makes during a deploy.
- **Count the removals by Account.** Not chosen: someone else signed in to the Account could then stop the player from removing an app.
- **End platforms' access too.** Not chosen: ADR 0159 keeps their rules as they are.
