# Organic Engine — App ↔ Engine Contract (v2)

This document defines the exact interface ("contract") between **`organic-engine`** and any app repository that uses it. Any app conforming to this contract can use `organic-engine` with zero engine code duplicated inside the app repo.

---

## 1. Ownership Boundary

| Owner | Files / Artifacts | Responsibility |
| --- | --- | --- |
| **App Repository** | `marketing/config.json` | Declarative app identity, YouTube settings, brand, media sources, cadence/pacing, and optional fleet config. |
| **App Repository** | `marketing/queue.json` | Declarative catalog of posts (either render recipes with `segments`, local `video` paths, or GitHub Release `release_asset` clips). |
| **App Repository** | Media assets / GitHub Release | Raw source clips, fonts, music, or pre-rendered `.mp4` clips stored in the repo or in a GitHub Release (e.g., `shorts-library`). |
| **App Repository** | `.github/workflows/*.yml` | Thin caller workflow invoking `cglendenning/organic-engine/.github/workflows/publish.yml@main` and `sync-metrics.yml@main`. |
| **App Repository** | Actions Secrets | Per-app OAuth credentials, `YOUTUBE_CHANNEL_ID`, optional secondary-platform secrets, optional `ORGANIC_FLEET_TOKEN`. |
| **Organic Engine** | `marketing/history.json` | Auto-committed log of published posts across all channels. |
| **Organic Engine** | `marketing/metrics.json` | Auto-committed official YouTube Data API v3 stats and settled performance scores. |
| **Organic Engine** | `marketing/pace.json` | Auto-committed safety state: current daily pace, ceiling, pause reason, `longUploadsStatus`, tracked YouTube video IDs, handled IDs, and incident log. |
| **Organic Engine** | `fleet-status.json` *(optional)* | Cross-channel health/incident status shared across all apps in the studio fleet. |

> **Contract Rule:** Apps NEVER fork or copy `engine/*.py`. The engine NEVER hardcodes app names, languages, channel IDs, store links, or game-specific logic.

---

## 2. `marketing/config.json` Schema

### Required Top-Level Keys
- `slug` *(string, required)*: Unique app identifier (e.g. `"tread-shred"`, `"neon-connect"`). Used for local credential storage (`~/.config/<slug>/youtube-oauth.json`) and fleet reporting.
- `cadence` *(object, required)*: Daily cap, repeat policy, optional adaptive pacing, and optional schedule slots.

### Optional Top-Level Sections

#### `youtube` *(object, optional)*
| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `channel_id` | string | `null` | Expected YouTube Channel ID (`UC...`). May instead be passed via `YOUTUBE_CHANNEL_ID` secret. If both are provided, they MUST match. |
| `require_channel_id` | boolean | `true` | Fail-closed guard: refuses YouTube API write/check operations unless an expected channel ID is configured and matches the OAuth login. |
| `category_id` | string | `"20"` | YouTube category ID (`"20"` Gaming, `"28"` Science & Tech, `"27"` Education, etc.). |
| `made_for_kids` | boolean | `false` | Passed to YouTube `status.selfDeclaredMadeForKids`. Overridable per post via `post.made_for_kids`. |
| `default_language` | string | `null` | Default BCP-47 language code (e.g. `"en"`, `"ja"`) applied to YouTube `defaultLanguage` and `defaultAudioLanguage` when a post omits `language`. |
| `id_tag_prefix` | string | `"organic-id:"` | Tag prefix appended to every YouTube upload (`<prefix><post_id>`) so the channel itself acts as a durable duplicate guard. Set to `"clip-"` to match existing tagged channels like Neon Connect. |

#### `media` *(object, optional — for pre-rendered GitHub Release clips)*
| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `github_release` | string | `null` | GitHub Release tag hosting pre-rendered clips (e.g. `"shorts-library"`). |
| `github_repo` | string | current repo | Optional `owner/repo` override if clips live in another repository. |
| `asset_pattern` | string | `"{id}.mp4"` | Filename template formatted with `{id}` when a post omits an explicit `release_asset` filename. |

