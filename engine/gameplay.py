"""Record new gameplay with a game's bot and turn it into finished, unposted Shorts.

The bot players are built by bots/build.py. This runs in the Record Gameplay workflow, on a Mac runner.
"""

import argparse
import contextlib
import importlib.util
import json
import math
import os
import random
import subprocess
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine import bot_history, bot_status, rooms, stores
from engine.clip_store import CLIP_RELEASE, delete_videos, upload_clips
from engine.analytics import count_remaining_stock
from engine.clips import build_posts, titled
from engine.config import load_json
from engine.pace import normalize_pace_state, resolve_pace_config
from engine.registry import DEFAULT_REGISTRY_FILE, bot_queue_path, list_registered_apps, load_registered_pack
from engine.render import render_short
from engine.store import name_stores
from engine.volume import footage_hold
from engine.youtube import parse_iso_timestamp

PLAYER_RELEASE = "gameplay-bot"
PLAYER_ASSET = "player.zip"
RAW_SECONDS = 13
MAX_CLIPS_PER_RUN = 24
STOCK_MARGIN = 1.5
KEEP_POSTED_DAYS = 30
SECONDS_PER_CLIP_LIMIT = 240
# The bot plays the real game, so it gets no network: no analytics events, ad requests or leaderboard scores.
NO_NETWORK = "(version 1)(allow default)(deny network* (remote ip))"


def clips_wanted(pack, now, restock=False):
    """How many clips to record so the next pace step is never held up by stock. `restock` replaces them all."""
    pace_cfg = resolve_pace_config(pack["config"])
    rate = int(normalize_pace_state(pack["pace"], pace_cfg, history=pack["history"], now=now)["rate"])
    next_rate = min((r for r in pace_cfg["rates"] if r > rate), default=rate)
    target = math.ceil(next_rate * pace_cfg["stock_days"] * STOCK_MARGIN)
    if restock:
        return min(MAX_CLIPS_PER_RUN, target)
    queue = pack["queue"]
    if footage_hold(queue, pack["history"], pack["config"], pace_cfg):
        # Clips cut from the same few seconds do not count as stock.
        queue = {"posts": [p for p in queue["posts"] if not p.get("segments")]}
    stock = sum(count_remaining_stock(queue, pack["history"]).values())
    return max(0, min(MAX_CLIPS_PER_RUN, target - stock))


def recording_plan(registry_path, now, app_slug=None, count=None, restock=False):
    """GitHub Actions matrix entries for every app whose bot has clips to record."""
    entries = []
    # Naming a switched-off app records it too, so it has clips the day its channel is connected.
    named = app_slug.split(",") if app_slug and app_slug != "all" else None
    for slug, cfg in list_registered_apps(registry_path, enabled_only=not named):
        bot = cfg.get("bot")
        if not bot or (named and slug not in named):
            continue
        queue = load_json(bot_queue_path(Path(registry_path).resolve().parent, slug), {})
        live = stores.load(Path(registry_path).resolve().parent).get(slug)
        if not (restock or count) and stores.misfit({"version": queue.get("version")}, live):
            # The bot plays a version that is not in the stores, so more of its clips could not be posted either.
            continue
        pack = load_registered_pack(registry_path, slug, fetch_remote_queue=False, include_bot_posts=True)
        wanted = count or clips_wanted(pack, now, restock)
        if wanted:
            entries.append({
                "slug": slug, "count": wanted, "repo": bot["repo"], "sparse_paths": "\n".join(bot["sparse_paths"]),
            })
    return entries


def play(player, output, count, seed, extra=(), runner=subprocess.run):
    """Run the bot until it has filmed `count` clips into `output`."""
    executables = sorted((Path(player) / "Contents" / "MacOS").iterdir())
    if len(executables) != 1:
        raise RuntimeError(f"Expected one executable in {player}, found {len(executables)}")
    log = Path(output).with_suffix(".log")
    cmd = [
        "sandbox-exec", "-p", NO_NETWORK, str(executables[0]), "-batchmode", "-logFile", str(log),
        "-botOutput", str(output), "-botClips", str(count), "-botSeed", str(seed), "-botSeconds", str(RAW_SECONDS),
        *extra,
    ]
    result = runner(cmd, timeout=120 + count * SECONDS_PER_CLIP_LIMIT)
    if result.returncode:
        tail = log.read_text(encoding="utf-8", errors="replace")[-3000:] if log.is_file() else "no log written"
        raise RuntimeError(f"Gameplay bot exited with {result.returncode}\n{tail}")


