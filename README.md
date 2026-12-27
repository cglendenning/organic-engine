# Organic Engine

Centralized multi-app organic vertical video (YouTube Shorts, Bluesky, TikTok, Instagram Reels, Webhook) rendering, publishing, safety/pacing automation, closed-loop analytics, and live fleet monitoring hub.

> **App ↔ Engine Contract:** See [`CONTRACT.md`](CONTRACT.md) for the authoritative interface specification.

## Centralized Hub Architecture

Every registered app is declared in a **single [`apps.json`](apps.json)** file inside `organic-engine`. App repositories need **zero knowledge of `organic-engine`** — no publishing workflows, no marketing scripts, and no YouTube OAuth secrets inside game/app repos.

```text
cglendenning/organic-engine/
├── apps.json                    # Single registry of all registered apps & their configs
├── CONTRACT.md                  # Authoritative App <-> Engine interface specification
├── queues/
│   ├── tread-shred.json         # Tread Shred 45 hook recipes
│   └── neon-connect.json        # Local fallback copy (live manifest lives in shorts-library release)
├── state/
│   ├── fleet-status.json        # Native cross-channel health & emergency pause state
│   ├── tread-shred/             # history.json, metrics.json, pace.json
│   └── neon-connect/            # history.json, metrics.json, pace.json
├── engine/
│   ├── registry.py              # Loads apps.json, resolves queues, media roots, and CI matrix
│   ├── config.py                # Pack loader & linter (rendered, local video, release clips)
│   ├── youtube.py               # Official YouTube Data API v3 client (zero HTML scraping)
│   ├── pace.py                  # Adaptive daily pacing, slot gating, violation & reach-drop checks
│   ├── fleet.py                 # Cross-channel health tracking & emergency pause brake
│   ├── learning.py              # Idempotent 48h/7d observation ledger & Thompson Sampling bandit
│   ├── render.py                # Pillow RGBA overlays + ffmpeg 1080x1920 vertical renderer
│   ├── analytics.py             # Settled scoring, history reconciliation, language-aware selection
│   ├── publish.py               # CLI entrypoint, OAuth helper, resilient multi-platform publisher
│   └── dashboard.py             # Live monitoring web app (auto-loads apps.json & state/)
└── .github/workflows/
    ├── hub-publish.yml          # Central scheduled/manual publisher (per-app GitHub Environments)
    ├── hub-sync-metrics.yml     # YouTube Data API v3 metrics sync, about hourly
    └── ci.yml                   # Registry lint + unit, safety, dashboard & render tests
```

## Cloud Firestore & Native iPhone Monitor App

Nothing runs locally. After every scheduled publish (`hub-publish.yml`) and hourly metrics sync (`hub-sync-metrics.yml`), GitHub Actions automatically syncs the full fleet snapshot into **Cloud Firestore** (`organic-engine-hub`) via [`engine/firestore_sync.py`](engine/firestore_sync.py).

- **Native iOS App**: [`ios/OrganicEngineMonitor`](ios/OrganicEngineMonitor) (`com.cglendenning.organicengine`) — SwiftUI app with Overview, Apps, Learning (Thompson Sampling posteriors & objective/proxy status), and Activity (with 1-tap YouTube & YouTube Studio links).
- **OTA Install Page**: Hosted permanently over HTTPS on Firebase Hosting at `https://organic-engine-hub.web.app/`.
- **Manual Firestore Sync**:
  ```bash
  python3 -m engine.firestore_sync --registry apps.json
  ```

## Registering a New App

1. Add an entry under `"apps"` in [`apps.json`](apps.json) (see [`CONTRACT.md`](CONTRACT.md)).
2. Create a matching **GitHub Environment** in `cglendenning/organic-engine` (`Settings -> Environments`) and add that app's isolated secrets (`YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`, `YOUTUBE_CHANNEL_ID`, plus any optional Bluesky/TikTok/Instagram/Webhook secrets).
   - If the app's media or release clips live in a **private** GitHub repo, set the repo-level secret `ORGANIC_APPS_TOKEN` (read-only PAT for that repo).
3. Validate locally (`hub-publish.yml` dispatches hourly from `apps.json` automatically — **no workflow YAML edits required**):