#### `sources` *(object, required only if any post uses `segments` without explicit file paths)*
Named mapping of source keys (`"default"`, `"trailer"`, etc.) to relative paths under `app_root`. Verified on disk by `--lint`.

#### `brand` *(object, optional — used only when rendering `segments`)*
| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `title`, `cta`, `default_badge` | string | `"APP"`, `"DOWNLOAD NOW"`, `"DOWNLOAD"` | End-card and default overlay text. |
| `bg`, `primary`, `accent`, `text`, `muted` | hex string or RGB list | built-in palette | Overlay & end-card colors. |
| `font`, `music` | relative path | `null` | Optional `.ttf`/`.otf` font and `.mp3`/`.wav` background track under `app_root`. |
| `end_variants` | string[] | `[]` | End-card subtitle variants cycled on repeat renders. |

#### `cadence` *(object, required)*
| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `max_daily_youtube` | int | `3` | Fixed daily UTC safety cap when adaptive pacing is disabled. |
| `max_daily_<channel>` | int | `null` | Optional per-channel daily cap (`bluesky`, `tiktok`, `instagram`, `webhook`). |
| `repeat_policy` | `"never"` \| `"recycle"` | `"never"` | **`"never"` (default):** posts each clip at most once and stops when exhausted, preventing YouTube repetitive-content strikes. **`"recycle"`:** explicitly opts into re-rendering variations of winners. |
| `max_cycles` | int \| `null` | `null` | When `repeat_policy == "recycle"`, optional cap on total cycles per post. |
| `settling_days` | int | `4` | Minimum video age in days before its views/likes are included in winner scoring or reach-drop detection. |
| `confirm_seconds` | int | `60` | Re-check delay when a violation is first detected, filtering out transient YouTube indexing delays. |
| `low_stock_warning` | int | `6` | Emits a GitHub Actions `::warning::` when remaining unposted clips drop to or below this threshold. |
| `slots` | list \| object | `{}` | Maps schedule crons (or slot names) to `{ "cron": "...", "order": 1, "language": "en" }`. |
| `adaptive` | object | `{"enabled": false}` | Gradual pace ramp & protection settings (see below). |

##### `cadence.adaptive` *(object, optional)*
| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `enabled` | boolean | `false` | Enables gradual step-up pacing (`rates[0]` -> `rates[-1]`) and slot order gating. |
| `rates` | int[] | `[2, 3, 4, 5, 6]` | Allowed daily post tiers in ascending order. |
| `clean_days` | int | `14` | Consecutive clean days required before stepping up to the next tier. |
| `clean_share` | float | `0.8` | Minimum fraction of planned posts completed during `clean_days` to qualify for step-up. |
| `stock_days` | int | `14` | Minimum days of remaining unposted clips per language required at the *next* rate before stepping up. |
| `reach_sample` | int | `10` | Minimum settled videos at both current and slower pace before evaluating reach drop. |
| `reach_floor` | int | `50` | Minimum median views at the slower pace before reach-drop protection triggers. |
| `reach_drop_ratio` | float | `0.4` | Triggers step-back if current pace median views fall below `ratio * slower_pace_median`. |
| `slots` | list \| object | inherits `cadence.slots` | Schedule slots with `order` (1..N) and optional `language`. Slot runs only when `order <= pace.rate`. |

#### `fleet` *(object, optional — cross-channel visibility & emergency brake)*
| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `enabled` | boolean | `true` if `repo` or `local_path` set | Enables reading/writing shared `fleet-status.json`. |
| `repo` | string | `null` | GitHub `owner/repo` hosting the shared fleet state release (e.g. `"cglendenning/organic-engine"`). Uses `ORGANIC_FLEET_TOKEN` (falls back to `GH_TOKEN`). |
| `release_tag` | string | `"fleet-state"` | Release tag storing `fleet-status.json`. |
| `asset_name` | string | `"fleet-status.json"` | Asset filename on the fleet release. |
| `local_path` | string | `null` | Local JSON path override (also settable via `--fleet-state` or `ORGANIC_FLEET_STATE_PATH`). |
| `on_peer_incident` | `"pause"` \| `"warn"` \| `"ignore"` | `"pause"` | Action when a peer channel is paused/suspended/struck or `pause_all` is set. |

---

