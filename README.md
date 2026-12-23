# Ferrous Cloud 1.0.0

Serverless FastAPI backend targeting Ferrous Android 1.21.0, with integrated Upstash Redis through Vercel Marketplace. This is a production-oriented release candidate, not a certified or deployed service. No music is proxied or resolved by this backend; the Android playback path remains independent.

## Deploy to Vercel

1. Put the **contents** of this directory in a new private GitHub repository, e.g. `ferrous-cloud`. Do not replace the Android repository. Import that repository in Vercel. Framework preset: FastAPI; root directory: repository root. `app.py` exports the ASGI app. No persistent Python process or Docker required.
2. In Vercel Marketplace, install **Upstash Redis** and connect a database to the project. Use a region near the function. Use separate production and preview databases. The integration injects `UPSTASH_REDIS_REST_URL` and `UPSTASH_REDIS_REST_TOKEN` (legacy `KV_REST_API_URL`/`KV_REST_API_TOKEN` also accepted). Do not use a read-only token. No embedded Redis daemon is required.
3. Add the following environment variables in Vercel for each environment. Generate four separate random secrets locally, e.g. run `python -c "import secrets; print(secrets.token_urlsafe(48))"` four times. Never commit them, paste them into chat, or embed them in APK or frontend JavaScript.

| Variable | Value |
|---|---|
| FERROUS_NAMESPACE | `ferrous:prod:v1` for production; unique non-production namespace otherwise |
| FERROUS_ADMIN_READ_KEY | random secret for aggregate dashboards |
| FERROUS_ADMIN_LIVE_KEY | random secret for opted-in live listening |
| FERROUS_ADMIN_WRITE_KEY | random secret for campaigns and config |
| FERROUS_RATE_SECRET | separate random secret for rate-limit pseudonyms |
| FERROUS_DOCS | `false` for production; `true` for protected development |
| FERROUS_CORS_ORIGINS | optional comma-separated exact HTTPS origins; preferably blank (server-side dashboard proxy) |

4. Deploy preview. Confirm `/health/live` and `/health/ready` return 200. Run the CI integration suite and test against the actual preview Upstash database. Verify user consent, retries, deletion, version gates and campaign scheduling. Confirm API is accessible to the intended APK (Vercel deployment protection settings can block it). Configure Vercel WAF/rate limits, backups, monitoring and alerting; review usage limits and costs. Only then deploy production. Redis must have eviction disabled for durable data. Run recovery drills.
5. Use the deployment HTTPS URL as Android's API base. Never expose Redis tokens or admin secrets to clients. Control centre requires its own server-side login, MFA, user roles and proxy to this backend; shared service credentials are NOT a human login system.

Official references: https://vercel.com/docs/frameworks/backend/fastapi ; https://vercel.com/docs/redis ; https://upstash.com/docs/redis/features/restapi ; https://upstash.com/docs/redis/features/key-locking .

## Local development

Python 3.12 target. Copy `.env.example` to `.env`, populate with an isolated development Upstash DB and secrets. `python -m pip install -r requirements-dev.txt`; `uvicorn app:app --reload`. Swagger: `/docs` when `FERROUS_DOCS=true`. `python -m pytest -q` runs HTTP contract tests; set `FERROUS_TEST_REDIS_URL=redis://127.0.0.1:6379/0` for the optional real Redis integration tests (disposable DB only). CI config provides a Redis 7 service. The transport uses asynchronous HTTP, bounded timeouts, reusable connection pools, and fails closed if storage or configuration is unavailable. Do not blindly auto-retry mutations with new event IDs.

## Design and scope

* 18 paths, versioned API, independent admin scopes; exact OpenAPI snapshot in `docs/openapi.json`.
* Random pseudonymous installation credentials, stored as SHA-256 digests. No real-name identity, fingerprinting, location, passwords, or streaming credentials. One installation is not one human; reinstall/clear data can create a new installation. Installations expire after 90 days without accepted telemetry; total registrations is cumulative, not unique people.
* Separate opt-in analytics and live listening. Users can withdraw or delete. Only voluntarily shared current tracks are shown to live-scope administrators. No tracking when analytics is declined, beyond installation registration and short-lived abuse prevention. Historical aggregate counts are not individualized. Do not use live listening to monitor people without notice.
* Batch event ingestion, replay deduplication (8-day receipt window), server-side validation, UTC daily/weekly/monthly aggregates, sorted-set trends, client-supplied IDs and metadata, normalized engine counters, 120-second presence leases and monotonic heartbeat sequence. Listening counts are client-reported starts; they are not verified streams, royalty accounting or unique listeners.
* Campaign scheduling, priority and HTTPS links, remote flags, minimum/latest app versions. Actual rendering and update behavior must be implemented in Android Phase 2. Campaign catalog capped at 200; audit log at 1,000 records. Dashboard poll intervals: 10–30 seconds, not WebSocket sessions.
* API contract and retention details: `docs/ANDROID.md`, `docs/OPERATIONS.md`.

## Verification status

The connected Android repo `be-four/Ferrous--test` main branch reports `versionName = "1.0.0"` in `app/build.gradle.kts` and does not expose a release in the release-list response. Exact APK/source 1.21.0 was not available for a complete audit. This backend is intentionally version-tolerant; Android integration needs the exact source snapshot and signing/build procedure. No remote repository or Vercel project was modified or created. No managed database was provisioned. Local contract tests and Lua syntax checks were run; real Redis and hosted Upstash verification are explicit release gates, not claimed as completed. No measured capacity, uptime, privacy-law compliance, or Spotify-scale performance claim is made.

## Ferrous Control Studio 2

See [Control v2 rollout and API contract](docs/CONTROL_V2.md): authenticated feature
and maintenance switches, public HTTPS campaign artwork and layouts, encrypted
server-managed Assistant credentials and a bounded authenticated chat route. Existing
Cloud/Android integrations keep API v1 compatibility. Maintenance is strictly
opt-in; this release does not change active production settings.
