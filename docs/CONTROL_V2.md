# Ferrous Control Studio 2 — addendum

Cloud 2 keeps /api/v1 compatible. Deployment does **not** change the saved config,
campaigns, or existing public update URL. New features are opt-in/off by default as
appropriate. Do not test shutdown, credential rotation or new campaigns against
production. Use an isolated preview namespace and Redis database.

## Maintenance and feature controls

Use GET /api/v1/admin/config with the READ token and PUT the same endpoint with
the WRITE token. Omitted fields are preserved; feature maps are merged. Concurrent
config mutation detected between read and atomic write returns 409; reload and retry.
Old controller fields remain valid. Feature aliases for downloads, lyrics and
announcements are normalized both ways. Canonical keys win if both are provided.
Boolean false disables that feature; absent means enabled for a capable client.
Canonical feature keys: assistant, discovery, search, streaming, downloads, lyrics,
wrapped, trending, announcements. Unknown flags are stored for forward compatibility.
Only compatible Android clients can enforce the local UI/engine flags. The Cloud
server directly gates public trends, managed AI, and announcement output. Older APKs
retain advisory maintenance message behavior; they cannot be retroactively shut down.

Maintenance fields:
- maintenance_enabled (boolean, default false)
- maintenance_title (string, 1–100 characters, default Ferrous is under maintenance)
- maintenance_message (string up to 500 characters)
- maintenance_url (optional public HTTPS link)

When maintenance is explicitly enabled, /bootstrap, health, privacy deletion and
administrator routes stay accessible so users see the reason and operators can restore
service. Playback is independent of this backend; maintenance requires compatible app
code to block its own playback and UI. Never wipe client data or prevent consent withdrawal.

## Campaign art, layout, actions

Announcement PUT accepts layout=hero/banner/compact (default hero), artwork_fit=cover/
contain (default cover). image_url and action_url accept public HTTPS hosts, not only
Vercel Blob; private/loopback literals, single-label or local domains, credentials and
non-443 ports are rejected. URLs are stored as metadata, **never fetched by Cloud**.
Because arbitrary DNS names can resolve to private addresses, compatible clients must
validate resolved addresses and redirect destinations, cap content size/time, and send
no credentials/referrer on image requests. Web preview remains limited to its previously
approved CDN origins; the dashboard accepts any valid public HTTPS image for publishing.
Use authorized/licensed artwork. Clients present the action_label and explicitly open
the action_url on user tap only.

## Managed Ferrous Assistant