```bash
python3 -m engine.publish --registry apps.json --lint --offline
python3 -m engine.publish --registry apps.json --app <slug> --status
python3 -m engine.publish --registry apps.json --app <slug> --check
```

## Posting Timer

`posting-timer.yml` starts the publisher every 30 minutes for whatever is due, starts the gameplay bots every two hours, then starts itself again. It exists because GitHub skips most scheduled runs. The 30 minutes come from the wait timer on the `posting-timer` environment, which uses no machine time. To stop it, disable the workflow in the Actions tab.

## Gameplay Bots

`record-gameplay.yml` runs every two hours on a free GitHub Mac. For each enabled app that is short of fresh clips, it plays the game, renders finished Shorts, stores them in this repo's `gameplay-clips` release and queues them in `queues/bot/<slug>.json`. Posted videos are deleted after a day.

The bot is a separate recording build of the game, never shipped to players. After a game update, rebuild it on a Mac with Unity:

```bash
python3 bots/build.py --app <slug> --checkout <game checkout> --work <new empty folder> --publish
```

`ORGANIC_APPS_TOKEN` needs read access to the game's repo. To record a switched-off app before launch, run the workflow with its slug.

## Market Report

`market-report.yml` makes one card a day for the iPhone app: what other mobile games are doing well, and the one thing holding revenue back most, with exactly what to do about it. The posting timer starts it.

- `engine/market.py` collects free public evidence (App Store charts, new games that already earn, store pages, reviews and industry news) and turns it into numbered facts.
- `engine/market_report.py` asks Claude to write the card from those facts. A card is rejected if it cites a fact that does not exist or uses a number its evidence does not contain.
- `engine/claude.py` holds the $15 monthly cap. The most a request could cost is set aside before it is sent.
- Game profiles, evidence and spending are kept in a private Firestore collection, because this repository is public.
- It needs the `ANTHROPIC_API_KEY` repository secret, and skips itself without one.

## Built-In Safety Protections

- **Strict Channel-ID Guard**: Verifies `channels.list(mine=true)` matches `YOUTUBE_CHANNEL_ID` / `youtube.channel_id` before any upload or check (fail-closed).
- **Zero HTML Scraping**: Uses official YouTube Data API v3 only; fails loudly on API errors without overwriting `metrics.json` with zeros.
- **Violation & Reach-Drop Detection**: Monitors removed/rejected/hidden videos, strike-induced `longUploadsStatus` loss, `uploadLimitExceeded`, channel suspension, and settled reach drops — automatically stepping back pace or pausing.
- **Duplicate Prevention**: Combines workflow `concurrency` locks, YouTube upload ID-tag reconciliation, immediate per-channel state persistence, and `if: always()` state commits.
- **No Unintended Reposts**: Defaults to `repeat_policy: "never"`.
- **Language-Controlled Scheduling**: Slot-to-language routing guarantees exact multi-language cadences (e.g., 1 EN + 1 JA/day) and sets YouTube `defaultLanguage` & `defaultAudioLanguage`.
- **Fair Settling Window & Retention Scoring**: Excludes videos younger than `settling_days` (default `4` days) from scoring, weights settled winners by official YouTube Analytics retention (`averageViewPercentage`, `subscribersGained`) + optional `state/<slug>/installs.json` UTM install attribution, renders explicit `brand.search_cta` search pills on end-cards, and includes 1-click YouTube Studio links in the monitoring dashboard to attach Related Videos.
- **Native Fleet Emergency Brake**: Shared `state/fleet-status.json` warns or pauses peer channels when any app suffers a suspension or strike.

## YouTube Quota & Rate-Limit Rules

YouTube Data API v3 grants a default quota of **10,000 units/day per Google Cloud Project**:

- **Video upload (`videos.insert`)**: **100 units** per upload ([YouTube Quota Calculator](https://developers.google.com/youtube/v3/determine_quota_cost)) — up to 100 API uploads/day on default quota.
- **Metrics & status checks (`videos.list`, `channels.list`, `playlistItems.list`)**: **1 unit** per call.

Even though API quota allows up to 100 uploads/day, YouTube enforces **separate per-channel daily upload limits (`uploadLimitExceeded`)** and spam/repetitive-content reviews. Always keep one Google Cloud Project per app, use adaptive pacing or conservative daily caps, and keep `repeat_policy: "never"` unless you explicitly opt into recycling.
