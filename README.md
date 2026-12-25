# Organic Engine

Reusable multi-app organic vertical video (YouTube Shorts, Bluesky, TikTok, Instagram Reels, Webhook) rendering, publishing, and closed-loop analytics engine.

## Architecture Overview

`organic-engine` has zero coupling to any single app or game. Every app repository (or monorepo subdirectory) holds only its own declarative `marketing/` data pack and a thin GitHub Actions caller workflow. All rendering, linting, scheduling, anti-duplicate variation, channel uploaders, and analytics feedback live in this repository.

```text
cglendenning/organic-engine/
├── engine/
│   ├── config.py        # Loads and lints per-app marketing packs
│   ├── render.py        # Pillow RGBA overlays + ffmpeg 1080x1920 vertical renderer
│   ├── analytics.py     # YouTube stats sync, winner scoring, next-post selection
│   └── publish.py       # CLI entrypoint, OAuth helper, multi-platform publishers
├── .github/workflows/
│   ├── publish.yml      # Reusable workflow_call: lint -> render -> publish -> commit history
│   ├── sync-metrics.yml # Reusable workflow_call: sync YouTube stats -> commit metrics
│   └── ci.yml           # Self-contained unit & synthetic ffmpeg render tests
└── templates/
    └── app-caller.yml   # Copy-paste caller workflow for any app repo or monorepo

<your-app-repo>/
├── marketing/           # Or any custom path via app_root / marketing_dir
│   ├── config.json      # Brand palette, category, font, music, links, clips, cadence
│   ├── queue.json       # Hook recipes (personas, titles, descriptions, clip segments)
│   ├── history.json     # Auto-committed publish log
│   └── metrics.json     # Auto-committed YouTube performance stats and scores
└── .github/workflows/
    └── organic-shorts.yml
```

## 5-Minute Setup for Any App

### 1. Add `marketing/config.json`

Create `marketing/config.json` in your app repository (or pass custom `app_root` / `marketing_dir` inputs for multi-app monorepos):

```json
{
  "slug": "my-app",
  "name": "My App",
  "youtube": {
    "category_id": "28"
  },
  "tiktok": {
    "hashtag": "#app"
  },
  "brand": {
    "title": "MY APP",
    "cta": "DOWNLOAD ON IOS & ANDROID",
    "default_badge": "TRY FREE",
    "bg": "#0B1020",
    "primary": "#4FD1C5",
    "accent": "#F6AD55",
    "text": "#FFFFFF",
    "muted": "#CBD5E0",
    "font": "assets/DisplayFont.ttf",
    "music": "assets/Theme.mp3",
    "end_variants": [
      "BUILT FOR SPEED.",
      "WORKS 100% OFFLINE."
    ]
  },
  "store_links": {
    "ios": "https://apps.apple.com/app/id0000000000",
    "android": "https://play.google.com/store/apps/details?id=com.studio.myapp",
    "web": "https://example.com/my-app/"
  },
  "sources": {
    "default": "media/demo-1920x1080.mp4"
  },
  "cadence": {
    "posts_per_day": 3,
    "posts_per_week": 21,
    "utc_hours": [2, 16, 21],
    "pacific_times": ["08:00", "13:00", "18:00"],
    "max_daily_youtube": 3
  },
  "public_video_url": "",
  "banned_title_terms": []
}
```

Common YouTube `category_id` values: `"20"` (Gaming), `"28"` (Science & Technology), `"27"` (Education), `"26"` (Howto & Style), `"22"` (People & Blogs), `"24"` (Entertainment). `brand.font`, `brand.music`, `store_links`, `youtube`, and `tiktok` are all optional.

### 2. Add `marketing/queue.json`

Create `marketing/queue.json` with your hook recipes. Each segment supports `zoom_center`, `zoom_left`, `zoom_right`, `punch_in`, `fit_wide`, or `fill_vertical` (for native 9:16 portrait recordings), and can reference any named key in `config.sources`:

```json
{
  "posts": [
    {
      "id": "hook-01",
      "persona": "arcade-action",
      "hook_angle": "instant-payoff",
      "title": "Pure 60 FPS offline arcade action #shorts",
      "description": "Play now on iOS & Android.",
      "tags": ["indiegame", "mobilegaming", "shorts"],
      "end_subtitle": "NO ADS. JUST ACTION.",
      "segments": [
        {
          "source": "default",
          "start": 2.0,
          "dur": 4.0,
          "mode": "punch_in",
          "caption": "NO ENERGY TIMERS"
        },
        {
          "source": "default",
          "start": 8.5,
          "dur": 4.5,
          "mode": "zoom_center",
          "caption": "100% OFFLINE PLAY"
        }
      ]
    }
  ]
}
```

### 3. Add the Caller Workflow

