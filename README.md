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
│   ├── onboard.py               # One command that sets up a new game
│   ├── stores.py                # What both stores sell, and whether a clip is true of it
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

A new game in the App Store or on Google Play is noticed by itself (`engine/new_apps.py`), and the iPhone app asks whether to add it. After "Add it", the hourly Mac job starts a Claude session that follows [`bots/new-game.md`](bots/new-game.md): it registers the game, writes and tests its bot and has the first clips filmed. The Mac then opens the page with the two YouTube steps, and posting starts once they are done (`engine/new_game.py`). Every game has its own channel.

The same can be done by hand. One command does it, and is safe to run again at any time:

```bash
python3 -m engine.onboard --checkout ~/apps/games/<game>            # set up everything possible
python3 -m engine.onboard --checkout ~/apps/games/<game> --check    # show what is done and what is left
python3 -m engine.onboard --checkout ~/apps/games/<game> --enable   # start posting, once everything is ready
```

It reads the game's name, app identifiers and repo from its folder, finds its store pages, adds it to `apps.json` switched off, creates its GitHub Environment and stores its secrets there.

The channel's owner does two things, both on one page the command opens: create the YouTube channel, and allow posting to it. Any channel other than the game's own is refused.

- **Clips**: the game's repo needs a `shorts-library` release with `queue.json` and one `{id}.mp4` per post. A game can have a gameplay bot instead (below).
- **Private repos**: `ORGANIC_APPS_TOKEN` must be able to read the game's repo. A read-only token for all repositories never needs changing again.
- **Google project**: Google's [rules](https://developers.google.com/youtube/terms/developer-policies) allow one project per tool, so new apps share the engine's, saved in `~/.config/organic-engine/youtube-client.json`. The four oldest apps keep their own sign-ins.

## Posting Timer

`posting-timer.yml` starts the publisher every 30 minutes for whatever is due, starts the gameplay bots every two hours, then starts itself again. It exists because GitHub skips most scheduled runs. The 30 minutes come from the wait timer on the `posting-timer` environment, which uses no machine time. To stop it, disable the workflow in the Actions tab.

## Gameplay Bots

`record-gameplay.yml` runs every two hours on a free GitHub Mac. For each enabled app that is short of fresh clips, it plays the game, renders finished Shorts, stores them in this repo's `gameplay-clips` release and queues them in `queues/bot/<slug>.json`. Posted videos are deleted after a day.

The bot is a separate recording build of the game, never shipped to players. It keeps up with the games by itself:

1. Every hour a Mac with Unity runs `python3 bots/build.py --changed`. It looks up the version the stores sell in the game's history on `main` and compares it with the version its bot plays. Work that is not in a store yet is left alone. A game's folder in `~/apps/games` is found by its GitHub address, so it can have any name.
2. A game whose stores sell another version gets a new bot. The bot must film and finish one clip before it is published to the game repo's `gameplay-bot` release.
3. The workflow then records a full stock of clips. Each clip carries the game version it shows and the stores that had the game. When the new clips are queued, waiting clips of any other version are never posted, and their videos are deleted a day later.

A bot that cannot play the new version is not published: posting goes on with the clips there are, and the iPhone app says the bot needs a fix. The file to fix is the game's bot in `bots/unity/`.

For a game with several characters, `bot.characters` shares the clips evenly between them. `bot.opening_share` is the share of clips that open on their character, with captions from the hooks marked `"opening": "<character>"`. Skyline CEO uses both, and every one of its clips ends on the CEO's pose for the level.

Set up the hourly run once per Mac; it logs to `~/Library/Logs/organic-engine-bots.log`:

```bash
cp bots/com.organicengine.bots.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.organicengine.bots.plist
```

To build one bot by hand, as for a new game:

```bash
python3 bots/build.py --app <slug> --checkout <game checkout> --work <new empty folder> --publish
```

`ORGANIC_APPS_TOKEN` needs read access to the game's repo. To record a switched-off app before launch, run the workflow with its slug.

### Clips Match the Stores

Before every round of posting, about every half hour, `engine/stores.py` reads the public pages of both stores and saves what they sell in `state/stores.json`. A clip is only posted when it is true of the stores:

- It shows a version players can get. A clip of a version that is not out yet waits. A clip of the version before goes on being posted until its replacements are recorded.
- It names only stores that have the game. Captions say `{free_on}`, which becomes "FREE ON IOS & ANDROID" or the one store that has it. When a game leaves a store, the clips that name it are recorded again without anyone asking. When a game reaches a second store, waiting clips are still true and are posted; their descriptions link both, and later clips name both.

A store that does not answer keeps what it last said.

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

Every Google Cloud project gets these [daily limits](https://developers.google.com/youtube/v3/determine_quota_cost):

- **Uploads (`videos.insert`)**: 100 a day, counted separately from everything else.
- **Metrics and status checks**: 10,000 units a day, 1 unit per call.

Apps that share a project share its 100 uploads. That is 25 apps at the starting 4 posts a day, or 4 at the top pace of 24. Ask Google for more before then, rather than adding projects.

YouTube also enforces **separate per-channel daily upload limits (`uploadLimitExceeded`)** and spam/repetitive-content reviews. Use adaptive pacing or conservative daily caps, and keep `repeat_policy: "never"` unless you explicitly opt into recycling.
