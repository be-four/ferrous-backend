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
