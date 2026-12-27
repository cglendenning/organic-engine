# Organic Engine — App ↔ Engine Contract (v3, Centralized Hub)

This document defines the exact interface ("contract") between **`organic-engine`** and any app registered with it.

In the **centralized hub architecture**, app repositories need **zero knowledge of `organic-engine`**: no marketing workflows, no YouTube publishing scripts, no marketing state files, and no YouTube OAuth secrets inside app repos. All configuration lives in a single registry file ([`apps.json`](apps.json)) inside `organic-engine`.

---

## 1. Ownership Boundary

| Owner | Files / Artifacts | Responsibility |
| --- | --- | --- |
| **`organic-engine`** | `apps.json` | Single declarative registry containing configuration for every registered app (identity, YouTube settings, media source pointers, cadence/adaptive pacing, slots, and fleet policy). |
| **`organic-engine`** | `queues/<slug>.json` | Hook recipe queues for rendered apps (or local fallback copy for release-manifest apps). |
| **`organic-engine`** | `state/<slug>/{history,metrics,pace,observations,learning,decisions}.json` | Auto-committed publish log, official YouTube stats, safety/pace state, idempotent 48h/7d observation ledger, Thompson Sampling posteriors, and append-only decision log. |
| **`organic-engine`** | `state/fleet-status.json` | Native cross-channel health and emergency pause state shared across every registered app. |
| **`organic-engine`** | `.github/workflows/hub-publish.yml`, `hub-sync-metrics.yml` | Central scheduled & manual workflows running each app in its own isolated **GitHub Environment** (`tread-shred`, `neon-connect`, etc.). |
| **App Repository** | App code + media outputs only | Either raw source media (trailer/font/music in the repo, fetched via sparse checkout) OR a GitHub Release of pre-rendered `.mp4` clips + `queue.json` manifest (e.g., `shorts-library`). Zero publishing code or engine config. |

> **Contract Rule:** App repos NEVER import or call `organic-engine`. `python3 -m engine.onboard --checkout <game folder>` registers a new app: it adds the `apps.json` entry switched off, creates the GitHub Environment and stores its secrets, with zero workflow edits. The channel's owner only creates the YouTube channel and allows posting to it. `--enable` switches the app on, and only works once the channel, permission and clips are all in place.

---

## 2. Central Registry Schema (`apps.json`)

```json
{
  "schema_version": 1,
  "fleet": {
    "enabled": true,
    "local_path": "state/fleet-status.json",
    "on_peer_incident": "pause"
  },
  "apps": {
    "<slug>": {
      "slug": "<slug>",
      "name": "Human App Name",
      "enabled": true,
      "environment": "<github-environment-name>",
      "queue": "queues/<slug>.json  OR  { github_repo, github_release, asset, fallback_path }",
      "state_dir": "state/<slug>",
      "source_repo": { "repo": "owner/repo", "ref": "main", "local_path": "../games/<dir>", "sparse_paths": ["..."] },
      "youtube": { "channel_id": "UC...", "category_id": "20", "made_for_kids": false, "default_language": "en", "id_tag_prefix": "organic-id:" },
      "media": { "github_repo": "owner/repo", "github_release": "shorts-library", "asset_pattern": "{id}.mp4" },
      "brand": { ... },
      "sources": { "default": "..." },
      "cadence": { ... }
    }
  }
}
```

### Queue Source Modes (`apps.<slug>.queue`)
1. **Engine-owned recipe queue (string path):** e.g. `"queues/tread-shred.json"`. Best for apps whose Shorts are rendered from a trailer/source footage. The app repo holds zero marketing JSON files.
2. **Release-attached manifest (object):** `{ "github_repo": "owner/repo", "github_release": "shorts-library", "asset": "queue.json", "fallback_path": "queues/<slug>.json" }`. Best for apps whose game engine (e.g., Unity) generates pre-rendered clips and clip metadata together. Whenever a new batch is uploaded to the GitHub Release alongside `queue.json`, `organic-engine` picks it up automatically.