This is separate from the local user's BYOK profile. Turning it on requires setting
FERROUS_ASSISTANT_MASTER_KEY to a new independent secret Fernet key (32 random bytes
encoded as URL-safe base64, including padding). Generate privately with:
`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
Store it in deployment environment settings only; never embed it in an APK, dashboard,
repository or chat. Preview and production use independent keys and stores. Keep the
master key stable while rotating provider credentials; a lost/replaced master key means
the provider credentials must be re-entered. Do not send prompts or secrets into logs.

- GET /api/v1/admin/assistant/status (READ) returns boolean provider status and
  encryption_ready only.
- PUT /api/v1/admin/assistant/credential (WRITE), JSON {provider,api_key}, stores
  an authenticated encrypted token in Redis. Keys are never returned. Each rotation
  is audited by provider name only.
- DELETE /api/v1/admin/assistant/credential?provider=gemini (WRITE) removes the key
  and prevents future managed use of that provider. Does not revoke upstream keys;
  use the provider console for upstream revocation.
- PUT /api/v1/admin/config with assistant_managed=true, assistant_provider, and
  assistant_model enables the managed route only after that provider has a saved key.
  assistant_provider supports openai/groq/gemini/openrouter. Gemini expects a bare
  model name, others a valid provider model identifier.
- POST /api/v1/assistant/chat with installation bearer token, JSON
  {messages:[{role:"user",content:"..."}],max_tokens:384}; response {text,provider,model}.
  Inputs max 16 messages, 4,000 chars each, 12,000 chars total; max_tokens <=768.
  Only fixed HTTPS provider hosts; no redirects, tool or arbitrary URL execution.
  Rate limits: 5/min and 30/day/install, 10/min/IP, global fixed UTC daily ceiling
  FERROUS_ASSISTANT_MAX_DAILY_CALLS (default 300, permitted 1–3,000). Set provider-side
  spend cap too. A budgeted request may still fail; limits count attempts, not successes.
  Provider responses are size-limited and provider error bodies are not returned.

Clients register via POST /installations after explicit managed-chat consent if there
is no token, with analytics=false/live_listening=false. Registration is pseudonymous.
Message transmission to the selected third-party provider is disclosed separately;
no private listening history/autonomous actions are included by default. Installation
auth is independent from analytics consent. Disable managed or assistant flag to stop
new managed calls; in-flight upstream calls may finish. Per-provider service usage,
actual model availability and cost need a staging test with an authorized key.

## Rollout verification

1. Run tests against a disposable Redis; verify config CAS, legacy aliases, key
   encryption/redaction, rate/deletion scopes, disabled and maintenance gates.
2. Provision a separate preview Redis namespace/database and encryption key; deploy a
   preview before production. Never share the actual master/provider key in output.
3. Verify /health/live, /health/ready, /bootstrap have correct config and no secrets.
   Verify protected routes reject unauthenticated requests.
4. Test compatible Control APK and Android app against the preview, verify create/edit
   artwork and CTA, turn maintenance on/off then feature switches, confirm local playback
   and managed-chat behavior. Use a real key only in authorized staging, not synthetic tests.
5. Production rollout preserves current active config. Never turn maintenance on as
   part of deployment; operator must deliberately do that in Control Studio.

## Control Studio 2.1 — artwork transforms and voluntary live display name

Announcement JSON now also includes `artwork_scale` (finite number 1.0–3.0, default 1),
`artwork_offset_x` and `artwork_offset_y` (finite normalized numbers -1 to +1, default
0), and `palette` (auto/lavender/copper/glacier/emerald/rose/gold/obsidian, default
auto). Existing records read with defaults without a data migration. Older controllers
omitting these fields during an edit retain the existing values atomically. To reset,
write the defaults explicitly. This is presentation metadata; the server does not
fetch or process artwork.

Live names are separate from the existing opt-in live-listening feature. A compatible
client shows a separate explanation and asks the listener to type or explicitly confirm
a display name before sending it. A display name is self-chosen, **not verified identity**;
do not automatically use profile names, onboarding data, contact details, or device
identity. Registration, playback and analytics remain anonymous by default.

Authenticated installation-only endpoints:
- GET /api/v1/me/live-name returns {enabled:false} or
  {enabled:true,display_name:"...",expires_at:unix_seconds}.
- PUT /api/v1/me/live-name body {enabled:true,display_name:"..."} explicitly enables
  a 15-minute lease. A max 40-character printable display name and existing analytics
  **and** live-listening consent are required. The endpoint never enables those consents.
- PUT with {enabled:false} or DELETE /api/v1/me/live-name revokes immediately. Revocation
  is accepted even if those parent consents are off. Revoking live-listening/analytics
  consent or deleting the installation removes the separate lease atomically.
- Heartbeats never send or renew display names. Lease expiry removes the name even if
  listening remains live. Clients may offer a new explicit share action; never refresh
  automatically. Cloud tracks still have their existing 120-second active-live lease.
- GET /api/v1/admin/live (existing LIVE scope only) has the existing list shape; each
  item may contain optional display_name if the listener has a currently valid explicit
  name lease. No extra history is exposed. Read scope, public endpoints or other
  installation tokens cannot read somebody else's name. Use text-only escaping/rendering.

Display names exist only in expiring separate Redis keys; they are not added to
installation profiles, heartbeat payloads, listening history, counters, audit or
operational logs. Do not archive/export names from the dashboard. Ensure managed Redis
snapshot retention is consistent with this short-lived data policy; physical backups,
if enabled, are subject to administrator retention and deletion controls. Revocation
cannot retract a name previously seen by an authorized live operator. Explain this
before consent and display anonymous data where the lease is absent/expired.

## Cloud 2.2: voluntary referral contributions

- Installation bearer `GET /api/v1/me/referral` returns stable 16-character random base32 `code`, integer `contributions`, server registration `member_since` (Unix seconds), and `invite_url`. Works with analytics off. Explicit referral activity renews the existing 90-day inactivity lease.
- Installation bearer `POST /api/v1/me/referral/claim` with `{"code":"..." }` returns the same member fields, plus `status`: `accepted`, `already_claimed`, `invalid_code`, `self_invite`, or `expired`. One successful claim per installation, in less than seven days from server registration, not one's own invite. Case-insensitive code, whitespace trimmed. Bounded per-installation and global limits return HTTP 429.
- Public `GET /invite/{code}` offers a copyable code, validated `ferrous://invite/{code}` app link and official Ferrous website. Opening the app prefills the code only; redemption requires explicit user action. No code lookup, application click tracking, cookies, pixel, or user/name query. The page's existence does not prove validity. Copy code into Profile after fresh registration.
- No download verification, user attestation, or reinstall/re-registration fraud guarantees; contributions are voluntary, successfully redeemed anonymous installation registrations, not unique people or website downloads. Do not grant monetary rewards based on them.
- Store only random code, aggregate count, and one-time claim boolean in the installation record, with a code-to-installation lookup inside Redis to validate claims. No inviter link in claimant record, invitee list, history, names, raw IDs in responses, or new device fingerprints. The lookup shares the 90-day inactivity lifetime and is removed on account deletion; existing aggregate totals of other accounts remain anonymous. Existing hosting access-log retention is outside application control.

