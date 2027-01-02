import argparse
import json
import os
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from engine.analytics import (
    _is_video_settled,
    _post_persona,
    _video_weighted_score,
    count_remaining_stock,
    score_post,
    select_next_post,
)
from engine.bot_history import clips_recorded_since
from engine.config import lint_app_pack, lint_pack, load_app_pack, load_json
from engine.fleet import check_fleet_health, default_fleet_state, load_fleet_state, resolve_fleet_config
from engine.learning import next_score_at, rebuild_learning_state, resolve_learning_config
from engine.pace import normalize_pace_state, resolve_pace_config
from engine.publish import count_posts_today, daily_cap_for, resolve_expected_channel_id
from engine.registry import (
    DEFAULT_REGISTRY_FILE,
    list_registered_apps,
    load_registered_pack,
    load_registry,
    youtube_publish_times,
)
from engine.volume import diagnose_app, diagnose_fleet


def _parse_app_spec(spec):
    raw = str(spec).strip()
    if "::" in raw:
        root_str, mdir = raw.split("::", 1)
        return Path(root_str).expanduser().resolve(), mdir.strip() or "marketing"
    return Path(raw).expanduser().resolve(), "marketing"


def _detect_legacy_marketing(root, marketing_dir="marketing"):
    mdir = (Path(root) / marketing_dir).resolve()
    clips_file = mdir / "clips.json"
    if clips_file.is_file():
        clips_data = load_json(clips_file, {})
        clips = clips_data.get("clips") if isinstance(clips_data, dict) else []
        return {
            "detected": True,
            "clips_count": len(clips) if isinstance(clips, list) else 0,
            "note": "Legacy custom marketing/clips.json detected; not yet migrated to organic-engine contract.",
        }
    return {"detected": False}


def collect_app_snapshot(app_root, marketing_dir="marketing", now=None):
    now_dt = now or datetime.now(timezone.utc)
    root = Path(app_root).expanduser().resolve()
    pack = load_app_pack(root, marketing_dir=marketing_dir)
    paths = pack["paths"]
    has_config = paths["config"].is_file()
    has_queue = paths["queue"].is_file()

    if not has_config or not has_queue:
        legacy = _detect_legacy_marketing(root, marketing_dir=marketing_dir)
        status = "legacy" if legacy["detected"] else "unconfigured"
        return {
            "slug": root.name,
            "name": root.name.replace("-", " ").title(),
            "app_root": str(root),
            "marketing_dir": marketing_dir,
            "status": status,
            "migrated": False,
            "legacy": legacy,
            "lint": {
                "ok": False,
                "error_count": 0 if legacy["detected"] else 1,
                "errors": [] if legacy["detected"] else ["Missing marketing/config.json or marketing/queue.json"],
            },
            "safety": {},
            "pace": {},
            "stock": {"total": 0, "published": 0, "remaining_total": 0, "by_language": {}, "runway_days": 0},
            "performance": {"views": 0, "likes": 0, "comments": 0, "engagement_rate": 0.0, "videos_tracked": 0},
            "personas": [],
            "top_posts": [],
            "recent_posts": [],
            "incidents": [],
            "next_post": None,
        }

    lint_errors = lint_app_pack(root, check_media=True, marketing_dir=marketing_dir)
    return collect_pack_snapshot(pack, lint_errors, root, marketing_dir=marketing_dir, now=now_dt)

