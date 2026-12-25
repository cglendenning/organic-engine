import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from engine.config import save_json

DEFAULT_FLEET_RELEASE_TAG = "fleet-state"
DEFAULT_FLEET_ASSET_NAME = "fleet-status.json"
VALID_PEER_POLICIES = frozenset({"pause", "warn", "ignore"})
UNHEALTHY_STATUSES = frozenset({"paused", "critical", "suspended"})


def default_fleet_state():
    return {
        "schema_version": 1,
        "updated_at": None,
        "pause_all": False,
        "pause_reason": None,
        "pause_source": None,
        "channels": {},
    }


def _normalize_fleet_state(raw):
    state = default_fleet_state()
    if isinstance(raw, dict):
        state["updated_at"] = raw.get("updated_at")
        state["pause_all"] = bool(raw.get("pause_all", False))
        state["pause_reason"] = raw.get("pause_reason")
        state["pause_source"] = raw.get("pause_source")
        channels = raw.get("channels")
        if isinstance(channels, dict):
            state["channels"] = dict(channels)
    return state


def _fleet_env():
    env = dict(os.environ)
    fleet_token = env.get("ORGANIC_FLEET_TOKEN")
    if fleet_token:
        env["GH_TOKEN"] = fleet_token
    return env


def resolve_fleet_config(config, local_path=None):
    raw_fleet = config.get("fleet") if isinstance(config, dict) and isinstance(config.get("fleet"), dict) else {}
    env_path = os.environ.get("ORGANIC_FLEET_STATE_PATH")
    effective_local = local_path or env_path or raw_fleet.get("local_path")
    repo = raw_fleet.get("repo") or os.environ.get("ORGANIC_FLEET_REPO")
    release_tag = raw_fleet.get("release_tag") or os.environ.get("ORGANIC_FLEET_RELEASE_TAG") or DEFAULT_FLEET_RELEASE_TAG
    asset_name = raw_fleet.get("asset_name") or DEFAULT_FLEET_ASSET_NAME
    on_peer_incident = str(raw_fleet.get("on_peer_incident") or "pause").strip().lower()
    if on_peer_incident not in VALID_PEER_POLICIES:
        on_peer_incident = "pause"

    enabled = raw_fleet.get("enabled")
    if enabled is None:
        enabled = bool(effective_local or repo)

    return {
        "enabled": bool(enabled),
        "local_path": str(effective_local) if effective_local else None,
        "repo": str(repo).strip() if isinstance(repo, str) and repo.strip() else None,
        "release_tag": str(release_tag).strip(),
        "asset_name": str(asset_name).strip(),
        "on_peer_incident": on_peer_incident,
    }


def load_fleet_state(fleet_cfg, runner=subprocess.run):
    if not fleet_cfg or not fleet_cfg.get("enabled"):
        return None

    local_path = fleet_cfg.get("local_path")
    if local_path:
        target = Path(local_path)
        if not target.is_file():
            return default_fleet_state()
        raw = target.read_text(encoding="utf-8").strip()
        return _normalize_fleet_state(json.loads(raw) if raw else {})

    repo = fleet_cfg.get("repo")
    if not repo:
        return None

    tag = fleet_cfg["release_tag"]
    asset = fleet_cfg["asset_name"]
    with tempfile.TemporaryDirectory(prefix="organic-fleet-dl-") as tmp:
        cmd = [
            "gh", "release", "download", tag,
            "--repo", repo,
            "--pattern", asset,
            "--dir", tmp,
            "--clobber",
        ]
        result = runner(cmd, env=_fleet_env(), capture_output=True, text=True, check=False, timeout=60)
        downloaded = Path(tmp) / asset
        if result.returncode != 0 or not downloaded.is_file():
            return default_fleet_state()
        raw = downloaded.read_text(encoding="utf-8").strip()
        return _normalize_fleet_state(json.loads(raw) if raw else {})