## Cloud 2.3: optional AI profile avatar

- `POST /api/v1/avatar/generate` accepts JSON `{"prompt":"..."}` (1–240 printable characters after trim), no installation bearer required. Returns a JPEG, PNG or WebP binary response up to 2,500,000 bytes, with no-store caching.
- Configure a sensitive production-only `POLLINATIONS_API_KEY` environment secret. The server sends the caller's text, prefixed with "Square profile avatar", to the fixed official Pollinations HTTPS endpoint using a Bearer header. The provider may process and retain the prompt under its terms; users should be told to avoid private information. Ferrous does not store the prompt or image in Redis and does not log the upstream URL. Never embed the key in client software.
- Fixed 512×512 requested size, official `black-forest-labs/flux.1-schnell` model, no redirects, 35-second total timeout, hard response limit and content-type/magic validation; sanitized errors only. Provider content rejection returns 400; quota/unavailable or no key returns 503; unsupported or invalid provider response returns 502.
- 2 attempts per minute and 10 per UTC day per IP hash via existing privacy-preserving rate limiter; 100 attempts globally per UTC day. Fail closed if Redis unavailable. The `avatar:false` feature flag and full-app maintenance disable paid image requests. Provider budgets and policy controls remain recommended since IP limits do not guarantee abuse prevention.
- Official documentation: https://github.com/pollinations/pollinations/blob/main/gen.pollinations.ai/src/docs/image-generation.md

## Cloud 2.4: member tiers and private collaboration rooms

