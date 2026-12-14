# Android and control centre API contract

All paths except health and root start `/api/v1`. JSON timestamps are Unix seconds UTC. Installation bearer tokens must be saved using Android Keystore-backed encrypted storage. No backend dependency in ExoPlayer audio loading. Use an isolated Kotlin coroutine HTTP layer, WorkManager for queued batches and a bounded local queue; do not run telemetry on playback/UI threads. Do not log tokens or payloads. Check privacy controls before queueing, clear queued private events when consent is withdrawn, and stop heartbeats. Registration is optional for playback; register only when a user enables cloud features after notice. Do not automatically register on every boot. A lost registration response can create an orphan registration; expire it naturally, avoid repeated retry storms.

| Method | Path | Credential | Purpose |
|---|---|---|---|
| POST | /installations | public | app_version, explicit consent; returns installation ID and token |
| GET | /me | installation | profile and consent |
| PUT | /me/consent | installation | analytics and separate live_listening booleans |
| GET | /me/history | installation | own recent accepted events |
| DELETE | /me | installation | delete cloud installation and associated personal state |
| POST | /telemetry/events | installation | up to 50 events, stable UUID per event |
| POST | /telemetry/heartbeat | installation | presence and optional sharing |
| GET | /bootstrap?app_version=1.21.0 | public | current announcements, feature flags, version policy |
| GET | /admin/overview | read | aggregate installation and UTC counts |
| GET | /admin/live | live | opted-in current listening only |
| GET | /admin/trending | read | tracks/artists by day/week/month |
| GET | /admin/timeseries | read | up to 31 UTC days |
| GET | /admin/announcements | read | campaign catalog |
| PUT/DELETE | /admin/announcements/{uuid} | write | upsert/remove campaign |
| GET/PUT | /admin/config | read/write | read or update config |
| GET | /admin/audit | read | recent configuration mutations |

Registration body: `{"app_version":"1.21.0","consent":{"analytics":true,"live_listening":false}}` (only after real user choice). Both consent flags default false.

Event body example (replace timestamp with current Unix time):
```json
{"events":[{"event_id":"f5bf4781-cc1f-4e51-b315-8db354bce9ee","occurred_at":1797200000,"kind":"playback_started","track":{"track_id":"spotify:example","title":"Example","artist_id":"spotify:artist-example","artist":"Example Artist"},"engine":"yt-dlp"}]}
```
Event types are enumerated in OpenAPI. Never send provider access tokens, signed audio URLs, raw exceptions, search text, file paths or location. Track metadata must be public catalog metadata. `playback_progress` uses incremental **actual listened seconds** (1–60), not playback position. Generate one event ID per semantic event, reuse for retries. Send batches every 30–60 seconds (or WorkManager connectivity recovery); accept only timestamped events up to seven days old. Retry 429/503/timeouts with jittered exponential backoff and the same UUIDs. Discard invalid 422 events, stop on 403 until user opts in, and handle 401 without automatically re-enrolling after deletion. Registration response 201; delete response 204.

Heartbeat body: `{"app_version":"1.21.0","sequence":42,"state":"playing","track":{"track_id":"spotify:example","title":"Example","artist_id":"spotify:artist-example","artist":"Example Artist"}}`. Persist sequence per installation; send every 45 seconds while active/playing, send paused/idle/offline when appropriate; do not use heartbeats for long offline periods. Track present only for playing. Stale sequences are ignored; live state expires after 120 seconds. The server discards individual track state unless live sharing is separately enabled.

Bootstrap: call on start and periodically with throttling; use last known safe config if offline. Show scheduled announcements by priority; treat body as plain text, never executable HTML. Verify update links with an allowlisted trusted HTTPS release host and verify APK signature. Do not silently install updates or disable local playback. Control panel backend must own service keys and proxy requests from authenticated admins. Do not put keys in browser JS or local storage. Add individual admin identity/audit before giving access to multiple operators.

## Public Ferrous Trending (1.24.0)
GET /api/v1/trending?window=day|week|month returns up to ten tracks and ten artists ordered by playback starts, over today or the last 7/30 UTC calendar days including today. No credential is needed to read charts. Contributions remain subject to existing analytics consent and private-session rules; no installation identifiers, personal histories or live listening records are returned. Empty arrays mean there is insufficient recorded activity. Results are not external provider charts.

Public artist charts derive individual comma-separated credited names from catalog track metadata, merging case-insensitively where supported. A collaborative play counts once for each distinct credited artist; the aggregate is not a unique-listener metric. Names are a best-effort identity when canonical artist IDs are missing.