def save_fleet_state(state, fleet_cfg, runner=subprocess.run, now=None):
    if not fleet_cfg or not fleet_cfg.get("enabled"):
        return state
    now_dt = now or datetime.now(timezone.utc)
    normalized = _normalize_fleet_state(state)
    normalized["updated_at"] = now_dt.isoformat()

    local_path = fleet_cfg.get("local_path")
    if local_path:
        save_json(local_path, normalized)
        return normalized

    repo = fleet_cfg.get("repo")
    if not repo:
        return normalized

    tag = fleet_cfg["release_tag"]
    asset = fleet_cfg["asset_name"]
    env = _fleet_env()
    with tempfile.TemporaryDirectory(prefix="organic-fleet-ul-") as tmp:
        file_path = Path(tmp) / asset
        save_json(file_path, normalized)
        upload = runner(
            ["gh", "release", "upload", tag, str(file_path), "--repo", repo, "--clobber"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        if upload.returncode != 0:
            # Release may not exist yet; create it and attach the initial fleet state.
            runner(
                [
                    "gh", "release", "create", tag, str(file_path),
                    "--repo", repo,
                    "--title", "Organic Engine Fleet State",
                    "--notes", "Automated cross-channel health and incident status.",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
                timeout=60,
            )
    return normalized


def report_channel_status(
    fleet_state,
    slug,
    channel_id=None,
    status="healthy",
    rate=None,
    paused=None,
    incident=None,
    trigger_fleet_pause=False,
    now=None,
):
    now_dt = now or datetime.now(timezone.utc)
    state = _normalize_fleet_state(fleet_state)
    channels = dict(state["channels"])
    existing = dict(channels.get(slug) or {})
    existing.update({
        "slug": slug,
        "channel_id": channel_id or existing.get("channel_id"),
        "status": status,
        "rate": rate if rate is not None else existing.get("rate"),
        "paused": paused,
        "last_checked_at": now_dt.isoformat(),
    })
    if incident is not None:
        existing["last_incident"] = incident
    elif status == "healthy":
        existing.setdefault("last_incident", None)
    channels[slug] = existing
    state["channels"] = channels

    if trigger_fleet_pause:
        state["pause_all"] = True
        state["pause_source"] = slug
        reason = None
        if isinstance(incident, dict):
            reason = incident.get("reason")
        state["pause_reason"] = reason or paused or f"Critical incident on {slug}"
    state["updated_at"] = now_dt.isoformat()
    return state


def check_fleet_health(fleet_state, current_slug, on_peer_incident="pause"):
    if not fleet_state:
        return {"blocked": False, "warnings": [], "blocking_reasons": [], "unhealthy_peers": []}

    state = _normalize_fleet_state(fleet_state)
    policy = str(on_peer_incident or "pause").strip().lower()
    if policy == "ignore":
        return {"blocked": False, "warnings": [], "blocking_reasons": [], "unhealthy_peers": []}

    warnings = []
    blocking_reasons = []
    unhealthy_peers = []

    if state.get("pause_all"):
        source = state.get("pause_source") or "fleet"
        reason = state.get("pause_reason") or "fleet-wide pause active"
        msg = f"Fleet-wide pause active (triggered by {source}): {reason}"
        if policy == "pause":
            blocking_reasons.append(msg)
        else:
            warnings.append(msg)

    for slug, info in sorted(state.get("channels", {}).items()):
        if slug == current_slug or not isinstance(info, dict):
            continue
        ch_status = str(info.get("status") or "healthy").lower()
        ch_paused = info.get("paused")
        incident = info.get("last_incident") if isinstance(info.get("last_incident"), dict) else None
        if ch_status in UNHEALTHY_STATUSES or ch_paused:
            unhealthy_peers.append(slug)
            detail = ch_paused or (incident.get("reason") if incident else ch_status)
            msg = f"Peer channel '{slug}' is {ch_status}: {detail}"
            severity = str(incident.get("severity") if incident else "critical").lower()
            if policy == "pause" and (severity == "critical" or ch_status in UNHEALTHY_STATUSES):
                blocking_reasons.append(msg)
            else:
                warnings.append(msg)
        elif ch_status == "degraded":
            unhealthy_peers.append(slug)
            detail = incident.get("reason") if incident else "stepped back"
            warnings.append(f"Peer channel '{slug}' is degraded: {detail}")

    return {
        "blocked": len(blocking_reasons) > 0,
        "warnings": warnings,
        "blocking_reasons": blocking_reasons,
        "unhealthy_peers": unhealthy_peers,
    }


def clear_fleet_pause(fleet_state, slug=None, clear_all=False, now=None):
    now_dt = now or datetime.now(timezone.utc)
    state = _normalize_fleet_state(fleet_state)
    channels = {k: dict(v) for k, v in state["channels"].items() if isinstance(v, dict)}
    if clear_all:
        state["pause_all"] = False
        state["pause_reason"] = None
        state["pause_source"] = None
        for info in channels.values():
            if info.get("status") in UNHEALTHY_STATUSES:
                info["status"] = "healthy"
            info["paused"] = None
    elif slug:
        if state.get("pause_source") == slug:
            state["pause_all"] = False
            state["pause_reason"] = None
            state["pause_source"] = None
        if slug in channels:
            channels[slug]["status"] = "healthy"
            channels[slug]["paused"] = None
    state["channels"] = channels
    state["updated_at"] = now_dt.isoformat()
    return state


def format_fleet_summary(fleet_state):
    state = _normalize_fleet_state(fleet_state)
    lines = [
        f"Fleet pause_all: {'YES (' + str(state.get('pause_reason') or '') + ')' if state.get('pause_all') else 'no'}",
        "",
        "| App | Channel ID | Status | Pace | Paused | Last Incident | Checked |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for slug, info in sorted(state.get("channels", {}).items()):
        if not isinstance(info, dict):
            continue
        inc = info.get("last_incident")
        inc_text = inc.get("reason", "-") if isinstance(inc, dict) else "-"
        lines.append(
            f"| {slug} | {info.get('channel_id') or '-'} | {info.get('status') or 'unknown'} | "
            f"{info.get('rate') if info.get('rate') is not None else '-'} | "
            f"{info.get('paused') or '-'} | {inc_text} | {info.get('last_checked_at') or '-'} |"
        )
    return "\n".join(lines)
