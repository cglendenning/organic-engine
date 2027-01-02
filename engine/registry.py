import json
import os
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine import stores
from engine.config import lint_pack, load_json
from engine.pace import normalize_pace_state, posts_owed, resolve_pace_config
from engine.store import name_stores
from engine.youtube import parse_iso_timestamp

DEFAULT_REGISTRY_FILE = "apps.json"


def _apps_env():
    env = dict(os.environ)
    apps_token = env.get("ORGANIC_APPS_TOKEN")
    if apps_token:
        env["GH_TOKEN"] = apps_token
    return env


def load_registry(registry_path):
    target = Path(registry_path).expanduser().resolve()
    if not target.is_file():
        raise FileNotFoundError(f"Registry file not found: {target}")
    raw = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("apps"), dict):
        raise ValueError(f"Registry file {target} must be a JSON object with an 'apps' object")
    return {
        "path": target,
        "dir": target.parent,
        "schema_version": raw.get("schema_version", 1),
        "fleet": raw.get("fleet") if isinstance(raw.get("fleet"), dict) else {},
        "apps": raw["apps"],
    }


def list_registered_apps(registry_path, enabled_only=True):
    reg = load_registry(registry_path)
    items = []
    for slug, cfg in sorted(reg["apps"].items()):
        if not isinstance(cfg, dict):
            continue
        if enabled_only and not cfg.get("enabled", True):
            continue
        items.append((slug, cfg))
    return items


def _resolve_fleet_for_app(reg, app_cfg):
    merged = dict(reg.get("fleet") or {})
    if isinstance(app_cfg.get("fleet"), dict):
        merged.update(app_cfg["fleet"])
    local_path = merged.get("local_path")
    if isinstance(local_path, str) and local_path.strip():
        candidate = Path(local_path.strip())
        if not candidate.is_absolute():
            candidate = (reg["dir"] / candidate).resolve()
        merged["local_path"] = str(candidate)
    return merged


def _resolve_media_root(reg, app_cfg, media_root_override=None):
    if media_root_override:
        return Path(media_root_override).expanduser().resolve()
    src_repo = app_cfg.get("source_repo")
    if isinstance(src_repo, dict):
        local_rel = src_repo.get("local_path")
        if isinstance(local_rel, str) and local_rel.strip():
            candidate = Path(local_rel.strip()).expanduser()
            if not candidate.is_absolute():
                candidate = (reg["dir"] / candidate).resolve()
            try:
                if candidate.is_dir():
                    next(candidate.iterdir(), None)
                    return candidate
            except OSError:
                pass
    return reg["dir"]


def _load_queue_for_app(reg, app_cfg, fetch_remote_queue=True, runner=subprocess.run):
    q_spec = app_cfg.get("queue")
    if isinstance(q_spec, str) and q_spec.strip():
        q_path = Path(q_spec.strip())
        if not q_path.is_absolute():
            q_path = (reg["dir"] / q_path).resolve()
        return load_json(q_path, {}), q_path

    if isinstance(q_spec, dict):
        fallback_path = None
        fb_raw = q_spec.get("fallback_path")
        if isinstance(fb_raw, str) and fb_raw.strip():
            fb = Path(fb_raw.strip())
            fallback_path = fb.resolve() if fb.is_absolute() else (reg["dir"] / fb).resolve()

        gh_repo = q_spec.get("github_repo")
        gh_release = q_spec.get("github_release")
        asset = q_spec.get("asset") or "queue.json"

        if fetch_remote_queue and gh_repo and gh_release:
            with tempfile.TemporaryDirectory(prefix="organic-queue-dl-") as tmp:
                cmd = [
                    "gh", "release", "download", str(gh_release),
                    "--repo", str(gh_repo),
                    "--pattern", str(asset),
                    "--dir", tmp,
                    "--clobber",
                ]
                result = runner(cmd, env=_apps_env(), capture_output=True, text=True, check=False, timeout=60)
                downloaded = Path(tmp) / asset
                if result.returncode == 0 and downloaded.is_file():
                    return json.loads(downloaded.read_text(encoding="utf-8")), downloaded

        if fallback_path and fallback_path.is_file():
            return load_json(fallback_path, {}), fallback_path

        return {}, fallback_path or (reg["dir"] / "missing-queue.json")

    return {}, reg["dir"] / "missing-queue.json"