### Post Media Modes (inside `queue.json["posts"]`)
Every post MUST provide one of:
1. **`segments`** (on-the-fly rendered 1080×1920 vertical video using `sources` + `brand`; `caption`, `top`, `bottom`, and `badge` are all rendered onto the overlay).
2. **`video`** (local `.mp4` path relative to media root).
3. **GitHub Release clip** (`release_asset` or implicit via `media.github_release` + `media.asset_pattern`, default `"{id}.mp4"`).

### Per-App Sections
- **`youtube`**:
  - `channel_id` (string, optional if supplied via `YOUTUBE_CHANNEL_ID` environment secret; if both are set they must match).
  - `require_channel_id` (bool, default `true`): fail-closed channel guard.
  - `category_id` (string, default `"20"`).
  - `made_for_kids` (bool, default `false`, overridable per post via `post.made_for_kids`).
  - `default_language` (string, optional): sets YouTube `defaultLanguage` & `defaultAudioLanguage` when a post omits `language`.
  - `id_tag_prefix` (string, default `"organic-id:"`): appended as `<prefix><post_id>` tag on every upload so YouTube itself prevents duplicates.
- **`cadence`**:
  - `max_daily_youtube` (int, default `3`).
  - `repeat_policy` (`"never"` | `"recycle"`, default `"never"`): never reposts clips once published unless explicitly opted in.
  - `max_cycles` (int | `null`): optional cap when `repeat_policy == "recycle"`.
  - `settling_days` (int, default `4`): excludes videos younger than `settling_days` from performance scoring and reach-drop comparisons.
  - `confirm_seconds` (int, default `60`): re-check delay before acting on a detected violation.
  - `low_stock_warning` (int, default `6`): emits a `::warning::` when remaining unposted stock drops to or below this count.
  - `slots`: list of `{ "cron": "...", "order": 1, "language": "en" }`. Used by `hub-publish.yml` to map schedule crons to apps, pace tiers, and languages.
  - `adaptive`: `{ "enabled": true, "rates": [2,3,4,5,6], "clean_days": 14, "clean_share": 0.8, "stock_days": 14, "reach_sample": 10, "reach_floor": 50, "reach_drop_ratio": 0.4, "slots": [...] }`.

- **`learning`** *(optional — self-learning multi-armed bandit behind a feature flag)*:
  - `policy` (`"legacy"` | `"thompson"` | `"random"`, default `"legacy"`): enables Thompson Sampling or rollback without losing history.
  - `objective` (string, default `"downloads"`): configured primary business objective.
  - `proxy_objective` (string, default `"retention_weighted_views"`): explicitly labeled temporary proxy used until `min_objective_observations` mature publication-level objective outcomes are observed (`unknown` / `null` is strictly kept separate from observed `0`).
  - `arm_granularity` (`"auto"` | `"archetype"` | `"asset"`, default `"auto"`): uses **archetype-level arms** (`language:persona`) under `repeat_policy: "never"` so Thompson Sampling selects fresh unposted clips from winning archetypes, and **asset-level arms** (with `reuse_cooldown_hours`) only when `repeat_policy: "recycle"` is enabled.
  - `checkpoints_hours` (int[], default `[48, 168]`): observation checkpoints (`48h` early diagnostic + `7d` mature model update). Missing/pending observations never alter posteriors.
  - `discount` (float in `(0, 1]`, default `0.95`): exponential forgetting factor applied chronologically to adapt to fatigue.
  - `exploration_floor` (float in `[0, 1]`, default `0.10`) & `cold_start_min_per_arm` (int, default `1`).
  - **Calibrated models**: automatically uses **log-scaled Normal-Inverse-Gamma (`log_nig`)** for heavily overdispersed YouTube reach/retention proxies, and **Gamma-Poisson (`gamma_poisson`)** when publication-level download counts are active.

---

## 3. Secrets & GitHub Environments Contract

Each app registered in `apps.json` maps to a **GitHub Environment** inside `cglendenning/organic-engine` (`apps.<slug>.environment`):