def clip_id(slug, seed, index):
    """Every app shares one clip release, so the app is part of the name."""
    return f"bot-{slug}-{seed}-{index + 1:03d}"


def as_release_post(post, repo):
    """Turn a rendered recipe into a post whose finished video waits in the clip release."""
    finished = {k: v for k, v in post.items() if k not in ("segments", "source")}
    finished.update(release_asset=f"{post['id']}.mp4", release_tag=CLIP_RELEASE, github_repo=repo)
    return finished


def unique_title(title, label, taken):
    candidate, run = titled(title, label), 2
    while candidate in taken:
        candidate, run = titled(title, f"{label}, Run {run}"), run + 1
    taken.add(candidate)
    return candidate


def cast_clips(characters, posts, count):
    """Who stars in each new clip, so that clips of every character even out."""
    clips = Counter(p.get("character") for p in posts)
    cast = []
    for _ in range(count):
        cast.append(min(characters, key=lambda name: clips[name]))
        clips[cast[-1]] += 1
    return cast


def plan_openings(cast, posts, share):
    """Which new clips open on their character, so that `share` of every character's clips do."""
    clips = Counter(p.get("character") for p in posts if "opening" in p)
    opened = Counter(p.get("character") for p in posts if p.get("opening"))
    openings = []
    for name in cast:
        clips[name] += 1
        openings.append(opened[name] < round(share * clips[name]))
        opened[name] += openings[-1]
    return openings


def record_recipes(pack, player, count, seed, work, videos):
    """Film raw runs, then dress each one with the app's own captions, end card and music."""
    root = Path(pack["root"]).resolve()
    raw = Path(work).resolve() / "raw"
    config = pack["config"]
    characters = config["bot"].get("characters")
    cast = cast_clips(characters, pack["queue"]["posts"], count) if characters else []
    extra = ("-botCharacters", ",".join(cast)) if cast else ()
    share = config["bot"].get("opening_share")
    openings = plan_openings(cast, pack["queue"]["posts"], share) if share else []
    if openings:
        extra += ("-botOpenings", ",".join(str(int(opens)) for opens in openings))
    play(player, raw, count, seed, extra=extra)
    slug = config["slug"]
    brand = config.get("brand") or {}
    templates = []
    if config["bot"].get("templates"):
        templates = load_json(Path(pack["registry_dir"]) / config["bot"]["templates"], {"posts": []})["posts"]
        templates = name_stores(templates, config.get("store_links"))
    # A hook with an `opening` speaks about that character, so it only fits clips that open on them.
    hook_ids = set(config.get("footage_hooks") or []) | {t["id"] for t in templates if not t.get("opening")}
    known = pack["queue"]["posts"] + templates
    by_id = {p["id"]: p for p in known}
    taken = {p.get("title") for p in known}
    created = []
    for index, label_file in enumerate(sorted(raw.glob("clip*.txt"))):
        video = label_file.with_suffix(".mp4")
        hooks = hook_ids
        if openings and openings[index]:
            hooks = {t["id"] for t in templates if t.get("opening") == cast[index]}
        post = build_posts(video.relative_to(root).as_posix(), RAW_SECONDS, known, brand, hooks)[0]
        post["id"] = clip_id(slug, seed, index)
        post["title"] = unique_title(
            by_id[post["template_id"]]["title"], label_file.read_text(encoding="utf-8").strip(), taken
        )
        if cast:
            post["character"] = cast[index]
        if openings:
            post["opening"] = openings[index]
        render_short(pack, post, videos / f"{post['id']}.mp4")
        known.append(post)
        created.append(post)
    return created


def load_marketing_module(root, relative):
    path = Path(root) / relative
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def puzzle_clips(catalogue, slug, posts, count, seed):
    """New neon connect clips: unseen stage and language pairs, dressed with the game's own wording."""
    dice = random.Random(seed)
    stages = catalogue.suitable_stages(*catalogue.NEW_LINES)
    taken = {p.get("title") for p in posts}
    clips = []
    for index in range(count):
        language = ("en", "ja")[index % 2]
        angle = dice.choice(sorted(catalogue.HOOKS[language]))
        dice.shuffle(stages)
        word = "ステージ" if language == "ja" else "Stage"
        world, stage, title = next(
            (w, s, t)
            for w, s in stages
            for t in catalogue.TITLES[language][angle]
            if f"{t} {word} {w}-{s} #Shorts" not in taken
        )
        clip = {
            "id": clip_id(slug, seed, index),
            "language": language,
            "angle": angle,
            "hook": dice.choice(catalogue.HOOKS[language][angle] + catalogue.NEW_HOOKS[language][angle]),
            "world": world,
            "stage": stage,
            "backdrop": dice.randrange(catalogue.BACKDROPS),
            "scene": dice.randrange(catalogue.REWARD_SCENES),
            "affirmation": dice.randrange(catalogue.AFFIRMATIONS),
            "chime": dice.randrange(5),
            "tags": catalogue.TAGS[language],
            "title": f"{title} {word} {world}-{stage} #Shorts",
            **dice.choice(catalogue.NEW_FORMATS[angle]),
        }
        clip["description"] = catalogue.describe(clip)
        taken.add(clip["title"])
        clips.append(clip)
    return clips