## 3. `marketing/queue.json` Schema

Top-level object: `{ "posts": [ ... ] }`.

### Common Post Fields
| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | string | Yes | Unique stable post identifier. |
| `title` | string | Yes | Video title (1–100 characters; checked against `config.banned_title_terms`). |
| `description` | string | Yes | Video description / store links / UTM parameters. |
| `persona` *(or `angle`)* | string | Recommended | Audience bucket used for alternation and settled performance scoring. |
| `language` | string | Optional | BCP-47 language code (e.g. `"en"`, `"ja"`). Filtered by `--language` / `--slot` and sent to YouTube `defaultLanguage` & `defaultAudioLanguage`. |
| `tags` | string[] | Optional | YouTube/Bluesky tags. Engine automatically appends `<id_tag_prefix><id>` on YouTube upload. |
| `made_for_kids` | boolean | Optional | Per-post override for YouTube `selfDeclaredMadeForKids`. |
| `youtube_category_id` | string | Optional | Per-post YouTube category override. |

### Media Modes (Every Post MUST Use Exactly One)

1. **On-the-fly rendered recipe (`segments`)**:
   - `segments`: non-empty list of `{ "start": float >= 0, "dur": float > 0, "mode": "zoom_center|zoom_left|zoom_right|punch_in|fit_wide|fill_vertical", "source": optional key/path, "top": string, "caption": string, "bottom": string, "badge": string }`.
   - `caption` is rendered on the video (in the top overlay block if `top` is empty, or in the bottom overlay block if `top` is already set).
   - `end_subtitle`: optional end-card subtitle.
2. **Local pre-rendered clip (`video`)**:
   - `video`: path relative to `app_root` pointing to a ready-made `.mp4` file. Verified by `--lint`. No `segments` or `config.sources` required.
3. **GitHub Release pre-rendered clip (`release_asset` / `config.media.github_release`)**:
   - Set `config.media.github_release` (e.g. `"shorts-library"`) and either omit `release_asset` (uses `asset_pattern`, default `"{id}.mp4"`) or set `release_asset: "custom.mp4"` (and optional `release_tag` per post).
   - Downloaded at runtime via `gh release download` into a temporary directory. No `segments` or `config.sources` required.

---

## 4. Safety & Durability Guarantees

1. **Channel Verification (Fail-Closed):** Every YouTube pre-flight, upload, and OAuth metrics sync calls `channels.list(mine=true)` and verifies the authenticated channel matches `YOUTUBE_CHANNEL_ID` / `config.youtube.channel_id`. Mismatched or missing channel IDs abort immediately before uploading.
2. **Official YouTube Data API v3 Only (No Scraping):** The engine NEVER fetches YouTube HTML pages. If an API call fails, it exits non-zero and preserves the existing `metrics.json` without writing zeros.
3. **Violation & Reach-Drop Detection:** Before every publish (and via `--check`), the engine inspects tracked YouTube uploads and channel `longUploadsStatus`. Removed, rejected, or hidden videos, lost `longUploadsStatus`, `uploadLimitExceeded`, or a sharp settled reach drop trigger `step_back()` (lowering pace & ceiling, or pausing at the lowest pace). Channel suspension/closure pauses immediately and triggers a fleet-wide alert.
4. **Duplicate Prevention (3 Layers):**
   - GitHub Actions `concurrency` lock (`cancel-in-progress: false`) serializes runs per app.
   - YouTube uploads are tagged with `<id_tag_prefix><post_id>`, and the engine reconciles live channel uploads before selecting the next post.
   - State files (`history.json`, `pace.json`, `metrics.json`) are written immediately after YouTube succeeds and committed with `if: always()` in the reusable workflow even if a secondary channel fails or a violation triggers a pause.
5. **No Unintended Reposts:** `repeat_policy` defaults to `"never"`. Clips are never recycled unless explicitly opted in via `"repeat_policy": "recycle"`.
6. **Fair Settling Window:** Videos younger than `settling_days` (default `4` days) are excluded from winner scoring and reach-drop comparisons so new clips are never penalized before collecting views.
7. **Cross-Channel Fleet Coordination:** Critical incidents (suspension, strike-related `longUploadsStatus` loss, pause at lowest pace) are recorded in `fleet-status.json` and pause or warn peer apps according to `config.fleet.on_peer_incident`.