Copy [`templates/app-caller.yml`](templates/app-caller.yml) into `<your-app-repo>/.github/workflows/organic-shorts.yml`. It schedules 3x/day publishing (`02:00`, `16:00`, `21:00` UTC with up to 600s anti-spam cadence jitter) and nightly metrics sync (`09:00` UTC). For a monorepo hosting multiple apps, pass distinct `app_root` and/or `marketing_dir` inputs per job.

### 4. Configure Repository Secrets

Add secrets in `<your-app-repo> -> Settings -> Secrets and variables -> Actions`:

| Secret | Required For |
| --- | --- |
| `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN` | YouTube Shorts upload & nightly metrics sync |
| `YOUTUBE_API_KEY` | Optional YouTube Data API read key for metrics sync (falls back to public stats automatically) |
| `BSKY_HANDLE`, `BSKY_APP_PASSWORD` | Bluesky video post (optional) |
| `TIKTOK_ACCESS_TOKEN` | TikTok upload (optional) |
| `IG_USER_ID`, `IG_ACCESS_TOKEN` | Instagram Reels upload (optional; uses `public_video_url`) |
| `ORGANIC_WEBHOOK_URL` | Custom webhook dispatch (optional) |

### 5. Lint and Trigger a Dry Run

Run `--lint` and `--dry-run` locally, push to `main`, and trigger the workflow via `workflow_dispatch` to verify end-to-end publishing and automatic commit of `marketing/history.json`.

## YouTube Quota Rule: 1 Google Cloud Project Per App

YouTube Data API v3 enforces a default quota of **10,000 units/day per Google Cloud Project**:

- **Video upload (`videos.insert`)**: `1,600 units` per upload -> **6 uploads/day maximum** (`6 x 1,600 = 9,600 units`) per project.
- **Metrics sync (`videos.list?part=statistics`)**: `1 unit` per batch of up to 50 videos (virtually free).

**Rule:** Always create **one dedicated Google Cloud Project per app** (e.g. `app-one-organic`, `app-two-organic`, `app-three-organic`). Sharing a single Google Cloud Project across multiple apps splits the 6 uploads/day ceiling across every channel and causes daily quota exhaustion.

Per-app isolation also applies locally: `--auth-youtube` stores refresh credentials under `~/.config/<slug>/youtube-oauth.json`, and `cadence.max_daily_youtube` (default `3`) enforces a per-UTC-day safety cap inside the engine.

## Closed-Loop YouTube Analytics & Winner Weighting

1. **Nightly Sync (`sync-metrics.yml`)**: Calls `engine.publish --sync-metrics`, which extracts every YouTube video ID from `marketing/history.json` (`shorts/`, `watch?v=`, `youtu.be/`), batch-fetches views/likes/comments in chunks of 50, and writes `marketing/metrics.json` with per-video stats, `post_scores`, and `persona_scores`.
2. **Winner Scoring (`score_post`)**:
   - Cold-start guard: returns `1.0` until at least **5 published posts have >= 50 views**.
   - Once warmed up, compares each post's score (or its persona average if unmeasured) against the median and maps it into **`[0.25, 2.5]`**:
     - Top performers scale up toward **`2.5x`** (winners recycle up to 2.5x more often).
     - Bottom-20% underperformers scale down to **`0.25x`** (gracefully throttled while preserving exploration).
3. **Selection & Anti-Duplicate Rendering (`select_next_post` + `render_short`)**:
   - Ranks posts by **effective cycle** = `posted_count / score_post(post, metrics)`.
   - Unposted recipes (`posted_count == 0`) always run first for full catalog exploration.
   - Avoids consecutive repeats of the same `post_id` or `persona`.
   - Each repeat cycle automatically varies segment start offsets, subtle color saturation, end-card subtitle variants, and deterministic music offsets so recycled winners stay visually distinct.

## Local CLI Reference

Run commands from the engine repository (or from any app repository with `PYTHONPATH=~/organic-engine`):

```bash
# Validate config, queue recipes, title lengths, and local media paths
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --lint

# Validate a specific app pack inside a multi-app monorepo
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root apps/my-app --marketing-dir marketing --lint

# Inspect queue progress, daily caps, next scheduled post, and effective cycle weights
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --status

# Select and render the next Short locally without uploading or mutating history
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --dry-run

# Pull latest YouTube views/likes/comments and update marketing/metrics.json
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --sync-metrics

# Run interactive YouTube OAuth flow and save credentials to ~/.config/<slug>/youtube-oauth.json
PYTHONPATH=~/organic-engine python3 -m engine.publish --app-root . --auth-youtube \
  --client-id "$YOUTUBE_CLIENT_ID" \
  --client-secret "$YOUTUBE_CLIENT_SECRET"
```