def bot_queue_path(registry_dir, slug):
    return Path(registry_dir) / "queues" / "bot" / f"{slug}.json"


def without_outdated(posts, history, build):
    """Drop unposted clips that were not filmed from `build`, the game version the bot films now."""
    if not build:
        return posts
    posted = {e.get("post_id") for e in history if isinstance(e, dict)}
    return [p for p in posts if p.get("build") == build or p.get("id") in posted]


def true_of_stores(posts, history, live):
    """Drop unposted clips that show a version nobody can get yet, or name a store without the game."""
    posted = {e.get("post_id") for e in history if isinstance(e, dict)}
    return [p for p in posts if p.get("id") in posted or not stores.misfit(p, live)]


def load_registered_pack(
    registry_path,
    slug,
    media_root_override=None,
    fetch_remote_queue=True,
    runner=subprocess.run,
    include_bot_posts=False,
    keep_outdated=False,
    check_stores=True,
):
    """Load one app. `include_bot_posts` adds the clips its gameplay bot has recorded to the queue.

    Unposted clips that show an older version of the game are left out, unless `keep_outdated` is set.
    So are clips that are not true of the stores, unless `check_stores` is off.
    """
    reg = load_registry(registry_path)
    if slug not in reg["apps"]:
        raise KeyError(f"App '{slug}' is not registered in {reg['path']}")
    raw_cfg = reg["apps"][slug]
    if not isinstance(raw_cfg, dict):
        raise ValueError(f"App '{slug}' entry in {reg['path']} must be a JSON object")

    app_cfg = dict(raw_cfg)
    app_cfg.setdefault("slug", slug)
    merged_fleet = _resolve_fleet_for_app(reg, app_cfg)
    if merged_fleet:
        app_cfg["fleet"] = merged_fleet

    live = stores.load(reg["dir"]).get(slug)
    if app_cfg.get("store_links"):
        app_cfg["store_links"] = stores.open_links(app_cfg["store_links"], live)
    if app_cfg.get("brand"):
        app_cfg["brand"] = name_stores(app_cfg["brand"], app_cfg.get("store_links"))

    state_rel = app_cfg.get("state_dir") or f"state/{slug}"
    state_dir = Path(state_rel)
    if not state_dir.is_absolute():
        state_dir = (reg["dir"] / state_dir).resolve()

    media_root = _resolve_media_root(reg, app_cfg, media_root_override=media_root_override)
    queue_data, queue_path = _load_queue_for_app(
        reg, app_cfg, fetch_remote_queue=fetch_remote_queue, runner=runner
    )
    store_hold = None
    if include_bot_posts:
        bot_queue = load_json(bot_queue_path(reg["dir"], slug), {"posts": []})
        posts = list(queue_data.get("posts") or []) + bot_queue["posts"]
        if not keep_outdated:
            history = load_json(state_dir / "history.json", [])
            posts = without_outdated(posts, history, bot_queue.get("build"))
            if check_stores:
                store_hold = stores.describe_hold(posts, history, live)
                posts = true_of_stores(posts, history, live)
        queue_data = dict(queue_data, posts=posts)

    paths = {
        "config": reg["path"],
        "queue": queue_path,
        "history": state_dir / "history.json",
        "metrics": state_dir / "metrics.json",
        "pace": state_dir / "pace.json",
        "installs": state_dir / "installs.json",
        "observations": state_dir / "observations.json",
        "learning": state_dir / "learning.json",
        "decisions": state_dir / "decisions.json",
    }
    return {
        "store_report": stores.report(load_json(bot_queue_path(reg["dir"], slug), {}), live),
        "store_hold": store_hold,
        "root": media_root,
        "marketing_dir": state_dir,
        "state_dir": state_dir,
        "registry_path": reg["path"],
        "registry_dir": reg["dir"],
        "config": app_cfg,
        "queue": queue_data,
        "history": load_json(paths["history"], []),
        "metrics": load_json(paths["metrics"], {}),
        "pace": load_json(paths["pace"], {}),
        "installs": load_json(paths["installs"], {}),
        "observations": load_json(paths["observations"], {}),
        "learning": load_json(paths["learning"], {}),
        "decisions": load_json(paths["decisions"], []),
        "paths": paths,
    }