| Scope | Secret | Purpose |
| --- | --- | --- |
| **Repo-level** (`organic-engine`) | `ORGANIC_APPS_TOKEN` | Read-only GitHub PAT for downloading releases/media from **private** app repos (e.g. `cglendenning/neonconnect`). Not needed for public repos. |
| **Per-App Environment** (`tread-shred`, `neon-connect`, ...) | `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`, `YOUTUBE_CHANNEL_ID` | YouTube Data API v3 credentials (`youtube.upload` + `youtube.readonly`) and fail-closed channel ID for that app. The refresh token only reaches that app's channel. New apps share the engine's one OAuth client, because Google allows one project per tool; the four oldest apps keep their own. |
| **Per-App Environment** *(optional)* | `BSKY_HANDLE`, `BSKY_APP_PASSWORD`, `TIKTOK_ACCESS_TOKEN`, `IG_USER_ID`, `IG_ACCESS_TOKEN`, `ORGANIC_WEBHOOK_URL` | Optional secondary publishing platforms for that app. |

---

## 4. Safety & Durability Guarantees

1. **Fail-Closed Channel Verification:** Calls `channels.list(mine=true)` and aborts before uploading if `YOUTUBE_CHANNEL_ID` is missing or mismatched.
2. **Official YouTube Data API v3 Only:** Zero HTML scraping. API failures exit non-zero and preserve existing `metrics.json` intact.
3. **Violation & Reach-Drop Protection:** Detects removed, rejected, or hidden videos, strike-induced `longUploadsStatus` loss, `uploadLimitExceeded`, channel suspension, and sharp settled reach drops; automatically steps back pace or pauses and records incidents in `state/<slug>/pace.json`.
4. **3-Layer Duplicate Prevention:** Workflow `concurrency` lock (`max-parallel: 1`), YouTube ID-tag upload reconciliation, immediate per-channel state writes, and `if: always()` state commits.
5. **No Unintended Reposts:** `repeat_policy` defaults to `"never"`.
6. **Fair Settling Window:** Videos younger than `settling_days` (default `4` days) are excluded from winner scoring and reach-drop checks.
7. **Native Cross-Channel Fleet Brake:** All apps read and write `state/fleet-status.json` directly inside `organic-engine`. A suspension or strike on one channel pauses or warns peer apps automatically.

- **Retention & Install Conversion Telemetry**:
  - When the app's OAuth token includes `yt-analytics.readonly` (requested automatically by `--auth-youtube`) and YouTube Analytics API is enabled on its Google Cloud Project, `organic-engine` pulls official `averageViewDuration`, `averageViewPercentage`, and `subscribersGained` per Short and weights settled winner scores by retention (`avg_view_pct / 70.0`, clamped to `[0.4, 2.0]`). If the scope/API isn't enabled yet, it falls back cleanly to Data API v3 stats with a warning.
  - Optional `state/<slug>/installs.json` (`{"utm_campaigns": {"<post_id>": N}, "daily": {"YYYY-MM-DD": {"ios": N, "android": N}}}`) correlates real store installs directly into scoring and the monitoring dashboard.
  - `brand.search_cta` renders a high-contrast search pill (e.g. `SEARCH "TREAD SHRED" ON APP STORE & PLAY`) on generated end-cards so mobile Shorts viewers have a clear install path even though Shorts descriptions aren't clickable.

---

## 5. CLI & Monitoring App Contract

```bash
# Lint every app in apps.json
python3 -m engine.publish --registry apps.json --lint --offline

# Inspect status for a registered app
python3 -m engine.publish --registry apps.json --app tread-shred --status
python3 -m engine.publish --registry apps.json --app neon-connect --status

# Live channel health, violation check, and audience report (no upload)
python3 -m engine.publish --registry apps.json --app tread-shred --check

# Dry run a specific language or slot
python3 -m engine.publish --registry apps.json --app neon-connect --language en --dry-run

# Inspect or clear cross-channel fleet status
python3 -m engine.publish --registry apps.json --fleet-status
python3 -m engine.publish --registry apps.json --fleet-clear-all

# Launch the live monitoring web app (reads apps.json + state/ automatically!)
python3 -m engine.dashboard --port 8787 --open
```

*(Legacy standalone `--app-root` mode remains supported for ad-hoc local testing.)*