def collect_pack_snapshot(pack, lint_errors, label_root, marketing_dir="marketing", now=None):
    now_dt = now or datetime.now(timezone.utc)
    config = pack["config"]
    queue = pack["queue"]
    history = pack["history"]
    metrics = pack.get("metrics") or {}
    slug = config.get("slug") or Path(label_root).name
    name = config.get("name") or slug
    pace_cfg = resolve_pace_config(config)
    pace_state = normalize_pace_state(pack.get("pace"), pace_cfg, history=history, now=now_dt)
    cadence = config.get("cadence") or {}
    root = Path(label_root)

    posts = queue.get("posts", []) if isinstance(queue, dict) else []
    post_by_id = {p["id"]: p for p in posts if isinstance(p, dict) and p.get("id")}
    videos = metrics.get("videos") if isinstance(metrics, dict) and isinstance(metrics.get("videos"), dict) else {}

    total_views = 0
    total_likes = 0
    total_comments = 0
    total_subs = 0
    raw_installs_total = metrics.get("installs_total") if isinstance(metrics, dict) else None
    total_installs = int(raw_installs_total) if raw_installs_total is not None else None
    retention_pcts = []
    post_perf = {}
    persona_perf = {}
    settled_count = 0

    for vid, info in videos.items():
        if not isinstance(info, dict):
            continue
        views = int(info.get("views", 0) or 0)
        likes = int(info.get("likes", 0) or 0)
        comments = int(info.get("comments", 0) or 0)
        subs = int(info.get("subscribers_gained", 0) or 0)
        installs = int(info.get("attributed_installs", 0) or 0)
        avg_pct = info.get("avg_view_pct")
        total_views += views
        total_likes += likes
        total_comments += comments
        total_subs += subs
        if isinstance(avg_pct, (int, float)) and avg_pct > 0:
            retention_pcts.append(float(avg_pct))

        settled = _is_video_settled(info, now_dt, pace_cfg["settling_days"])
        if settled:
            settled_count += 1
        weighted = _video_weighted_score(
            views, likes, comments,
            avg_view_pct=avg_pct,
            subscribers_gained=subs,
            attributed_installs=installs,
        )
        pid = info.get("post_id") or vid
        p_obj = post_by_id.get(pid, {})
        persona = info.get("persona") or _post_persona(p_obj) or "default"
        lang = info.get("language") or p_obj.get("language") or "-"

        entry = post_perf.setdefault(pid, {
            "post_id": pid,
            "title": p_obj.get("title") or pid,
            "persona": persona,
            "language": lang,
            "views": 0,
            "likes": 0,
            "comments": 0,
            "subscribers_gained": 0,
            "attributed_installs": 0,
            "avg_pcts": [],
            "videos": 0,
            "settled_scores": [],
            "video_ids": [],
        })
        entry["views"] += views
        entry["likes"] += likes
        entry["comments"] += comments
        entry["subscribers_gained"] += subs
        entry["attributed_installs"] += installs
        if isinstance(avg_pct, (int, float)) and avg_pct > 0:
            entry["avg_pcts"].append(float(avg_pct))
        entry["videos"] += 1
        entry["video_ids"].append(vid)
        if settled:
            entry["settled_scores"].append(weighted)

        pg = persona_perf.setdefault((lang, persona), {
            "language": lang,
            "persona": persona,
            "views": 0,
            "likes": 0,
            "comments": 0,
            "subscribers_gained": 0,
            "attributed_installs": 0,
            "avg_pcts": [],
            "videos": 0,
            "settled_scores": [],
        })
        pg["views"] += views
        pg["likes"] += likes
        pg["comments"] += comments
        pg["subscribers_gained"] += subs
        pg["attributed_installs"] += installs
        if isinstance(avg_pct, (int, float)) and avg_pct > 0:
            pg["avg_pcts"].append(float(avg_pct))
        pg["videos"] += 1
        if settled:
            pg["settled_scores"].append(weighted)

    used_ids = {e.get("post_id") for e in history if isinstance(e, dict) and e.get("post_id")}
    persona_rows = []
    all_groups = sorted({
        (p.get("language") or "-", _post_persona(p) or "default")
        for p in posts if isinstance(p, dict)
    } | set(persona_perf.keys()))
    for lang, persona in all_groups:
        members = {
            p["id"] for p in posts
            if isinstance(p, dict)
            and (p.get("language") or "-") == lang
            and (_post_persona(p) or "default") == persona
        }
        perf = persona_perf.get((lang, persona), {})
        scores = perf.get("settled_scores") or []
        views = perf.get("views", 0)
        likes = perf.get("likes", 0)
        comments = perf.get("comments", 0)
        pcts = perf.get("avg_pcts") or []
        persona_rows.append({
            "language": lang,
            "persona": persona,
            "total_in_queue": len(members),
            "clips_left": len(members - used_ids),
            "videos": perf.get("videos", 0),
            "views": views,
            "likes": likes,
            "comments": comments,
            "subscribers_gained": perf.get("subscribers_gained", 0),
            "attributed_installs": perf.get("attributed_installs", 0),
            "avg_view_pct": round(sum(pcts) / len(pcts), 1) if pcts else None,
            "engagement_rate": round((likes + comments) / views, 4) if views > 0 else 0.0,
            "settled_score": round(sum(scores) / len(scores), 1) if scores else None,
        })
    persona_rows.sort(key=lambda r: (-(r["settled_score"] or -1), -r["views"], r["persona"]))

    top_posts = []
    for pid, perf in post_perf.items():
        p_obj = post_by_id.get(pid, {"id": pid, "persona": perf["persona"]})
        scores = perf["settled_scores"]
        views = perf["views"]
        likes = perf["likes"]
        comments = perf["comments"]
        pcts = perf["avg_pcts"]
        last_vid = perf["video_ids"][-1] if perf["video_ids"] else None
        top_posts.append({
            "post_id": pid,
            "title": perf["title"],
            "persona": perf["persona"],
            "language": perf["language"],
            "views": views,
            "likes": likes,
            "comments": comments,
            "subscribers_gained": perf["subscribers_gained"],
            "attributed_installs": perf["attributed_installs"],
            "avg_view_pct": round(sum(pcts) / len(pcts), 1) if pcts else None,
            "engagement_rate": round((likes + comments) / views, 4) if views > 0 else 0.0,
            "settled_score": round(sum(scores) / len(scores), 1) if scores else None,
            "score_multiplier": score_post(p_obj, metrics, now=now_dt, settling_days=pace_cfg["settling_days"]),
            "url": f"https://youtube.com/shorts/{last_vid}" if last_vid else None,
            "studio_url": f"https://studio.youtube.com/video/{last_vid}/edit" if last_vid else None,
        })
    top_posts.sort(key=lambda r: (-(r["settled_score"] or -1), -r["views"]))

    remaining_by_lang = count_remaining_stock(queue, history)
    remaining_total = sum(remaining_by_lang.values()) if isinstance(remaining_by_lang, dict) else int(remaining_by_lang)
    current_rate = max(1, int(pace_state["rate"]))
    runway_days = round(remaining_total / current_rate, 1) if remaining_total > 0 else 0.0

    next_post_obj = None
    try:
        np_item, np_cycle = select_next_post(
            queue, history, metrics=metrics,
            repeat_policy=pace_cfg["repeat_policy"],
            max_cycles=pace_cfg["max_cycles"],
            now=now_dt,
            settling_days=pace_cfg["settling_days"],
        )
        if np_item:
            next_post_obj = {
                "id": np_item["id"],
                "title": np_item.get("title"),
                "persona": _post_persona(np_item),
                "language": np_item.get("language"),
                "cycle": np_cycle,
            }
    except SystemExit:
        next_post_obj = None

    recent_posts = []
    for entry in reversed(history[-15:]):
        if not isinstance(entry, dict):
            continue
        vid = entry.get("video_id")
        vinfo = videos.get(vid, {}) if vid else {}
        p_obj = post_by_id.get(entry.get("post_id"), {})
        recent_posts.append({
            "slug": slug,
            "app_name": name,
            "post_id": entry.get("post_id"),
            "title": p_obj.get("title") or entry.get("post_id"),
            "persona": entry.get("persona") or _post_persona(p_obj),
            "language": entry.get("language") or p_obj.get("language"),
            "target": entry.get("target"),
            "url": entry.get("url"),
            "studio_url": f"https://studio.youtube.com/video/{vid}/edit" if vid and entry.get("target") == "youtube" else None,
            "published_at": entry.get("published_at"),
            "views": vinfo.get("views"),
            "likes": vinfo.get("likes"),
            "avg_view_pct": vinfo.get("avg_view_pct"),
        })

    yt_cfg = config.get("youtube") if isinstance(config.get("youtube"), dict) else {}
    try:
        expected_ch = resolve_expected_channel_id(pack)
    except Exception:
        expected_ch = yt_cfg.get("channel_id")

    store_hold = pack.get("store_hold")
    low_stock = (not store_hold) and pace_cfg["repeat_policy"] == "never" and remaining_total <= pace_cfg["low_stock_warning"]
    incidents = list(pace_state.get("events") or [])

    if pace_state.get("paused"):
        status = "paused"
        status_reason = f"Posting paused: {pace_state['paused']}"
    elif lint_errors:
        status = "lint_error"
        status_reason = f"Setup error: {lint_errors[0]}"
    elif store_hold:
        status = "waiting"
        status_reason = f"{store_hold['clips_ready']} clips ready • {store_hold['reason']}"
    else:
        reasons = []
        if pace_cfg["enabled"] and pace_state["ceiling"] < pace_cfg["rates"][-1]:
            reasons.append(f"Pace capped at {pace_state['ceiling']}/day (below {pace_cfg['rates'][-1]}/day) after an incident")
        if low_stock:
            if remaining_total == 0:
                reasons.append("Out of clips — nothing ready to post")
            else:
                clip_word = "clip" if remaining_total == 1 else "clips"
                reasons.append(f"Low stock: {remaining_total} {clip_word} left")
        if reasons:
            status = "warning"
            status_reason = " • ".join(reasons)
        else:
            status = "healthy"
            status_reason = None

    media_mode = "mixed"
    kinds = set()
    for p in posts:
        if isinstance(p, dict):
            if p.get("segments"):
                kinds.add("rendered")
            elif p.get("video"):
                kinds.add("local_video")
            else:
                kinds.add("github_release")
    if len(kinds) == 1:
        media_mode = next(iter(kinds))

    learning_cfg = resolve_learning_config(config)
    learning_state = pack.get("learning")
    if not isinstance(learning_state, dict) or not learning_state.get("arms"):
        learning_state = rebuild_learning_state(pack, pack.get("observations"), learning_cfg, now=now_dt)
    learning_arms = []
    for arm_id, ainfo in sorted((learning_state.get("arms") or {}).items()):
        if not isinstance(ainfo, dict):
            continue
        learning_arms.append({
            "app_name": name,
            "slug": slug,
            "arm_id": arm_id,
            "n": ainfo.get("n", 0),
            # Before its first score an arm holds only the starting guess, the same for all of them.
            "expected_reward": ainfo.get("expected_reward") if ainfo.get("n") else None,
            "uncertainty": ainfo.get("uncertainty") if ainfo.get("n") else None,
            "recent_reward": ainfo.get("recent_reward"),
            "older_reward": ainfo.get("older_reward"),
        })
    learning_arms.sort(key=lambda r: (-(r["n"] > 0), -(r["expected_reward"] or 0), r["arm_id"]))

    publish_times = youtube_publish_times(history)
    volume = diagnose_app(
        dict(config, slug=slug, name=name),
        queue,
        history,
        [{"published_dt": t} for t in publish_times],
        publish_times,
        pace_state,
        pace_cfg,
        lint_errors,
        now_dt,
        metrics=metrics,
        clips_recorded=clips_recorded_since(pack, now_dt - timedelta(hours=24)),
        store_hold=store_hold,
    )
    score_due = next_score_at(publish_times, learning_cfg, now_dt)

    return {
        "slug": slug,
        "name": name,
        "app_root": str(root),
        "marketing_dir": marketing_dir,
        "status": status,
        "status_reason": status_reason,
        "store_hold": store_hold,
        "volume": volume,
        "migrated": True,
        "media_mode": media_mode,
        "lint": {
            "ok": len(lint_errors) == 0,
            "error_count": len(lint_errors),
            "errors": lint_errors,
        },
        "learning": {
            "policy": learning_cfg["policy"],
            "policy_version": learning_state.get("policy_version") or learning_cfg["policy_version"],
            "configured_objective": learning_state.get("configured_objective") or learning_cfg["objective"],
            "active_objective": learning_state.get("active_objective") or learning_cfg["proxy_objective"],
            "using_proxy": bool(learning_state.get("using_proxy", True)),
            "attribution_level": learning_state.get("attribution_level") or "none",
            "model_type": learning_state.get("model_type") or "log_nig",
            "arm_granularity": learning_state.get("arm_granularity") or learning_cfg["effective_granularity"],
            "eligible_publication_count": learning_state.get("eligible_publication_count", 0),
            "score_after_hours": learning_cfg["mature_hours"],
            "next_score_at": score_due.isoformat() if score_due else None,
            "data_completeness": learning_state.get("data_completeness", 0.0),
            "decisions_logged": len(pack.get("decisions") or []),
            "arms": learning_arms,
        },
        "safety": {
            "channel_id_configured": bool(expected_ch),
            "channel_id": expected_ch,
            "repeat_policy": pace_cfg["repeat_policy"],
            "made_for_kids": bool(yt_cfg.get("made_for_kids", False)),
            "settling_days": pace_cfg["settling_days"],
            "id_tag_prefix": yt_cfg.get("id_tag_prefix") or "organic-id:",
            "long_uploads": pace_state.get("long_uploads"),
            "fleet_enabled": bool(resolve_fleet_config(config).get("enabled")),
        },
        "pace": {
            "adaptive": pace_cfg["enabled"],
            "rate": pace_state["rate"],
            "ceiling": pace_state["ceiling"],
            "rates": pace_cfg["rates"],
            "paused": pace_state.get("paused"),
            "since": pace_state.get("since"),
            "youtube_today": count_posts_today(history, "youtube", now=now_dt),
            "youtube_daily_cap": daily_cap_for(cadence, "youtube", pace_state=pace_state),
        },
        "stock": {
            "total": len(posts),
            "published": len(history),
            "remaining_total": remaining_total,
            "held_for_store": store_hold["clips_ready"] if store_hold else 0,
            "by_language": remaining_by_lang,
            "runway_days": runway_days,
            "low_stock": low_stock,
        },
        "performance": {
            "views": total_views,
            # Views from before the channel's download link was counted could not lead to a counted click.
            "views_since_counting": max(0, total_views - int(yt_cfg.get("views_before_counting", 0))),
            "likes": total_likes,
            "comments": total_comments,
            "subscribers_gained": total_subs,
            "installs_total": total_installs,
            "avg_view_pct": round(sum(retention_pcts) / len(retention_pcts), 1) if retention_pcts else None,
            "retention_available": bool(metrics.get("retention_available")) if isinstance(metrics, dict) else False,
            "engagement_rate": round((total_likes + total_comments) / total_views, 4) if total_views > 0 else 0.0,
            "videos_tracked": len(videos),
            "settled_videos": settled_count,
            "metrics_updated_at": metrics.get("updated_at"),
        },
        "personas": persona_rows,
        "top_posts": top_posts[:12],
        "recent_posts": recent_posts,
        "incidents": incidents[-10:],
        "next_post": next_post_obj,
    }


