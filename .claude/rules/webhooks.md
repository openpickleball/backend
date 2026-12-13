---
paths:
  - "apps/webhooks/**"
  - "docs/partners/webhooks.md"
---

## Webhook endpoints

- `apps/webhooks` (#84, ADR 0134) holds registration only: a `WebhookEndpoint` is one https URL of one Partner Application, its events (`WebhookEvent`), and its signing secret. OPEN sends nothing yet: events are #85's, signing and delivery #86's, automatic disabling, email, and the admin #87's, and test events #88's. The partner docs must keep saying so until #86 lands. Security-sensitive (hard rule 8).
- Write endpoints only through `apps.webhooks.services`, with the calling `PartnerApplication`. Each change locks the application `FOR NO KEY UPDATE` and then the endpoint `FOR UPDATE`, and under the lock reads `is_approved` and the `webhooks:manage` scope again: `ApplicationNotApproved` becomes `PartnerAuth`'s 401 and `ScopeLost` its 403. Keep that order and both checks in a new write.
- The URL check is `_public_destination` (`validate_destination`, ADR 0065), run at create and only when an update changes the URL. It resolves a name, so never call it inside a transaction or while a lock is held, and never before the endpoint was found: `update_endpoint` finds the endpoint, releases the locks, checks, and locks again. Every refusal is one `InvalidURL` with one code (`webhook_url`) and one text, never the reason, host, or address. Never trust the check later: a delivery goes through `apps.outbound_http.client.request`.
- `url`, `secret`, and `previous_secret` are encrypted. Only the create's and the rotation's answers hold a secret (`WebhookEndpointSecretOut`). Never put a secret or the URL in a log line, an Audit Event, an error, a `repr`, or an admin page: `IssuedSecret` and the schemas use `repr=False`, and `__str__` is the OPEN Code. `apps/webhooks/tests/test_api.py` searches every answer, log record, and Audit Event for markers; extend it with a new operation.
- Sign with `signing_secrets(endpoint)`, newest first: one secret, or two until `previous_secret_expires_at`. Never read `previous_secret` directly. A rotation keeps only the secret it replaced, for `WEBHOOK_SECRET_OVERLAP_HOURS` (0 keeps none).
- `disabled_at is None` is the active flag (`is_active`): no second column. #85 sends only to an active endpoint of an application whose `is_approved` is true; a suspended or revoked application keeps its rows.
- The operations are on `apps.webhooks.api.partner_router` (`/api/v1/partner/webhooks`), each with `PartnerAuth(scopes=[webhooks:manage])` and `partner_throttle`. Another application's, an unknown, and a malformed code get one 404. Past `WEBHOOK_ENDPOINTS_PER_APPLICATION` (an endpoint that is off counts) a create is 409 `webhook_endpoint_limit`. Answers that hold an endpoint are `no-store`, since its URL may hold a secret.
- Each change records one Audit Event with the application as actor (`webhook.create`, `.update`, `.delete`, `.secret_rotate`): `events`, `active`, `url_changed`, and `overlap_ends_at` only. An update that changes nothing records none.
- Tests never resolve a name: the root `conftest.py`'s `webhook_resolver` replaces the seam for every test. The race tests (`test_races.py`) use real transactions and turn `record_event` off, since the audit table refuses a flush.