- GET `/api/v1/me/membership` with installation bearer returns `code, earned_tier, granted_tier, tier, contributions, member_since`. All tiers are integers 0–5. Earned tier is the larger of server-tenure thresholds (0,1,2,3,5,7 fixed 365-day years) and successfully redeemed installation invite thresholds (0,1,5,10,25,50). Effective tier is max(earned, granted).
- Admin READ `GET /api/v1/admin/membership/{code}` and WRITE `PUT /api/v1/admin/membership/{code}` with `{"tier":4}` use exact 16-character identity code (case-insensitive), return the same membership fields and no identity/name/credential. Grant 0 clears the override, cannot lower earned tier. Grant and audit are one atomic operation; audit records the tier, not the member code. No listing/search of members. Registration age is server age, not local device age; anonymous account expiry or deletion loses account-specific state.
- POST `/api/v1/rooms` with bearer and `{"title":"Listening room"}` creates a fixed two-hour room (tier 4 or 5 required). Room code is random 12 uppercase base32 characters. Guests join voluntarily with POST `/api/v1/rooms/{code}/join` (any tier); joined members can GET `/api/v1/rooms/{code}`, only host can PUT `/api/v1/rooms/{code}/queue` with `{"queue":[{"track_id":"spotify:track","title":"Song","artist":"Artist"}]}`. DELETE `/api/v1/rooms/{code}/membership` leaves, or closes an entire room for host. Returns `code,title,host,queue,expires_at,member_count`; no user IDs, names, media URLs, chat or forced playback. Queue maximum 30, membership maximum 20, one room per installation. All state changes atomic, and account deletion removes room membership/host room. A host whose effective tier drops below 4 loses access; can still close the room. `rooms:false` or maintenance disables room creation/join/read/edit, never voluntary leave/delete.
- Room queue contains public catalog metadata only; playback is independently initiated by users through their own authorized sources. Room codes are private and shareable; no discovery directory or name roster. No playback synchronization.
- Avatar availability recovery: fixed official Pollinations free Classic endpoint (no credential forwarded) attempted at most once after a transient upstream quota/server/transport failure, not policy/authorization rejection or invalid image. Global fallback limited to one attempted request per minute, honoring the provider's documented shared free limit; no expanded paid quota or tier-based budget. Primary 25s and fallback 15s total ceilings, same image validations. Responses identify `X-Ferrous-Avatar-Provider: managed|classic`; Classic may include provider watermark. If both fail, sanitized 503 `X-Ferrous-Error: avatar_temporarily_unavailable`, retry after 60s. Existing no-key/config/rate/maintenance gates unchanged. Official docs: https://github.com/pollinations/pollinations/blob/main/gen.pollinations.ai/src/docs/quick-start.md

## Cloud 2.5: explicit room cues and member perks

- PUT `/api/v1/rooms/{code}/sync` installation bearer, host only, body `{"track_id":"spotify:track","position_ms":12345,"playing":true}`. Track must be in the current authorized metadata queue; strict integer position 0–86,400,000, strict boolean. GET room returns optional `sync:{track_id,position_ms,playing,updated_at}` where updated_at is server Unix milliseconds; null if unset. Queue removal of cue track atomically clears it. DELETE same sync path clears host cue. Both require valid host, current tier >=4, unexpired room and enabled rooms flag; host can still leave/close if disabled. Host cue limits 12/min, reads 20/min. Guests independently choose whether to follow; clients should ignore stale cues over 30 seconds and match public catalog ID. No audio streams are transferred.
- Avatar request accepts optional installation Bearer. Gold and above (tier >=3) raises the same per-IP UTC daily bucket from 10 to 15. Unauthenticated and lower tiers retain 10; invalid supplied credentials reject. Global budget remains 100 total attempts/day and 2/min/IP; no extra budget pool or model change. READ admin GET `/api/v1/admin/avatar/status`: `configured,enabled,maintenance,global_daily_limit,normal_daily_limit,gold_daily_limit,classic_fallback`. No secret details or provider request.
- Diamond (tier 5) GET/PUT `/api/v1/me/member-votes`: response `{"choice":null,"options":[{"id":"playback","label":"Playback quality & reliability","votes":0},...]}`; PUT body `{"choice":"playback"}` or null to clear. Fixed choices playback, discovery, offline, interface, assistant. One voluntary changeable vote per anonymous installation, tally expires after 90 days; deletion or grant loss below Diamond removes tally atomically. No names or individual choices in admin responses. READ admin GET `/api/v1/admin/member-votes` returns aggregate `options` only. `member_votes:false` or maintenance stops user read and new vote changes, but explicit vote clearing and admin aggregate remain available.