def collect_apps_in_setup(registry_path):
    """Registered apps that are switched off, with the one thing each still needs before it can post."""
    waiting = []
    for slug, cfg in list_registered_apps(registry_path, enabled_only=False):
        if cfg.get("enabled", True):
            continue
        pack = load_registered_pack(registry_path, slug, fetch_remote_queue=False, include_bot_posts=True)
        has_channel = bool((cfg.get("youtube") or {}).get("channel_id"))
        waiting.append({
            "slug": slug,
            "name": cfg.get("name") or slug,
            "needs": "Its YouTube channel is connected. Not switched on yet." if has_channel else "Waiting for its YouTube channel.",
            "clips_ready": sum(count_remaining_stock(pack["queue"], pack["history"]).values()),
        })
    return waiting


def collect_dashboard_data(app_specs=(), fleet_state_path=None, registry_path=None, now=None):
    now_dt = now or datetime.now(timezone.utc)
    apps = []
    resolved_fleet_path = fleet_state_path

    if registry_path and Path(registry_path).is_file():
        reg = load_registry(registry_path)
        if not resolved_fleet_path and isinstance(reg.get("fleet"), dict):
            fp = reg["fleet"].get("local_path")
            if isinstance(fp, str) and fp.strip():
                cand = Path(fp.strip())
                resolved_fleet_path = str(cand if cand.is_absolute() else (reg["dir"] / cand).resolve())
        for slug, _ in list_registered_apps(registry_path, enabled_only=True):
            pack = load_registered_pack(registry_path, slug, fetch_remote_queue=False, include_bot_posts=True)
            lint_target = load_registered_pack(
                registry_path, slug, fetch_remote_queue=False, include_bot_posts=True, check_stores=False
            )
            check_media = pack["root"] != pack["registry_dir"] or not pack["config"].get("source_repo")
            errs = lint_pack(lint_target, check_media=check_media)
            apps.append(collect_pack_snapshot(pack, errs, pack["root"], marketing_dir=str(pack["state_dir"]), now=now_dt))
    else:
        for spec in app_specs:
            root, mdir = _parse_app_spec(spec)
            apps.append(collect_app_snapshot(root, marketing_dir=mdir, now=now_dt))

    fleet_state = None
    if resolved_fleet_path:
        fleet_cfg = resolve_fleet_config({}, local_path=resolved_fleet_path)
        fleet_state = load_fleet_state(fleet_cfg)
    else:
        fleet_state = default_fleet_state()

    fleet_alerts = []
    if fleet_state:
        health = check_fleet_health(fleet_state, current_slug="__dashboard__", on_peer_incident="pause")
        fleet_alerts = health["blocking_reasons"] + health["warnings"]

    total_views = sum(a["performance"]["views"] for a in apps)
    total_likes = sum(a["performance"]["likes"] for a in apps)
    total_comments = sum(a["performance"]["comments"] for a in apps)
    total_published = sum(a["stock"]["published"] for a in apps)
    total_remaining = sum(a["stock"]["remaining_total"] for a in apps)

    combined_recent = []
    combined_top = []
    for a in apps:
        combined_recent.extend(a["recent_posts"])
        for tp in a["top_posts"]:
            item = dict(tp)
            item["slug"] = a["slug"]
            item["app_name"] = a["name"]
            combined_top.append(item)

    combined_recent.sort(key=lambda r: str(r.get("published_at") or ""), reverse=True)
    combined_top.sort(key=lambda r: (-(r["settled_score"] or -1), -r["views"]))

    return {
        "generated_at": now_dt.isoformat(),
        "summary": {
            "total_apps": len(apps),
            "healthy_apps": sum(1 for a in apps if a["status"] == "healthy"),
            "attention_apps": sum(1 for a in apps if a["status"] in ("paused", "lint_error", "warning")),
            "legacy_apps": sum(1 for a in apps if a["status"] == "legacy"),
            "total_views": total_views,
            "total_likes": total_likes,
            "total_comments": total_comments,
            "engagement_rate": round((total_likes + total_comments) / total_views, 4) if total_views > 0 else 0.0,
            "total_published": total_published,
            "total_remaining": total_remaining,
        },
        "apps_in_setup": collect_apps_in_setup(registry_path) if registry_path and Path(registry_path).is_file() else [],
        "volume": diagnose_fleet([a["volume"] for a in apps if a.get("volume")], fleet_state),
        "fleet": {
            "state": fleet_state,
            "alerts": fleet_alerts,
        },
        "apps": apps,
        "top_posts": combined_top[:15],
        "recent_posts": combined_recent[:25],
    }