def _cron_hours(cron_key):
    parts = str(cron_key or "").strip().split()
    if len(parts) < 2:
        return set()
    hour_field = parts[1]
    if hour_field == "*":
        return set(range(24))
    hours = set()
    for token in hour_field.split(","):
        token = token.strip()
        if not token:
            continue
        if token.startswith("*/"):
            try:
                step = int(token[2:])
                if step > 0:
                    hours.update(range(0, 24, step))
            except ValueError:
                continue
        elif "-" in token:
            try:
                lo, hi = token.split("-", 1)
                hours.update(range(int(lo), int(hi) + 1))
            except ValueError:
                continue
        else:
            try:
                hours.add(int(token))
            except ValueError:
                continue
    return {h for h in hours if 0 <= h <= 23}


def _cron_matches_utc_hour(cron_key, utc_hour):
    return int(utc_hour) in _cron_hours(cron_key)


def _parse_utc_day(ts):
    if not ts or not isinstance(ts, str):
        return None
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).date()


def _load_schedule_state(reg, slug, cfg, pace_cfg, now=None):
    """Return (pace_state, YouTube history entries, now in UTC) for one app."""
    state_rel = cfg.get("state_dir") or f"state/{slug}"
    state_dir = (reg["dir"] / state_rel).resolve()
    history = load_json(state_dir / "history.json", [])
    if not isinstance(history, list):
        history = []
    pace_raw = load_json(state_dir / "pace.json", {})
    if not isinstance(pace_raw, dict):
        pace_raw = {}

    now_utc = (now or datetime.now(timezone.utc))
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    else:
        now_utc = now_utc.astimezone(timezone.utc)
    pace_state = normalize_pace_state(pace_raw, pace_cfg, history=history, now=now_utc)
    youtube_posts = [h for h in history if isinstance(h, dict) and h.get("target") == "youtube"]
    return pace_state, youtube_posts, now_utc


def youtube_publish_times(history):
    times = [
        parse_iso_timestamp(h.get("published_at"))
        for h in history or []
        if isinstance(h, dict) and h.get("target") == "youtube"
    ]
    return [t for t in times if t is not None]


def _views_are_old(reg, slug, cfg, minutes, now=None):
    metrics = load_json(reg["dir"] / (cfg.get("state_dir") or f"state/{slug}") / "metrics.json", {}) or {}
    counted = parse_iso_timestamp(metrics.get("updated_at"))
    return counted is None or (now or datetime.now(timezone.utc)) - counted >= timedelta(minutes=minutes)


def _spread_posts_due(reg, slug, cfg, pace_cfg, now=None):
    """Return how many posts the next run should publish, catching up after late or skipped runs."""
    pace_state, youtube_posts, now_utc = _load_schedule_state(reg, slug, cfg, pace_cfg, now=now)
    if pace_state.get("paused"):
        return 0
    owed = posts_owed(pace_state["rate"], youtube_publish_times(youtube_posts), now_utc)
    return min(owed, pace_cfg["max_posts_per_run"])


def _select_due_slot_for_utc_hour(reg, slug, cfg, pace_cfg, utc_hour, now=None):
    """Return the earliest overdue active slot for today UTC, or None if caught up/paused."""
    slots = pace_cfg.get("slots") or {}
    if not slots:
        return None
    pace_state, youtube_posts, now_utc = _load_schedule_state(reg, slug, cfg, pace_cfg, now=now)
    if pace_state.get("paused"):
        return None
    today_utc = now_utc.date()

    if pace_cfg.get("enabled"):
        rate = int(pace_state.get("rate") or (pace_cfg.get("rates") or [1])[0])
    else:
        rate = int(pace_cfg.get("max_daily_youtube") or len(slots))

    active = [
        (k, info) for k, info in slots.items()
        if int(info.get("order", 999)) <= rate
    ]
    if not active:
        return None

    published_today = [
        h for h in youtube_posts
        if _parse_utc_day(h.get("published_at")) == today_utc
    ]
    if len(published_today) >= rate:
        return None

    target_hour = int(utc_hour)
    elapsed = []
    for k, info in active:
        hrs = _cron_hours(k)
        if not hrs:
            continue
        due_hrs = [h for h in hrs if h <= target_hour]
        if due_hrs:
            elapsed.append((min(due_hrs), int(info.get("order", 999)), k, info))
    if not elapsed:
        return None
    elapsed.sort(key=lambda item: (item[0], item[1], item[2]))

    has_lang_slots = any(bool(str(info.get("language") or "").strip()) for _, info in active)
    if has_lang_slots:
        published_by_lang = {}
        for h in published_today:
            lang = str(h.get("language") or "").strip().lower()
            published_by_lang[lang] = published_by_lang.get(lang, 0) + 1
        needed_by_lang = {}
        for _, _, k, info in elapsed:
            lang = str(info.get("language") or "").strip().lower()
            needed_by_lang[lang] = needed_by_lang.get(lang, 0) + 1
            if needed_by_lang[lang] > published_by_lang.get(lang, 0):
                return k
        return None

    if len(elapsed) > len(published_today):
        return elapsed[len(published_today)][2]
    return None


