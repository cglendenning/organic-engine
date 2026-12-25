# Organic Engine

Reusable multi-app organic vertical video (YouTube Shorts, Bluesky, TikTok, Instagram Reels, Webhook) rendering, publishing, safety/pacing automation, closed-loop analytics, and fleet monitoring engine.

> **App ↔ Engine Contract:** See [`CONTRACT.md`](CONTRACT.md) for the complete, authoritative specification of the interface between `organic-engine` and apps that use it.

## Architecture Overview

`organic-engine` has zero coupling to any single app or game. Every app repository holds only its own declarative `marketing/` data pack and a thin GitHub Actions caller workflow. All rendering, pre-rendered release fetching, linting, adaptive pacing, violation detection, channel-ID verification, anti-duplicate reconciliation, multi-platform uploaders, analytics feedback, and fleet monitoring live in this repository.

```text
cglendenning/organic-engine/
├── CONTRACT.md          # Authoritative App <-> Engine interface specification
├── engine/
│   ├── config.py        # Loads and lints per-app marketing packs (rendered & pre-rendered)
│   ├── youtube.py       # Official YouTube Data API v3 client (channel verify, upload, stats; zero scraping)
│   ├── pace.py          # Adaptive daily pacing, slot gating, violation & reach-drop detection
│   ├── fleet.py         # Cross-channel health tracking & emergency pause coordination
│   ├── render.py        # Pillow RGBA overlays + ffmpeg 1080x1920 vertical renderer
│   ├── analytics.py     # Settled YouTube scoring, history reconciliation, language-aware selection
│   ├── publish.py       # CLI entrypoint, OAuth helper, resilient multi-platform publisher
│   └── dashboard.py     # Local monitoring web app for status, pace, fleet health & hook performance
├── .github/workflows/
│   ├── publish.yml      # Reusable workflow_call: concurrency lock -> lint -> pre-flight -> publish -> commit state
│   ├── sync-metrics.yml # Reusable workflow_call: official API metrics sync -> commit metrics
│   └── ci.yml           # Self-contained unit, safety, pacing, dashboard & render tests
└── templates/
    └── app-caller.yml   # Copy-paste caller workflow for any app repo or monorepo

<your-app-repo>/
├── marketing/           # Or any custom path via app_root / marketing_dir
│   ├── config.json      # App identity, YouTube settings, media/brand, cadence/pacing, fleet
│   ├── queue.json       # Posts: render segments, local video paths, or GitHub Release clips
│   ├── history.json     # Auto-committed publish log
│   ├── metrics.json     # Auto-committed official YouTube API stats & settled scores
│   └── pace.json        # Auto-committed pacing, ceiling, pause & violation tracking state
└── .github/workflows/
    └── organic-shorts.yml
```

## Supported Content Modes

1. **On-the-fly rendered recipes (`segments`)**: Composes 1080×1920 vertical video from source footage with Pillow overlays (`top`, `caption`, `bottom`, `badge`) and branded end-cards.
2. **Local pre-rendered clips (`video`)**: Uploads ready-made `.mp4` files from the app repository without requiring `segments` or `config.sources`.
3. **GitHub Release pre-rendered clips (`release_asset` / `config.media.github_release`)**: Fetches pre-rendered `.mp4` clips on demand from a GitHub Release (e.g. `shorts-library`) via `gh release download`.

## Built-In Safety Protections

- **Strict Channel-ID Guard**: Verifies `channels.list(mine=true)` matches `YOUTUBE_CHANNEL_ID` / `config.youtube.channel_id` before any upload or check (fail-closed).
- **Zero HTML Scraping**: Uses official YouTube Data API v3 only. Fails loudly on API errors and never overwrites `metrics.json` with zeros.
- **Violation & Reach-Drop Detection**: Checks tracked videos for removal, rejection, or hidden privacy, monitors `longUploadsStatus` for strike-induced loss, and monitors settled reach drops — automatically stepping back pace or pausing and alerting on failure.
- **Duplicate Prevention**: Combines GitHub Actions `concurrency` locking, YouTube upload ID-tag reconciliation (`<id_tag_prefix><post_id>`), immediate per-channel state writes, and `if: always()` state commits.
- **No Unintended Reposts**: Defaults to `cadence.repeat_policy: "never"` so clips are never endlessly recycled unless explicitly opted into `"recycle"`.
- **Language-Controlled Scheduling**: Slot-to-language mapping guarantees exact multi-language cadences (e.g. 1 EN + 1 JA/day) and sets YouTube `defaultLanguage` and `defaultAudioLanguage`.
- **Fair Settling Window**: Excludes videos younger than `settling_days` (default `4` days) from performance scoring and reach-drop comparisons.
- **Cross-Channel Fleet Coordination**: Tracks all apps in `fleet-status.json` so a suspension, strike, or pause on one channel can automatically warn or pause peer channels.

