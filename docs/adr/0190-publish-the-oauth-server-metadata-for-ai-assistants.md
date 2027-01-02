# 0190. Publish the OAuth server metadata for AI assistants

- Status: Proposed
- Date: 2027-01-01
- Updated: 2027-01-02 (the production route is a `prefix` rule, because App Platform refuses an `exact` path)
- Amended by: [ADR 0191](0191-what-ends-an-ai-assistants-access.md) (#944: the document names the revoke endpoint)
- Amends: [ADR 0061](0061-pwa-and-subdomain-layout.md) and [ADR 0063](0063-api-hosts-routes-and-admin.md) (one more path on `app.openpb.org` goes to Django)

This answers issue #947. It builds the metadata document that [ADR 0159](0159-mcp-server-access-home-and-license.md), section 2, asks for. The rules it describes are in [ADR 0180](0180-ai-assistants-are-their-own-kind-of-application.md) and [ADR 0188](0188-sign-in-rules-for-ai-assistants.md).

## Context

An AI assistant learns where to sign a player in from one document, `/.well-known/oauth-authorization-server` (RFC 8414). MCP requires such a document. OPEN had none, and on `app.openpb.org` the path answered with the PWA's page.

The document names an `issuer`. Every sign-in answer carries the same value as `iss`, and a client refuses the sign-in when the two differ. Players sign in on `app.openpb.org` only, so that is always the value in an answer after the consent page.

## Decision

**The document describes AI assistants only.** They are its one audience. It names the scope `players:read`, the code and refresh grants, PKCE with `S256`, and no client secret. A client may pick any value the document lists, and an assistant that uses a platform's secret or client credentials is refused. So platforms' methods are left out. RFC 8414 lets a server leave out scopes. Partners read their rules in the partner docs.

**It names only what OPEN accepts from an assistant.** Tests read its lists and drive the real endpoints with them. It has no registration endpoint and no `offline_access`. It names the revoke endpoint, which takes an assistant's own token with no secret (added in #944, ADR 0191). The lists whose default under RFC 8414 is something OPEN refuses are always written out.

**It is served on the sign-in origin only,** `FRONTEND_URL`. On `api.openpb.org`, or with a port or another spelling of the host, it is a 404. A document there would name an issuer that no answer after the consent page carries. It also means no `Host` header can change what the document says.

**OPEN's own view, not django-oauth-toolkit's.** The toolkit's view would name every scope, client secrets, and client credentials, and say that metadata documents are not supported.

**The route is not one of the toolkit's.** The toolkit takes `iss` from its own route for this document when there is one. Under `/oauth/`, `iss` would become `https://app.openpb.org/oauth`. A test checks that the route does not exist.

**Production routes this path to Django,** with a `prefix` rule before the PWA's catch-all. This record first chose an `exact` rule, but App Platform refused it on 2027-01-02: "App Ingress path routing only supports prefix matching". So the paths below this one reach Django too, and it answers them with a 404. The PWA has no page there. Every other path under `/.well-known/` stays with the PWA.

**No cache keeps it** (`Cache-Control: no-store`), so an old copy never outlives a release. It has no CORS header, like the token endpoint.

## Consequences

- A change to what an assistant may do has to change the document too. The tests fail otherwise.
- A maintainer adds the route to the live app by hand, once the release with the document is live ([Releases and deploys](../deployment.md#releases-and-deploys)). Until then the path answers with the PWA's page.
- The document says that metadata documents are supported, but only addresses a moderator reviewed work. Any other gets the same error page as an unknown client.
- A local server or the sandbox, called directly on its own port, answers 404. `FRONTEND_URL` is the web app's address there, such as `http://localhost:5173`. The document is served through a proxy on that address that passes this path and keeps the `Host` header. The web app's development server does that for `/oauth/`, but does not pass this path yet.

## Alternatives considered

- **The toolkit's view with some values replaced.** Its defaults would come back with an upgrade, and each new field would have to be checked.
- **Listing what platforms may do too.** One document for everyone, but an assistant could then pick a method it is refused for.
- **Serving it on both hosts with one fixed issuer.** RFC 8414 says the issuer must match the address the document was read from, so a client would refuse the copy on `api.openpb.org`.
- **An `exact` rule.** It would leave the paths below this one with the PWA, but App Platform does not support it.
