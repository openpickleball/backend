# 0071. Player profile pictures

- Status: Proposed
- Date: 2026-11-29
- Amended by: [ADR 0107](0107-profile-pictures-behind-a-setting.md) (#169: the owner took these recommendations. ADR 0107 records the design as built, behind `PROFILE_PICTURES_ENABLED`, which is off, with the limits and report reasons it sets. This record stays Proposed as the options paper.)
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: players aged 13 to 17 are no longer left out of partner sharing; their privacy defaults and the picture upload refusal before 18 do not change)

This record is a draft for the project owner. It lays out the options and recommends one for each decision. Nothing here is decided until the owner settles the open questions at the end and the record is accepted. When it is accepted, it amends ADR 0009.

## Context

Issue #169 asks to let a player upload a profile picture when they create or edit their profile (#124). The upload and crop screens belong to the PWA (openpickleball/frontend#273). Nothing stores a picture today.

A photo of a face is identifying personal data. ADR 0009 does not list it. ADR 0009 requires every personal data field to be in the inventory with its purpose, and #169 asks for this privacy decision before any code. The picture is also a new kind of data for OPEN: a file, not a column value. That raises questions the existing fields never did:

- **Where the bytes live.** `STORAGES["default"]` is `FileSystemStorage`. On App Platform each component's disk is wiped on every deploy and is not shared between web and worker (#61). A picture needs object storage (a DigitalOcean Space) or the database.
- **Who sees it.** Profile details follow `PlayerPrivacy` settings, each `signed_in` or `private` (#19). There is no anonymous public profile: every profile operation needs a signed-in Account. The display name and current Ratings have no opt-out (ADR 0002, ADR 0031).
- **Players aged 13 to 17.** They start with every privacy setting `private` and a "First L." display name (ADR 0062), and are left out of all partner sharing until 18 (ADR 0009).
- **Content.** A picture can be abusive, sexual, someone else's face, or illegal. Players aged 13 to 17 are signed-in Accounts and would see other players' pictures. Moderators today verify Organizers and handle Organizer Reports (ADR 0029, ADR 0037) and the under-13 removal (ADR 0059). They review no player content.
- **Hidden data in the file.** A phone photo carries EXIF metadata, often with GPS coordinates of where it was taken, which may be the player's home. ADR 0009 says OPEN never stores an exact location. Image files are also a classic attack surface: decompression bombs, malformed files, and files that are two formats at once.
- **Deletion and export.** Account deletion removes all personal data at once (ADR 0048), and the export includes every inventory field that belongs to the player (ADR 0051). A file in object storage is outside the database transaction both rely on.
- **Cost and capacity.** OPEN is run by volunteers on a small App Platform app. Every new service, credential, and review queue is ongoing work.

## Decisions to make

Each decision lists the options, then the recommendation. The recommendations fit together as one design, summarized under "Recommended design".

### 1. Whether profile pictures ship in v0.1

- **Keep in v0.1.** The PWA's profile screens (#273) can show a picture at launch.
- **Move to v0.2 or later.** v0.1 publishes no OPEN rating (ADR 0031) and its goal is league results and ratings. A picture adds a new storage service, a moderation duty, and a safety question for players aged 13 to 17, none of which v0.1 needs. The PWA shows an initials avatar meanwhile.

Recommendation: move the build to v0.2, and accept this record now so the PWA can plan for it. The rest of this record applies either way. If the owner keeps it in v0.1, the build can shrink further: Postgres storage (option E) instead of a Space, one output size, and no report flow beyond a moderator's removal from the admin.

### 2. Who sees a picture

- **Every signed-in Account, always.** Like the display name. Simple, but a face is more sensitive than a name, and it would add a second detail with no opt-out.
- **A new privacy setting, `picture_visibility`, `signed_in` or `private`.** Like city and region (#19). The player can hide it at any time without deleting it.
- **The player only.** Little point in uploading.
- **Anonymous visitors.** There is no anonymous profile today. Rejected.

Where it appears, once visible:

- **The player's profile (`get_player`) and their own `/me/player`.** Needed.
- **Player search results and match views.** Helpful for telling players apart, but search returned only the OPEN Code and display name by design (ADR 0018) to limit scraping (since #383 it also carries the city and region and singles and doubles ratings, each behind its own setting), and a match view names up to four players at once.

Recommendation: a new `picture_visibility` privacy setting, audited like the others. `create_player()` sets it `signed_in` for an adult (they choose whether to upload) and `private` for a player aged 13 to 17, as it does every setting in `PlayerPrivacy.SETTINGS` today. Its model default is `private`, like `rating_visibility`, so a row made outside `create_player()` fails closed. A migration sets it for existing Players by the same rule. The picture appears on the profile and `/me/player` only. Search and match views stay as they are, and a later ADR can widen them. A hidden picture and no picture look the same to the viewer (null, and a 404 from the picture route), as city and region and home club do today.

### 3. Players aged 13 to 17

- **No upload until 18.** The upload refuses a player aged 13 to 17 on the age limit date (`apps/players/age.py`). Nobody sees a minor's face. At 18 the upload opens, and `picture_visibility` stays `private` as set at create (nothing changes privacy at 18, ADR 0031), so the player widens it when they upload. The PWA should offer that at upload.
- **Upload allowed, shown only to the player.** `picture_visibility` starts `private` and the player cannot widen it before 18, like `rating_visibility` (ADR 0031). This stores a minor's face for little benefit, and raises the question of what happens at 18.
- **Upload allowed, shown like an adult's.** Puts minors' faces in front of every signed-in Account. Rejected.

Recommendation: no upload until 18. A Player with no birth year and month (removed) cannot upload either. The PWA shows the initials avatar.

### 4. Partners

- **Never in this record.** No partner API response, batch lookup, webhook, or Log in with OPEN claim carries a picture or its URL (#32, #75, #83, #85).
- **Behind a scope and the player's consent.** For example a `profile:picture` scope on Log in with OPEN (#75). This needs a consent screen, a way to revoke, and the age and visibility rules above.

Recommendation: never, until a later ADR adds a scope with consent. The picture is never in a partner operation's schema, so the OpenAPI document shows no picture field for partners.

### 5. Storage and serving

- **A. Public-read objects in a Space, behind its CDN.** Cheapest and fastest. But anyone with the URL sees the picture, and a CDN copy outlives a removal or a privacy change. Issue #169 rules this out.
- **B. A private Space, with short-lived signed URLs in the profile response.** Spaces serves the bytes, so the app pays no egress. But a signed URL works for anyone who has it until it expires, so a removal or a privacy change takes effect only at expiry. A new URL each time defeats browser caching unless signing uses fixed time windows. The PWA's own Content Security Policy must allow the Spaces host in `img-src`, and so must the admin's (`img-src` is `'self'` and `data:` today, ADR 0040).
- **C. A private Space, served by an app route.** `GET /api/v1/players/{code}/picture/{size}` checks the viewer and `picture_visibility` on every request, reads the object, and returns the bytes. A removal or a privacy change takes effect at the next request. The route is same-origin for the PWA (ADR 0061), so the browser client's session cookie works in an `<img>` tag and no CSP change is needed. The cost is egress through App Platform and a gunicorn thread held for the Spaces round trip. A version token in the URL and an ETag let the browser revalidate with a 304 that never reads the Space.
- **D. An app route that redirects to a signed URL a few seconds long.** Revocation is almost immediate and Spaces serves the bytes, but the CSP still needs the Spaces host, and the 302 leaks a working URL for its short life.
- **E. Postgres (`bytea`), served by an app route.** No Space, no new credential, and no new dependency for storage. Replace, removal, and Account deletion are in the same transaction as the profile change, so there are no orphan files and no retry task. Backups already age deleted data out within 30 days (#67). The cost is database size (managed Postgres storage costs more per GiB than a Space) and larger backups. #71 already keeps CSV results files in Postgres for similar reasons.

Recommendation: C, a private Space served by an app route, as #169 proposes, with `django-storages` and its S3 backend. E is a strong choice for v0.1 volume and should be weighed (open question). With C:

- The bucket is private, holds only pictures, and has versioning off, so a delete is a delete. It is not the bucket #67 uses for off-platform backups.
- The object key is random (for example `pictures/<random 32 hex>/<size>.webp`) and holds no row id, OPEN Code, or name. The key is stored on the Player and never returned, logged, or put in an Audit Event or a task argument.
- The picture URL in a response is the app route with the OPEN Code, the size, and a random version token that changes on every upload. It never contains the key.
- Responses use `Cache-Control: private, no-cache` and an ETag from the version token, so the browser keeps a copy but asks again on each view, and a 304 needs one database read.
- A later native app (`app` client, `X-Session-Token`) cannot put its header on an `<img>` tag. It fetches the bytes itself. This does not change the route.
- Local development and tests use local and in-memory storage, with no Space or credential (#169's task list).

### 6. Upload processing

Where it runs:

- **On the web component, during the request.** The player gets the result at once (422 or the new picture). The raw upload is never stored. It costs CPU and memory on web: decoding a 25-megapixel image takes about 100 MB of memory as RGBA and up to about a second of CPU.
- **On a worker.** Web stores the raw upload, a task processes it, and the picture shows when done. Keeps web light, but the raw file, with its EXIF and GPS data, sits in storage until the task runs, and the PWA needs a pending state and a way to learn the outcome.

What it does:

- Accept JPEG, PNG, and WebP only, judged by decoding (Pillow's `Image.open` with `formats` limited to the three), never by file name or content type. Refuse a multi-frame image (animated WebP or PNG).
- Cap the request body (for example 5 MB, refused before the body is read, as `ResultsFileBodyLimitMiddleware` does for results files) and the pixel count (for example 25 megapixels, checked from the header before the pixels load, with Pillow's `MAX_IMAGE_PIXELS` set to the same limit so a decompression bomb raises instead of loading).
- Apply the EXIF orientation, convert to sRGB, then build new images from the pixels only. Nothing from the original file's metadata (EXIF, XMP, ICC profile, comments, appended data) is copied.
- Resize to a fixed set of square sizes (for example 128 and 512 pixels; the PWA crops to a square first, #273) and encode each as WebP. Keep no original.
- Every refusal is a 422 with fixed text, never echoing the file name or contents (ADR 0005). Sentry already never sends request bodies (`max_request_body_size="never"` in `config/sentry.py`).
- A per-Account day limit on uploads (a new setting, like `API_DATA_EXPORT_THROTTLE_PER_DAY`), which bounds both abuse and processing cost.
- Pillow becomes a dependency. Its security fixes reach OPEN through the weekly audit (`scripts/audit_dependencies.py`).

Recommendation: process on web, during the request, with the limits above, so the raw upload with its GPS data is never stored. Move processing to a worker only if web memory becomes a problem; the client-side crop keeps most uploads small.

### 7. Moderation

- **Review before showing.** A moderator approves each picture first. Safest, but every upload waits on volunteers, and the queue never ends.
- **Show at once, with reporting and removal.** Any signed-in Account can report a picture from the profile. Reports reach moderators in the admin, like Organizer Reports (ADR 0037), with a per-Account day limit. A moderator removes the picture with an Audit Event, and the player gets an email saying it was removed. A moderator can also stop an Account from uploading again.
- **Automated scanning.** A third-party image service checks each upload for sexual or violent content, or known abuse imagery. It sends every face to an outside processor, which the inventory and privacy policy must list, and it costs money or needs an agreement with the provider.

Recommendation: show at once, with reporting and removal, and a new permission (for example `players.remove_picture`) held by the Moderator group. Only the player sets their own picture (#157's rule). Staff and moderators may only remove it. A moderator sees a reported picture only through its report, and the report never stores the picture itself. Automated scanning and the legal duties around abuse imagery are open questions for counsel.

### 8. Retention, deletion, and export

- Replacing a picture deletes every size of the old one. Removing it (by the player, a moderator, Account deletion, or the under-13 removal, ADR 0059) deletes every size.
- With storage option C, the database change commits first, and a task on the `default` queue deletes the objects after commit (`delay_on_commit`), with retries. The route stops serving at once because the Player no longer names the key. A daily sweep deletes any object no Player names, so a failed delete cannot leave a picture behind for long. With option E, all of this is one transaction.
- No CDN and no bucket versioning, so no other copy exists. Pictures are not backed up: a lost picture is uploaded again. Database backups hold only the key and version token, which age out within 30 days (#67).
- Account deletion (#116, ADR 0048) deletes the picture with the rest. The kept Player holds no key.
- The data export (#39, ADR 0051) includes the largest stored size, base64 encoded, with its content type. It is small (tens of KB) and the export is already encrypted in the database.

Recommendation: as above.

### 9. Audit and the personal data rules

- The picture joins ADR 0009's identifying personal data fields. A Player's picture fields (the key and the version token) go in the inventory, as encrypted or not, when they land.
- An Audit Event for an upload, replace, or removal records the field name (`picture`) and who acted, never the key, the version token, or the URL. A moderator removal names the report.
- `picture_visibility` is a privacy setting, so its change records the old and new level, like the others.
- The key and token never appear in logs, error reports, traces, task arguments, or error messages (ADR 0009).

## Recommended design

Taken together, the recommendations are:

1. Accept this record now and build it in v0.2.
2. A `picture_visibility` setting (`signed_in` at create for an adult, `private` for a player aged 13 to 17 and as the model default); the picture shows on the profile and `/me/player` only.
3. No upload for players aged 13 to 17, or for a Player with no birth year and month.
4. Never to Partners.
5. A private Space, not versioned, served by an app route with a version token and ETag; random keys.
6. Processing on web during the request; JPEG, PNG, WebP by decoding; size and pixel caps; re-encode to WebP at fixed sizes with no metadata; no original kept.
7. Show at once; reports to moderators; moderators only remove.
8. Delete every size on replace and removal, after commit, with a sweep; included in the export; deleted at Account deletion.
9. An identifying field: audited by name only.

## Cost

- **Spaces.** At the time of writing, a Spaces subscription is $5 a month with 250 GiB of storage and 1 TiB of outbound transfer included, and a small per-GiB charge beyond. Check DigitalOcean's current pricing before deciding. With two WebP sizes of about 10 KB and 60 KB, 10,000 players with a picture store under 1 GiB. Storage is not the cost driver; the flat monthly fee is.
- **Egress.** With option C, each view moves the bytes from the Space to the app, and from the app to the viewer, against App Platform's outbound transfer allowance. A 304 moves almost nothing. At 10,000 profile views a day of the small size, that is a few GiB a month, well within both allowances. Option B avoids the app hop; option E avoids the Space hop.
- **Processing.** On web, each upload costs up to about a second of CPU and about 100 MB of memory at the pixel cap. With a per-Account day limit and the client-side crop, this fits the current web size. A worker would move the cost, not remove it.
- **Postgres (option E).** Managed Postgres storage costs more per GiB than a Space, and backups grow with it. Under 1 GiB at 10,000 players is small either way.
- **People.** Moderation is the largest ongoing cost: volunteer time spent on reports. Review before showing would multiply it.

## Consequences

- ADR 0009 gains a new identifying field, and the inventory gains the Player's picture fields when they land.
- The backend gains Pillow and (with option C) `django-storages` and a Space credential, set only on web and worker, never on beat or the backup export job.
- Players aged 13 to 17 cannot show a picture. The PWA must explain why the upload is not offered.
- Moderators gain a new kind of report to handle.
- The Account deletion and under-13 removal steps gain a picture removal, and their tests must prove the objects are gone.
- A removal or a privacy change takes effect at the next view, except for a copy a viewer's browser already shows on screen.

## Alternatives considered

The options under each decision above, and:

- **Linking an image from another site** (a URL the player pastes). OPEN would make outbound requests for every view, or show third-party images that track viewers. Rejected.
- **Generated avatars from the backend.** The PWA can draw initials itself. Nothing to store.
- **Keeping the original upload** for later re-processing. It holds the metadata this record removes. Rejected.

## Open questions for the project owner

1. **v0.1.** Do profile pictures stay in v0.1, or move to v0.2 (recommended)?
2. **Storage.** A private Space served by an app route (recommended), signed URLs from Spaces, or Postgres for v0.1 with a Space later?
3. **Visibility.** A `picture_visibility` setting with `signed_in` as the adult default? Profile only, or also search and match views?
4. **Players aged 13 to 17.** No upload until 18 (recommended), or upload shown to the player only?
5. **Partners.** Confirm that no partner path carries a picture until a later ADR adds a consented scope.
6. **Moderation.** Show at once with reports (recommended), or review before showing? Who reviews: the Moderator group, or a new group? Does a removal email the player, and can a moderator block further uploads?
7. **Automated scanning and legal duties.** Should uploads be scanned by an outside service for sexual content or known abuse imagery? What must OPEN do on finding illegal imagery (for example, reporting duties in the US)? Both need legal counsel before launch.
8. **Metadata and file safety.** Confirm: decode to accept, refuse animation, re-encode to WebP from pixels only, strip EXIF (GPS included), XMP, and ICC, keep no original, and refuse decompression bombs by a pixel cap checked before the pixels load. What limits: body size, pixel count, output sizes?
9. **Processing.** On web during the request (recommended), or on a worker?
10. **Retention.** Delete after commit with retries and a daily sweep, no versioning, no picture backups. Include the picture in the data export as base64?
11. **Upload limit.** How many uploads per Account per day?