DASHBOARD_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Organic Engine Monitor</title>
  <style>
    :root {
      --bg: #0b1020;
      --panel: #131a2e;
      --panel-2: #19233d;
      --border: #263354;
      --text: #eef2ff;
      --muted: #9aa7c7;
      --accent: #4fd1c5;
      --amber: #f6ad55;
      --red: #fc8181;
      --green: #68d391;
      --purple: #b794f4;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
    }
    header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 18px 24px;
      background: var(--panel);
      border-bottom: 1px solid var(--border);
      position: sticky;
      top: 0;
      z-index: 10;
    }
    header h1 { margin: 0; font-size: 20px; letter-spacing: 0.3px; }
    header .sub { color: var(--muted); font-size: 13px; }
    .controls { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
    button {
      background: var(--panel-2);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 14px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
    }
    button:hover { border-color: var(--accent); color: var(--accent); }
    button.active { background: var(--accent); color: #08101c; border-color: var(--accent); }
    main { max-width: 1280px; margin: 0 auto; padding: 20px 24px 48px; }
    .alert-banner {
      background: rgba(252, 129, 129, 0.14);
      border: 1px solid var(--red);
      color: #ffd6d6;
      padding: 12px 16px;
      border-radius: 10px;
      margin-bottom: 18px;
      font-size: 14px;
    }
    .constraint { background: var(--panel); border: 2px solid var(--amber); border-radius: 12px; padding: 20px; margin-bottom: 22px; }
    .constraint.clear { border-color: var(--green); }
    .constraint .question { color: var(--muted); font-size: 13px; }
    .constraint h2 { margin: 4px 0 8px; font-size: 24px; }
    .constraint .fix { margin-top: 12px; font-weight: 600; }
    .kpis {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
      gap: 14px;
      margin-bottom: 22px;
    }
    .kpi {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 14px 16px;
    }
    .kpi .label { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: 0.5px; }
    .kpi .val { font-size: 26px; font-weight: 700; margin-top: 4px; }
    .kpi .hint { font-size: 12px; color: var(--muted); margin-top: 2px; }
    .tabs { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 18px; }
    .grid-apps {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
      gap: 16px;
      margin-bottom: 24px;
    }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 18px;
    }
    .card-header { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; margin-bottom: 12px; }
    .card h2 { margin: 0; font-size: 17px; }
    .card h3 { margin: 0 0 12px; font-size: 15px; color: var(--accent); text-transform: uppercase; letter-spacing: 0.4px; }
    .pill {
      display: inline-block;
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.4px;
    }
    .pill.healthy { background: rgba(104, 211, 145, 0.16); color: var(--green); border: 1px solid rgba(104, 211, 145, 0.4); }
    .pill.waiting { background: rgba(79, 209, 197, 0.16); color: var(--accent); border: 1px solid rgba(79, 209, 197, 0.4); }
    .pill.warning { background: rgba(246, 173, 85, 0.16); color: var(--amber); border: 1px solid rgba(246, 173, 85, 0.4); }
    .pill.paused, .pill.lint_error { background: rgba(252, 129, 129, 0.16); color: var(--red); border: 1px solid rgba(252, 129, 129, 0.4); }
    .pill.legacy, .pill.unconfigured { background: rgba(183, 148, 244, 0.16); color: var(--purple); border: 1px solid rgba(183, 148, 244, 0.4); }
    .meta-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px 12px; font-size: 13px; margin: 10px 0 12px; }
    .meta-item span { color: var(--muted); display: block; font-size: 11px; }
    .checks { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
    .check-chip { font-size: 11px; padding: 3px 8px; border-radius: 6px; background: var(--panel-2); border: 1px solid var(--border); }
    .check-chip.ok { border-color: rgba(104, 211, 145, 0.5); color: var(--green); }
    .check-chip.warn { border-color: rgba(246, 173, 85, 0.5); color: var(--amber); }
    .check-chip.bad { border-color: rgba(252, 129, 129, 0.5); color: var(--red); }
    .bar-track { height: 7px; background: var(--panel-2); border-radius: 99px; overflow: hidden; margin-top: 4px; }
    .bar-fill { height: 100%; background: linear-gradient(90deg, var(--accent), var(--green)); border-radius: 99px; }
    .two-col { display: grid; grid-template-columns: repeat(auto-fit, minmax(460px, 1fr)); gap: 16px; margin-bottom: 24px; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); }
    th { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.4px; }
    a { color: var(--accent); text-decoration: none; }
    a:hover { text-decoration: underline; }
    .muted { color: var(--muted); }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }
    .error-list { margin: 8px 0 0; padding-left: 18px; color: var(--red); font-size: 12px; }
    @media (max-width: 600px) { .two-col { grid-template-columns: 1fr; } .grid-apps { grid-template-columns: 1fr; } }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>Organic Engine Monitor</h1>
      <div class="sub" id="updated-at">Loading status...</div>
    </div>
    <div class="controls">
      <button id="refresh-btn" onclick="refreshData()">Refresh Now</button>
    </div>
  </header>
  <main>
    <section id="volume-constraint"></section>
    <div id="fleet-alerts"></div>
    <section class="kpis" id="kpis"></section>
    <div class="tabs" id="app-tabs"></div>
    <section class="grid-apps" id="app-cards"></section>
    <section class="two-col">
      <div class="card">
        <h3>What's Working — Audience / Persona Performance</h3>
        <div id="persona-table"></div>
      </div>
      <div class="card">
        <h3>Top Hooks &amp; Posts</h3>
        <div id="top-posts-table"></div>
      </div>
    </section>
    <section class="card" style="margin-bottom:24px;">
      <h3>Self-Learning Bandit Posteriors (Objective / Proxy &amp; Uncertainty)</h3>
      <div id="learning-table"></div>
    </section>
    <section class="card">
      <h3>Recent Publishes</h3>
      <div id="recent-table"></div>
    </section>
  </main>

  <script>
    const STATIC_DATA = __INITIAL_DATA__;
    let currentData = STATIC_DATA;
    let selectedSlug = 'all';

    function esc(v) {
      return String(v == null ? '' : v)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }
    function fmtNum(n) { return Number(n || 0).toLocaleString(); }
    function fmtPct(r) { return ((Number(r || 0)) * 100).toFixed(1) + '%'; }
    function fmtDate(iso) {
      if (!iso) return '-';
      try { return new Date(iso).toLocaleString(); } catch { return iso; }
    }

    async function refreshData() {
      if (STATIC_DATA && location.protocol === 'file:') {
        render(STATIC_DATA);
        return;
      }
      try {
        const res = await fetch('/api/snapshot');
        currentData = await res.json();
        render(currentData);
      } catch (err) {
        if (currentData) render(currentData);
      }
    }

    function selectApp(slug) {
      selectedSlug = slug;
      if (currentData) render(currentData);
    }

    function render(data) {
      document.getElementById('updated-at').textContent =
        'Updated ' + fmtDate(data.generated_at) + ' • ' + data.summary.total_apps + ' app(s) monitored';

      const v = data.volume;
      document.getElementById('volume-constraint').innerHTML = v ? `<div class="constraint ${v.needs_you ? '' : 'clear'}">
        <div class="question">Can we do more volume? Now ${v.posts_per_day} posts a day, built for ${v.max_posts_per_day}.</div>
        <h2>${esc(v.title)}</h2>
        <div>${esc(v.apps.join(', '))}: ${esc(v.detail)}</div>
        <ul>${v.evidence.map(e => `<li>${esc(e.text)}${e.at ? ' ' + fmtDate(e.at) + '.' : ''}</li>`).join('')}</ul>
        <div class="fix">${v.needs_you ? 'Fix: ' : ''}${esc(v.fix)}</div>
      </div>` : '';

      const alertsEl = document.getElementById('fleet-alerts');
      const alerts = (data.fleet && data.fleet.alerts) || [];
      alertsEl.innerHTML = alerts.length
        ? '<div class="alert-banner"><strong>Fleet Alert:</strong> ' + alerts.map(esc).join(' | ') + '</div>'
        : '';

      const s = data.summary;
      document.getElementById('kpis').innerHTML = [
        { label: 'Monitored Apps', val: s.total_apps, hint: `${s.healthy_apps} healthy, ${s.attention_apps} need attention, ${s.legacy_apps} legacy` },
        { label: 'Total Views', val: fmtNum(s.total_views), hint: `${fmtNum(s.total_likes)} likes • ${fmtNum(s.total_comments)} comments` },
        { label: 'Engagement Rate', val: fmtPct(s.engagement_rate), hint: '(likes + comments) / views' },
        { label: 'Total Published', val: fmtNum(s.total_published), hint: `${fmtNum(s.total_remaining)} unposted clips left` },
      ].map(k => `<div class="kpi"><div class="label">${esc(k.label)}</div><div class="val">${esc(k.val)}</div><div class="hint">${esc(k.hint)}</div></div>`).join('');

      const tabsEl = document.getElementById('app-tabs');
      tabsEl.innerHTML = [`<button class="${selectedSlug === 'all' ? 'active' : ''}" onclick="selectApp('all')">All Apps</button>`]
        .concat(data.apps.map(a => `<button class="${selectedSlug === a.slug ? 'active' : ''}" onclick="selectApp('${esc(a.slug)}')">${esc(a.name)}</button>`))
        .join('');

      const visibleApps = selectedSlug === 'all' ? data.apps : data.apps.filter(a => a.slug === selectedSlug);
      document.getElementById('app-cards').innerHTML = visibleApps.map(renderAppCard).join('');

      const personas = visibleApps.flatMap(a => a.personas.map(p => ({ ...p, app_name: a.name })));
      renderPersonas(personas);

      const topPosts = selectedSlug === 'all'
        ? data.top_posts
        : visibleApps.flatMap(a => a.top_posts.map(p => ({ ...p, app_name: a.name })));
      renderTopPosts(topPosts);

      const recent = selectedSlug === 'all'
        ? data.recent_posts
        : visibleApps.flatMap(a => a.recent_posts);
      renderRecent(recent);

      const arms = visibleApps.flatMap(a => ((a.learning && a.learning.arms) || []).map(x => ({
        ...x,
        policy: a.learning.policy,
        active_objective: a.learning.active_objective,
        using_proxy: a.learning.using_proxy,
        model_type: a.learning.model_type,
      })));
      renderLearning(arms);
    }

    function renderAppCard(a) {
      if (!a.migrated) {
        const note = a.legacy && a.legacy.detected
          ? `${a.legacy.clips_count} clips found in legacy marketing/clips.json. Ready to migrate to organic-engine contract.`
          : 'No organic-engine marketing pack detected yet.';
        return `<div class="card">
          <div class="card-header">
            <div><h2>${esc(a.name)}</h2><div class="muted mono">${esc(a.app_root)}</div></div>
            <span class="pill ${esc(a.status)}">${esc(a.status)}</span>
          </div>
          <p class="muted">${esc(note)}</p>
        </div>`;
      }
      const stockPct = a.stock.total > 0 ? Math.round((a.stock.remaining_total / a.stock.total) * 100) : 0;
      const langSummary = Object.entries(a.stock.by_language || {}).map(([k, v]) => `${k}: ${v}`).join(', ');
      const chips = [
        { ok: a.lint.ok, cls: a.lint.ok ? 'ok' : 'bad', label: a.lint.ok ? 'Lint OK' : `${a.lint.error_count} Lint Errors` },
        { ok: a.safety.channel_id_configured, cls: a.safety.channel_id_configured ? 'ok' : 'warn', label: a.safety.channel_id_configured ? 'Channel ID Guard' : 'No Channel ID Set' },
        { ok: true, cls: a.safety.repeat_policy === 'never' ? 'ok' : 'warn', label: `Repeat: ${a.safety.repeat_policy}` },
        { ok: true, cls: a.pace.adaptive ? 'ok' : '', label: a.pace.adaptive ? `Adaptive ${a.pace.rate}/${a.pace.ceiling}/day` : `Fixed ${a.pace.youtube_daily_cap}/day` },
        { ok: true, cls: a.performance.retention_available ? 'ok' : '', label: a.performance.retention_available ? `Avg Retention: ${a.performance.avg_view_pct}%` : 'Retention API Ready' },
        { ok: true, cls: a.learning && a.learning.policy === 'thompson' ? 'ok' : '', label: a.learning ? `Policy: ${a.learning.policy} (${a.learning.using_proxy ? 'proxy: ' + a.learning.active_objective : a.learning.active_objective})` : 'Policy: legacy' },
        { ok: true, cls: a.safety.fleet_enabled ? 'ok' : '', label: a.safety.fleet_enabled ? 'Fleet Linked' : 'Fleet Off' },
      ];
      const lintHtml = a.lint.errors.length
        ? `<ul class="error-list">${a.lint.errors.slice(0, 5).map(e => `<li>${esc(e)}</li>`).join('')}</ul>` : '';
      const pauseHtml = a.pace.paused
        ? `<div class="alert-banner" style="margin:10px 0 0;padding:8px 10px;font-size:12px;">Paused: ${esc(a.pace.paused)}</div>`
        : (a.status_reason ? `<div class="muted" style="margin:6px 0 0;font-size:12px;">${esc(a.status_reason)}</div>` : '');
      return `<div class="card">
        <div class="card-header">
          <div>
            <h2>${esc(a.name)}</h2>
            <div class="muted mono">${esc(a.slug)} • ${esc(a.media_mode)}</div>
          </div>
          <span class="pill ${esc(a.status)}">${esc(a.status)}</span>
        </div>
        ${pauseHtml}
        <div class="meta-grid">
          <div class="meta-item"><span>Views / Likes</span><strong>${fmtNum(a.performance.views)}</strong> / ${fmtNum(a.performance.likes)}</div>
          <div class="meta-item"><span>Today (Pacific)</span><strong>${a.pace.youtube_today} / ${a.pace.youtube_daily_cap}</strong></div>
          <div class="meta-item"><span>Queue Runway</span><strong>${a.stock.runway_days}d</strong> (${a.stock.remaining_total}/${a.stock.total} left)</div>
          <div class="meta-item"><span>Stock by Language</span>${esc(langSummary || '-')}</div>
        </div>
        <div class="bar-track"><div class="bar-fill" style="width:${stockPct}%"></div></div>
        <div class="checks">${chips.map(c => `<span class="check-chip ${c.cls}">${esc(c.label)}</span>`).join('')}</div>
        ${a.next_post ? `<div class="muted" style="margin-top:10px;font-size:12px;">Next up: <strong style="color:var(--text)">${esc(a.next_post.id)}</strong> (${esc(a.next_post.persona || '-')})</div>` : ''}
        ${lintHtml}
      </div>`;
    }

    function renderPersonas(rows) {
      const el = document.getElementById('persona-table');
      if (!rows.length) { el.innerHTML = '<div class="muted">No audience data yet.</div>'; return; }
      const maxScore = Math.max(1, ...rows.map(r => r.settled_score || r.views || 0));
      el.innerHTML = `<table>
        <thead><tr><th>App</th><th>Lang</th><th>Persona</th><th>Views</th><th>Avg %</th><th>Settled</th><th>Left</th></tr></thead>
        <tbody>${rows.slice(0, 15).map(r => {
          const scoreVal = r.settled_score != null ? r.settled_score : r.views;
          const pct = Math.min(100, Math.round((scoreVal / maxScore) * 100));
          return `<tr>
            <td>${esc(r.app_name)}</td>
            <td class="mono">${esc(r.language)}</td>
            <td><strong>${esc(r.persona)}</strong><div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div></td>
            <td>${fmtNum(r.views)}</td>
            <td class="mono">${r.avg_view_pct != null ? r.avg_view_pct + '%' : '<span class="muted">-</span>'}</td>
            <td>${r.settled_score != null ? fmtNum(r.settled_score) : '<span class="muted">settling</span>'}</td>
            <td>${r.clips_left}</td>
          </tr>`;
        }).join('')}</tbody></table>`;
    }

    function renderTopPosts(rows) {
      const el = document.getElementById('top-posts-table');
      if (!rows.length) { el.innerHTML = '<div class="muted">No tracked YouTube metrics yet.</div>'; return; }
      el.innerHTML = `<table>
        <thead><tr><th>App</th><th>Hook / Title</th><th>Views</th><th>Avg %</th><th>Weight</th><th>Actions</th></tr></thead>
        <tbody>${rows.slice(0, 12).map(r => `<tr>
          <td>${esc(r.app_name || '')}</td>
          <td>${r.url ? `<a href="${esc(r.url)}" target="_blank">${esc(r.title)}</a>` : esc(r.title)}<div class="muted mono">${esc(r.post_id)} • ${esc(r.persona || '-')}${r.attributed_installs ? ' • ' + r.attributed_installs + ' installs' : ''}</div></td>
          <td>${fmtNum(r.views)}</td>
          <td class="mono">${r.avg_view_pct != null ? r.avg_view_pct + '%' : '<span class="muted">-</span>'}</td>
          <td class="mono">${r.score_multiplier}x</td>
          <td>${r.studio_url ? `<a href="${esc(r.studio_url)}" target="_blank" title="Attach Related Video in YouTube Studio">Studio</a>` : '-'}</td>
        </tr>`).join('')}</tbody></table>`;
    }

    function renderRecent(rows) {
      const el = document.getElementById('recent-table');
      if (!rows.length) { el.innerHTML = '<div class="muted">No published posts recorded yet.</div>'; return; }
      el.innerHTML = `<table>
        <thead><tr><th>Time</th><th>App</th><th>Target</th><th>Post</th><th>Views</th><th>Avg %</th><th>Links</th></tr></thead>
        <tbody>${rows.slice(0, 20).map(r => `<tr>
          <td class="muted">${esc(fmtDate(r.published_at))}</td>
          <td>${esc(r.app_name)}</td>
          <td class="mono">${esc(r.target)}</td>
          <td>${esc(r.title)}<div class="muted mono">${esc(r.post_id)}</div></td>
          <td>${r.views != null ? fmtNum(r.views) : '-'}</td>
          <td class="mono">${r.avg_view_pct != null ? r.avg_view_pct + '%' : '-'}</td>
          <td>${r.url ? `<a href="${esc(r.url)}" target="_blank">Short</a>` : '-'}${r.studio_url ? ` • <a href="${esc(r.studio_url)}" target="_blank">Studio</a>` : ''}</td>
        </tr>`).join('')}</tbody></table>`;
    }

    function renderLearning(rows) {
      const el = document.getElementById('learning-table');
      if (!rows.length) { el.innerHTML = '<div class="muted">No learning arms initialized yet.</div>'; return; }
      el.innerHTML = `<table>
        <thead><tr><th>App</th><th>Arm</th><th>Policy / Model</th><th>Active Objective</th><th>Mature N</th><th>Expected</th><th>Uncertainty</th><th>Recent vs Older</th></tr></thead>
        <tbody>${rows.slice(0, 24).map(r => `<tr>
          <td>${esc(r.app_name)}</td>
          <td class="mono"><strong>${esc(r.arm_id)}</strong></td>
          <td class="mono">${esc(r.policy)} / ${esc(r.model_type)}</td>
          <td class="mono">${esc(r.active_objective)}${r.using_proxy ? ' <span class="muted">(proxy)</span>' : ''}</td>
          <td>${r.n}</td>
          <td class="mono">${r.expected_reward != null ? fmtNum(Math.round(r.expected_reward * 10) / 10) : '-'}</td>
          <td class="mono">&plusmn;${r.uncertainty != null ? r.uncertainty : '-'}</td>
          <td class="mono">${r.recent_reward != null ? r.recent_reward : '-'} / ${r.older_reward != null ? r.older_reward : '-'}</td>
        </tr>`).join('')}</tbody></table>`;
    }

    if (currentData) { render(currentData); } else { refreshData(); }
  </script>