---

## 5. Workflow & CLI Contract

### Reusable Workflows
- `cglendenning/organic-engine/.github/workflows/publish.yml@main`
  - Inputs: `app_root`, `marketing_dir`, `post_id`, `slot`, `language`, `target`, `privacy`, `jitter_max_seconds`, `check_only`, `resume`, `dry_run`, `engine_ref`, `public_video_url`.
  - Secrets: `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`, `YOUTUBE_CHANNEL_ID`, `BSKY_HANDLE`, `BSKY_APP_PASSWORD`, `TIKTOK_ACCESS_TOKEN`, `IG_USER_ID`, `IG_ACCESS_TOKEN`, `ORGANIC_WEBHOOK_URL`, `ORGANIC_FLEET_TOKEN`.
- `cglendenning/organic-engine/.github/workflows/sync-metrics.yml@main`
  - Inputs: `app_root`, `marketing_dir`, `engine_ref`.
  - Secrets: `YOUTUBE_API_KEY`, `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`, `YOUTUBE_CHANNEL_ID`, `ORGANIC_FLEET_TOKEN`.

### CLI Interface (`python3 -m engine.publish`)
| Flag | Behavior |
| --- | --- |
| `--lint` | Validates `config.json`, `queue.json`, and local media paths. Exits `0` on valid, `1` on errors. |
| `--status` | Prints JSON summary of pace, remaining stock, caps, channels, and next scheduled post. |
| `--dry-run` | Selects and prepares (renders or downloads) the next video without uploading or mutating state. |
| `--check` | Verifies channel ID, checks violations, reports pace & audience table, updates `metrics.json`/`pace.json`, does not upload. |
| `--resume` | Clears a paused state, resets pace to `rates[0]`, marks current handled video IDs, and allows posting to resume. |
| `--slot "<cron>"` | Resolves slot order and language from `config.cadence.slots`; exits `0` cleanly if slot is inactive at current pace. |
| `--language "<code>"` | Filters eligible posts to the specified language. |
| `--sync-metrics` | Syncs YouTube Data API v3 stats and updates `marketing/metrics.json`. |
| `--fleet-status` / `--fleet-clear` / `--fleet-clear-all` | Inspects or clears cross-channel fleet status. |
| `--auth-youtube` | Runs OAuth flow, verifies channel ID (rejecting mismatch if expected ID is configured), and saves `~/.config/<slug>/youtube-oauth.json`. |

---

## 6. Reference Config: Bilingual Pre-Rendered Release App (e.g., Neon Connect)

```json
{
  "slug": "neon-connect",
  "name": "Neon Connect",
  "youtube": {
    "channel_id": "UCxxxxxxxxxxxxxxxxxxxxxx",
    "category_id": "20",
    "made_for_kids": false,
    "id_tag_prefix": "clip-"
  },
  "media": {
    "github_release": "shorts-library",
    "asset_pattern": "{id}.mp4"
  },
  "cadence": {
    "repeat_policy": "never",
    "settling_days": 4,
    "low_stock_warning": 6,
    "adaptive": {
      "enabled": true,
      "rates": [2, 3, 4, 5, 6],
      "clean_days": 14,
      "clean_share": 0.8,
      "stock_days": 14,
      "reach_sample": 10,
      "reach_floor": 50,
      "reach_drop_ratio": 0.4,
      "slots": [
        { "cron": "17 23 * * *", "order": 1, "language": "en" },
        { "cron": "17 11 * * *", "order": 2, "language": "ja" },
        { "cron": "17 17 * * *", "order": 3, "language": "en" },
        { "cron": "17 22 * * *", "order": 4, "language": "ja" },
        { "cron": "17 2 * * *",  "order": 5, "language": "en" },
        { "cron": "17 3 * * *",  "order": 6, "language": "ja" }
      ]
    }
  },
  "fleet": {
    "enabled": true,
    "repo": "cglendenning/organic-engine",
    "release_tag": "fleet-state",
    "on_peer_incident": "pause"
  }
}
```