def record_puzzles(pack, player, count, seed, work, videos):
    """Film neon connect puzzles and finish them with the game's own encoder."""
    root = Path(pack["root"])
    catalogue = load_marketing_module(root, "marketing/catalogue.py")
    encoder = load_marketing_module(root, "marketing/render/render.py")
    clips = puzzle_clips(catalogue, pack["config"]["slug"], pack["queue"]["posts"], count, seed)
    listing = Path(work) / "clips.json"
    listing.write_text(json.dumps({"clips": clips}, ensure_ascii=False), encoding="utf-8")
    frames = Path(work) / "frames"
    play(player, frames, count, seed, extra=("-botCatalogue", str(listing)))
    font = encoder.RESOURCES / "Font" / "ZenMaruGothic-Bold.ttf"
    for clip in clips:
        encoder.encode(clip, frames, videos, font)
    fields = ("id", "language", "title", "description", "tags")
    return [dict({k: clip[k] for k in fields}, persona=clip["angle"]) for clip in clips]


def record_rooms(pack, player, count, seed, work, videos):
    """Film Squeaky Movers rooms. The game's own film recorder finishes them, words and sound included."""
    slug = pack["config"]["slug"]
    known = pack["queue"]["posts"]
    hooks = load_json(Path(pack["registry_dir"]) / pack["config"]["bot"]["templates"], {"posts": []})["posts"]
    taken = {p.get("title") for p in known}
    posts, orders = [], []
    for index, clip in enumerate(rooms.plan_clips(rooms.load_levels(pack["root"]), hooks, known, count, seed)):
        post = {"id": clip_id(slug, seed, index), "level": clip["level"]}
        post.update({k: clip["hook"][k] for k in ("language", "persona", "tags")})
        post["title"] = unique_title(clip["title"], f"Level {clip['level']}", taken)
        post["description"] = clip["hook"]["description"].format(blocks=clip["blocks"])
        posts.append(post)
        orders.append({"id": post["id"], **{k: clip[k] for k in ("text", "level", "seed", "style")}})
    listing = Path(work) / "clips.json"
    listing.write_text(json.dumps({**rooms.closing_words(pack["root"], pack["config"].get("store_links")), "clips": orders}), encoding="utf-8")
    raw = Path(work) / "raw"
    play(player, raw, count, seed, extra=("-botCatalogue", str(listing)))
    for post in posts:
        (raw / f"{post['id']}.mp4").replace(videos / f"{post['id']}.mp4")
    return posts


RECORDERS = {"recipes": record_recipes, "puzzles": record_puzzles, "rooms": record_rooms}


def tidy_posted(posts, history, now):
    """Split bot posts into the ones to keep listing and the videos no longer needed."""
    posted = {
        e.get("post_id"): parse_iso_timestamp(e.get("published_at"))
        for e in history if isinstance(e, dict) and e.get("target") == "youtube"
    }
    keep, stale = [], []
    for post in posts:
        when = posted.get(post["id"])
        if when is None:
            keep.append(post)
            continue
        if now - when > timedelta(days=1) and not post.get("video_deleted"):
            stale.append(post["release_asset"])
            post = dict(post, video_deleted=True)
        if now - when < timedelta(days=KEEP_POSTED_DAYS):
            keep.append(post)
    return keep, stale


def retire_outdated(posts, history, build, now, live=None):
    """Split bot posts into the ones to keep listing and the videos of outdated clips nobody can still be posting."""
    posted = {e.get("post_id") for e in history if isinstance(e, dict)}
    keep, stale = [], []
    for post in posts:
        if post["id"] in posted or (post.get("build") == build and names_open_stores(post, live)):
            keep.append(post)
        elif "retired_at" not in post:
            keep.append(dict(post, retired_at=now.isoformat()))
        elif now - parse_iso_timestamp(post["retired_at"]) < timedelta(days=1):
            keep.append(post)
        else:
            stale.append(post["release_asset"])
    return keep, stale