</body>
</html>
"""


def render_dashboard_html(initial_data=None):
    payload = json.dumps(initial_data) if initial_data is not None else "null"
    return DASHBOARD_HTML_TEMPLATE.replace("__INITIAL_DATA__", payload)


def handle_dashboard_route(path, app_specs=(), fleet_state_path=None, registry_path=None):
    parsed = urlparse(path)
    if parsed.path in ("/", "/index.html"):
        return 200, "text/html; charset=utf-8", render_dashboard_html().encode("utf-8")
    if parsed.path == "/api/snapshot":
        data = collect_dashboard_data(app_specs, fleet_state_path=fleet_state_path, registry_path=registry_path)
        return 200, "application/json; charset=utf-8", json.dumps(data, indent=2).encode("utf-8")
    if parsed.path == "/health":
        return 200, "application/json; charset=utf-8", b'{"ok": true}'
    return 404, "application/json; charset=utf-8", b'{"error": "not found"}'


def create_server(app_specs=(), host="127.0.0.1", port=8787, fleet_state_path=None, registry_path=None):
    specs = list(app_specs)

    class Handler(BaseHTTPRequestHandler):
        def _send_bytes(self, content, content_type, status=200):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            status, content_type, body = handle_dashboard_route(
                self.path, specs, fleet_state_path=fleet_state_path, registry_path=registry_path
            )
            self._send_bytes(body, content_type, status=status)

        def log_message(self, format, *args):
            return

    return ThreadingHTTPServer((host, port), Handler)


def _default_registry_path():
    repo_reg = Path(__file__).resolve().parent.parent / DEFAULT_REGISTRY_FILE
    if repo_reg.is_file():
        return str(repo_reg)
    cwd_reg = Path(DEFAULT_REGISTRY_FILE)
    if cwd_reg.is_file():
        return str(cwd_reg.resolve())
    return None


def main():
    parser = argparse.ArgumentParser(description="Organic Engine live monitoring web app")
    parser.add_argument("--registry", help="Path to centralized apps.json registry (auto-detected by default)")
    parser.add_argument("--apps", nargs="*", help="Standalone app repository paths (overrides --registry)")
    parser.add_argument("--fleet-state", help="Optional path to shared fleet-status.json")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--export", help="Write a self-contained static HTML dashboard snapshot and exit")
    parser.add_argument("--open", action="store_true", help="Open the dashboard in the default browser")
    args = parser.parse_args()

    specs = list(args.apps) if args.apps else []
    registry_path = None if specs else (args.registry or _default_registry_path())
    if args.export:
        data = collect_dashboard_data(specs, fleet_state_path=args.fleet_state, registry_path=registry_path)
        out = Path(args.export).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_dashboard_html(initial_data=data), encoding="utf-8")
        print(f"Exported Organic Engine Monitor snapshot to {out}")
        return

    server = create_server(specs, host=args.host, port=args.port, fleet_state_path=args.fleet_state, registry_path=registry_path)
    url = f"http://{args.host}:{server.server_address[1]}/"
    source_desc = f"registry {registry_path}" if registry_path else f"{len(specs)} app(s)"
    print(f"Organic Engine Monitor running at {url} ({source_desc})", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