## Monitoring Web App

Launch the built-in monitoring app to inspect all your apps (health, pace, pause/violation events, stock levels, fleet status, and winning/losing hooks) in a live browser UI:

```bash
python3 -m engine.dashboard --apps ~/games/tread-shred ~/games/neon-connect --port 8787
```

Or export a self-contained static HTML dashboard snapshot:

```bash
python3 -m engine.dashboard --apps ~/games/tread-shred ~/games/neon-connect --export dashboard-snapshot.html
```

## 5-Minute Setup for Any App

1. **Create `marketing/config.json`** and **`marketing/queue.json`** following [`CONTRACT.md`](CONTRACT.md).
2. **Copy [`templates/app-caller.yml`](templates/app-caller.yml)** into `<your-app-repo>/.github/workflows/organic-shorts.yml`.
3. **Configure Repository Secrets** in `<your-app-repo> -> Settings -> Secrets and variables -> Actions`:

| Secret | Required For |
| --- | --- |
| `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`, `YOUTUBE_CHANNEL_ID` | YouTube Shorts upload, channel verification, violation checks, and metrics sync |
| `YOUTUBE_API_KEY` | Optional read-only YouTube Data API key for metrics sync when OAuth secrets aren't passed |
| `ORGANIC_FLEET_TOKEN` | Optional GitHub token with release write access to `config.fleet.repo` for cross-channel fleet coordination |
| `BSKY_HANDLE`, `BSKY_APP_PASSWORD` | Bluesky video post (optional) |
| `TIKTOK_ACCESS_TOKEN` | TikTok upload (optional) |
| `IG_USER_ID`, `IG_ACCESS_TOKEN` | Instagram Reels upload (optional; uses `public_video_url`) |
| `ORGANIC_WEBHOOK_URL` | Custom webhook dispatch (optional) |

4. **Lint, Check, and Dry Run**:

```bash
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --lint
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --status
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --dry-run
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --check
```

## YouTube Quota & Rate-Limit Rules

YouTube Data API v3 grants a default quota of **10,000 units/day per Google Cloud Project**:

- **Video upload (`videos.insert`)**: **100 units** per upload ([YouTube Quota Calculator](https://developers.google.com/youtube/v3/determine_quota_cost)) — up to 100 API uploads/day on default quota.
- **Metrics & status checks (`videos.list`, `channels.list`, `playlistItems.list`)**: **1 unit** per call.

Even though API quota allows up to 100 uploads/day, YouTube enforces **separate per-channel daily upload limits (`uploadLimitExceeded`)** and automated spam/repetitive-content reviews. Always:
1. Use **one dedicated Google Cloud Project per app** so credentials, auditing, and quotas stay isolated.
2. Enable **adaptive pacing (`cadence.adaptive.enabled: true`)** or keep a conservative `max_daily_youtube` cap.
3. Keep `cadence.repeat_policy: "never"` unless you explicitly want variation recycling.

## Local CLI Reference

```bash
# Validate config, queue, and local media paths
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --lint

# Inspect pace, stock, caps, and next scheduled post
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --status

# Verify channel ID, inspect for violations, and print audience performance without posting
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --check

# Resume after fixing a paused channel (restarts at lowest pace)
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --resume --check

# Dry-run a specific language or schedule slot
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --language en --dry-run

# Sync official YouTube Data API v3 metrics
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --sync-metrics

# Inspect or clear cross-channel fleet status
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --fleet-status
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --fleet-clear

# Run interactive YouTube OAuth setup and verify channel ID
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --auth-youtube \
  --client-id "$YOUTUBE_CLIENT_ID" \
  --client-secret "$YOUTUBE_CLIENT_SECRET"
```
