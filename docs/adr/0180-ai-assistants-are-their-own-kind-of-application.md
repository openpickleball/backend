# 0180. AI assistants are their own kind of application

- Status: Accepted
- Date: 2026-12-31
- Amends: [ADR 0067](0067-partner-bearer-authentication.md) (partner operations refuse an assistant's token), [ADR 0115](0115-log-in-with-open.md) (public clients are refused, except an approved assistant), [ADR 0068](0068-client-credentials-scopes-and-token-lifetime.md) (the token endpoint takes an approved assistant with no client secret), and [ADR 0064](0064-organizer-and-application-vetting.md) (an assistant is approved with no Scope Set)
- Updated: 2027-01-01 (#943 built the `resource` and `state` checks, asking every time, and metadata documents, [ADR 0188](0188-sign-in-rules-for-ai-assistants.md). #944 built the email at each connection and what else ends one, [ADR 0191](0191-what-ends-an-ai-assistants-access.md))
- Updated: 2027-01-02 (#946 built the reads for a player's assistant, [ADR 0192](0192-reads-of-an-ai-assistant.md). The assistant's own token still works on no operation)

This answers issue #942. It builds three parts of [ADR 0159](0159-mcp-server-access-home-and-license.md), which the project owner accepted: the kind of application (section 2), its scope (section 3), and signing in with no client secret (section 1, without its other new rules), and records the details that record left open.

## Context

An AI assistant connects to OPEN as an OAuth client with no client secret. OPEN refused every such client, and every application approved for Log in with OPEN could ask for the same scopes. ADR 0159 decided that an assistant is its own kind of application, that it can hold only the new scope `players:read`, and that no other application can ever hold that scope.

## Decision

**One field says which kind it is.** `PartnerApplication.is_assistant` is false for every application until a moderator sets it. It is a yes or no field, not a "platform" value, because "platform" already means an application with no owning Organizer.

**Only the approval service sets it** (`set_assistant`), with a reason and one `oauth_app.assistant` Audit Event, by the same moderator rules as every review: never the owner or a member of its Organizer.

**It is fixed before the first approval.** The service refuses to change it on an application that is approved, revoked, or waiting for its second approval. So no approval, consent, or token ever carries over from one kind to the other. A moderator's page that shows the other kind cannot approve, because the review version covers the field.

**An assistant is always a public client with no Scope Set.** Marking one makes it public and clears the Scope Set it asked for. A database constraint keeps both. An open production access request stays open. Taking the mark off makes it confidential again, and the owner or staff have to name a Scope Set before it can be approved. Its owner registers it like any other application, so it was given a client secret. That secret, or a new one from a rotation, works nowhere while it is an assistant.

**The two approvals stay.** Production first, then Log in with OPEN, with the same rules and the same number of moderators as any other application. The first is approved with no Scope Set, which is refused for anything but an assistant.

**`players:read` belongs to assistants only.** No Scope Set names it, and it is not one of the scopes a platform may ask a player for. `linking_scopes_for` returns `players:read` alone for an approved assistant, and never returns it for anything else. Every step reads that one function: the authorize page, the player's approval, the code exchange, each refresh, and the save of the token.

**Where a client with no secret gets in.** Only an assistant with both approvals, not suspended or revoked, and only:

- at the authorize page;
- at the token endpoint, for the authorization code grant (PKCE, `S256`) and the refresh grant;
- at the revoke endpoint, for its own tokens. It has to send the token, so this gives nobody new power. ADR 0159 names only the first two. Without it, an assistant could not end its own access.

An assistant that sends a client secret is refused, its own included. Client credentials are refused too. The save of a token reads the application again under a lock, as it does for platforms, so a suspension that commits first leaves no token behind.

**A refresh token works only for the application it was issued to.** The library finds a refresh token by its value alone, and ends the whole sign-in when a used one comes back, before it checks who sent it. An assistant's client id is public, so anyone holding another application's used refresh token could have ended that application's sign-in for the player. OPEN now checks the owner first and answers `invalid_grant`, for every application. A used token that its own application sends still ends the sign-in.

**No operation accepts the scope yet.** `PartnerAuth` refuses an assistant's token on every partner operation, and stays that way (ADR 0159, section 3).

## Consequences

- Existing applications and their tokens work as before.
- The review version covers the new field, so it changes once for every application at the deploy. A moderator with an approval page open at that moment has to reload it.
- Suspending, revoking, or withdrawing Log in with OPEN ends an assistant's tokens for every player, through the code that does it for platforms.
- To turn an approved application into an assistant, its owner registers a new one.
- The rest of ADR 0159's sign-in rules are not here: the `resource` and `state` checks, asking the player every time, and metadata documents (#943), and what else ends a connection (#944, ADR 0191). Until #943, a remembered consent ([ADR 0116](0116-remembered-link-consent.md)) can skip the page for an assistant too. No assistant is approved before ADR 0159's list for the first release is done (#950).

## Alternatives considered

- **A Scope Set for assistants.** Scope Sets are for tokens with no player, and an assistant never gets one.
- **Letting an assistant keep a client secret.** That is a second way in to review and test, and the first assistant does not need it. It can be added later.
- **Telling an assistant by its client type.** Staff can create a public client in the admin, and that must grant nothing.
- **Letting moderators change the kind at any time, and ending its tokens.** The two reviews would then rest on something that changed after them.