def names_open_stores(post, live):
    """False for a clip that names a store without the game. One that leaves out a new store is still true."""
    return not live or set(post.get("stores") or []) <= set(live)


def progress(work, videos, count):
    """What the recorder is on, read from the files it has written so far."""
    filmed = (
        sum(1 for _ in Path(work).glob("raw/clip*.txt"))
        or sum(1 for _ in Path(work).glob("frames/*/"))
        or sum(1 for p in Path(work).glob("raw/bot-*.mp4") if not p.name.endswith(".pictures.mp4"))
    )
    return bot_status.progress_text(filmed, sum(1 for _ in Path(videos).glob("*.mp4")), count)


def record(
    registry_path, slug, player, count, seed, clip_repo, media_root=None, videos=None, now=None, live_status=False,
    build=None, version=None,
):
    """Record, publish and queue `count` new clips. With `videos` set, only write the clips there.

    `build` is the game commit the player was built from and `version` the number players see for it. Queued clips of
    any other build, or naming a store without the game, are retired.
    """
    now = now or datetime.now(timezone.utc)
    pack = load_registered_pack(registry_path, slug, media_root_override=media_root, include_bot_posts=True, keep_outdated=True)
    recorder = RECORDERS[pack["config"]["bot"]["recorder"]]
    with tempfile.TemporaryDirectory(prefix=".gameplay-bot-", dir=pack["root"]) as work:
        folder = Path(videos) if videos else Path(work) / "videos"
        folder.mkdir(parents=True, exist_ok=True)
        watcher = contextlib.nullcontext()
        if live_status:
            watcher = bot_status.live(slug, pack["config"]["name"], lambda: progress(work, folder, count))
        with watcher:
            posts = [as_release_post(p, clip_repo) for p in recorder(pack, player, count, seed, work, folder)]
        if videos:
            return posts
        upload_clips([folder / p["release_asset"] for p in posts], clip_repo)
    path = bot_queue_path(pack["registry_dir"], slug)
    queue = load_json(path, {"posts": []})
    keep, stale = tidy_posted(queue["posts"], pack["history"], now)
    if build:
        live = stores.load(pack["registry_dir"]).get(slug)
        shows = {"build": build, **({"version": version} if version else {}), **({"stores": sorted(live)} if live else {})}
        posts = [dict(p, **shows) for p in posts]
        keep, retired = retire_outdated(keep, pack["history"], build, now, live)
        stale += retired
        queue = {**{k: v for k, v in queue.items() if k not in ("version", "stores")}, **shows}
    queue["posts"] = keep + posts
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(queue, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    bot_history.add_run(pack, posts, now)
    delete_videos(stale, clip_repo)
    return posts


def main():
    parser = argparse.ArgumentParser(description="Record new gameplay clips with a game's bot")
    parser.add_argument("--registry", default=DEFAULT_REGISTRY_FILE)
    parser.add_argument("--app")
    parser.add_argument("--plan", action="store_true", help="Print the apps that need clips, as a workflow matrix")
    parser.add_argument("--restock", action="store_true", help="With --plan: replace every waiting clip")
    parser.add_argument("--count", type=int)
    parser.add_argument("--player", type=Path, help="Path of the bot's .app")
    parser.add_argument("--build", help="Commit of the game the bot was built from")
    parser.add_argument("--version", help="The game's version number in that commit")
    parser.add_argument("--media-root")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--videos", type=Path, help="Only write clips to this folder; upload and queue nothing")
    parser.add_argument("--live-status", action="store_true", help="Report progress to the iPhone app")
    parser.add_argument("--clip-repo", default=os.environ.get("GITHUB_REPOSITORY"))
    args = parser.parse_args()
    if args.plan:
        print(json.dumps({"include": recording_plan(args.registry, datetime.now(timezone.utc), args.app, args.count, args.restock)}))
        return
    if not (args.app and args.player and args.count and args.seed is not None and args.clip_repo):
        parser.error("recording needs --app, --player, --count, --seed and --clip-repo")
    posts = record(
        args.registry, args.app, args.player, args.count, args.seed, args.clip_repo,
        media_root=args.media_root, videos=args.videos, live_status=args.live_status, build=args.build,
        version=args.version,
    )
    print(json.dumps({"app": args.app, "recorded": [p["title"] for p in posts]}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