def resolve_matrix_for_schedule(
    registry_path, cron_expr=None, app_slug=None, utc_hour=None, catch_up=False, now=None, views_older_than=None
):
    """Build GitHub Actions matrix entries for apps matching a schedule cron, UTC hour, or manual app selection.

    With views_older_than (minutes), return only the apps whose YouTube counts are at least that old.
    """
    reg = load_registry(registry_path)
    entries = []
    for slug, cfg in list_registered_apps(registry_path, enabled_only=True):
        if app_slug and app_slug != "all" and slug != app_slug:
            continue
        if views_older_than is not None and not _views_are_old(reg, slug, cfg, views_older_than, now=now):
            continue
        pace_cfg = resolve_pace_config(cfg)
        slots = pace_cfg.get("slots") or {}
        matched_slot = ""
        count = 1
        if utc_hour is not None and catch_up and pace_cfg["spread"]:
            count = _spread_posts_due(reg, slug, cfg, pace_cfg, now=now)
            if count == 0:
                continue
        elif cron_expr:
            if cron_expr not in slots:
                continue
            matched_slot = cron_expr
        elif utc_hour is not None:
            if catch_up:
                due = _select_due_slot_for_utc_hour(reg, slug, cfg, pace_cfg, utc_hour, now=now)
                if not due:
                    continue
                matched_slot = due
            else:
                matched_keys = [
                    k for k in sorted(slots.keys(), key=lambda x: slots[x].get("order", 999))
                    if _cron_matches_utc_hour(k, utc_hour)
                ]
                if not matched_keys:
                    continue
                matched_slot = matched_keys[0]
        elif pace_cfg["spread"]:
            # A hand-started run also clears whatever is overdue, and always publishes at least one post.
            count = max(1, _spread_posts_due(reg, slug, cfg, pace_cfg, now=now))
        src_repo = cfg.get("source_repo") if isinstance(cfg.get("source_repo"), dict) else {}
        entries.append({
            "slug": slug,
            "environment": str(cfg.get("environment") or slug),
            "slot": matched_slot,
            "count": count,
            "source_repo": str(src_repo.get("repo") or ""),
            "source_ref": str(src_repo.get("ref") or "main"),
            "sparse_paths": "\n".join((src_repo.get("sparse_paths") or []) + (cfg.get("footage") or [])),
        })
    return entries


def lint_registry(registry_path, check_media=False, fetch_remote_queue=False, app_slug=None):
    reg = load_registry(registry_path)
    results = {}
    all_errors = []
    # A switched-off app may still be waiting for its channel; it is checked when linted by name or enabled.
    slugs = [app_slug] if app_slug else sorted(
        slug for slug, cfg in reg["apps"].items() if not isinstance(cfg, dict) or cfg.get("enabled", True)
    )
    for slug in slugs:
        if slug not in reg["apps"]:
            err = f"App '{slug}' not found in registry"
            results[slug] = [err]
            all_errors.append(f"[{slug}] {err}")
            continue
        pack = load_registered_pack(
            registry_path,
            slug,
            fetch_remote_queue=fetch_remote_queue,
            include_bot_posts=True,
            check_stores=False,
        )
        # Only verify media on disk if check_media=True and we actually have a local media root
        effective_check_media = check_media
        src_repo = pack["config"].get("source_repo")
        if check_media and isinstance(src_repo, dict) and pack["root"] == reg["dir"]:
            # Media lives in a remote source_repo that isn't checked out locally
            effective_check_media = False
        errs = lint_pack(pack, check_media=effective_check_media)
        results[slug] = errs
        for err in errs:
            all_errors.append(f"[{slug}] {err}")
    return results, all_errors
