import math
import random
import uuid
from datetime import datetime, timedelta, timezone

from engine.analytics import balance_characters, correlate_installs
from engine.config import save_json
from engine.youtube import parse_iso_timestamp

POLICY_VERSION = "v1-thompson-2026-12"
VALID_LEARNING_POLICIES = frozenset({"legacy", "thompson", "random"})
VALID_ARM_GRANULARITIES = frozenset({"auto", "archetype", "asset"})
DEFAULT_CHECKPOINTS_HOURS = [48, 168]
DEFAULT_COLD_START_MIN = 1
DEFAULT_EXPLORATION_FLOOR = 0.10
DEFAULT_DISCOUNT = 0.95
DEFAULT_REUSE_COOLDOWN_HOURS = 168
DEFAULT_MIN_OBJECTIVE_OBS = 5

DEFAULT_NIG_PRIOR = {
    "mu0": 4.0,
    "kappa0": 1.0,
    "alpha0": 2.0,
    "beta0": 2.0,
}
DEFAULT_GAMMA_PRIOR = {
    "alpha0": 1.0,
    "beta0": 1.0,
}


def _checkpoint_label(hours):
    h = int(hours)
    if h >= 72 and h % 24 == 0:
        return f"{h // 24}d"
    return f"{h}h"


def resolve_learning_config(config):
    cfg = config if isinstance(config, dict) else {}
    cadence = cfg.get("cadence") if isinstance(cfg.get("cadence"), dict) else {}
    raw = cfg.get("learning") if isinstance(cfg.get("learning"), dict) else {}

    policy = str(raw.get("policy") or "legacy").strip().lower()
    if policy not in VALID_LEARNING_POLICIES:
        policy = "legacy"

    repeat_policy = str(cadence.get("repeat_policy") or "never").strip().lower()
    arm_granularity = str(raw.get("arm_granularity") or "auto").strip().lower()
    if arm_granularity not in VALID_ARM_GRANULARITIES:
        arm_granularity = "auto"
    effective_granularity = (
        ("asset" if repeat_policy == "recycle" else "archetype")
        if arm_granularity == "auto"
        else arm_granularity
    )

    raw_cps = raw.get("checkpoints_hours")
    if isinstance(raw_cps, list) and raw_cps:
        checkpoints_hours = sorted({max(1, int(h)) for h in raw_cps})
    else:
        checkpoints_hours = list(DEFAULT_CHECKPOINTS_HOURS)

    mature_cp = str(raw.get("mature_checkpoint") or _checkpoint_label(checkpoints_hours[-1])).strip()

    nig_raw = raw.get("nig_prior") if isinstance(raw.get("nig_prior"), dict) else {}
    nig_prior = {
        "mu0": float(nig_raw.get("mu0", DEFAULT_NIG_PRIOR["mu0"])),
        "kappa0": max(0.01, float(nig_raw.get("kappa0", DEFAULT_NIG_PRIOR["kappa0"]))),
        "alpha0": max(1.01, float(nig_raw.get("alpha0", DEFAULT_NIG_PRIOR["alpha0"]))),
        "beta0": max(0.01, float(nig_raw.get("beta0", DEFAULT_NIG_PRIOR["beta0"]))),
    }
    gamma_raw = raw.get("gamma_prior") if isinstance(raw.get("gamma_prior"), dict) else {}
    gamma_prior = {
        "alpha0": max(0.01, float(gamma_raw.get("alpha0", DEFAULT_GAMMA_PRIOR["alpha0"]))),
        "beta0": max(0.01, float(gamma_raw.get("beta0", DEFAULT_GAMMA_PRIOR["beta0"]))),
    }

    return {
        "policy": policy,
        "policy_version": f"{POLICY_VERSION}:{policy}",
        "objective": str(raw.get("objective") or "downloads").strip().lower(),
        "proxy_objective": str(raw.get("proxy_objective") or "retention_weighted_views").strip().lower(),
        "arm_granularity": arm_granularity,
        "effective_granularity": effective_granularity,
        "checkpoints_hours": checkpoints_hours,
        "mature_hours": next((h for h in checkpoints_hours if _checkpoint_label(h) == mature_cp), checkpoints_hours[-1]),
        "mature_checkpoint": mature_cp,
        "cold_start_min_per_arm": max(0, int(raw.get("cold_start_min_per_arm", DEFAULT_COLD_START_MIN))),
        "exploration_floor": max(0.0, min(1.0, float(raw.get("exploration_floor", DEFAULT_EXPLORATION_FLOOR)))),
        "discount": max(0.5, min(1.0, float(raw.get("discount", DEFAULT_DISCOUNT)))),
        "reuse_cooldown_hours": max(0, int(raw.get("reuse_cooldown_hours", DEFAULT_REUSE_COOLDOWN_HOURS))),
        "min_objective_observations": max(1, int(raw.get("min_objective_observations", DEFAULT_MIN_OBJECTIVE_OBS))),
        "nig_prior": nig_prior,
        "gamma_prior": gamma_prior,
    }


def arm_id_for_post(post, granularity="archetype"):
    if not isinstance(post, dict):
        return "unknown"
    if granularity == "asset":
        return str(post.get("id") or "unknown")
    persona = str(post.get("persona") or post.get("angle") or "default").strip()
    lang = post.get("language")
    if isinstance(lang, str) and lang.strip():
        return f"{lang.strip()}:{persona}"
    return persona


def compute_proxy_reward(video_info, proxy_objective="retention_weighted_views"):
    if not isinstance(video_info, dict):
        return None, None
    views = video_info.get("views")
    if views is None:
        return None, None
    views_f = max(0.0, float(views))
    avg_pct = video_info.get("avg_view_pct")
    if proxy_objective == "retention_weighted_views" and isinstance(avg_pct, (int, float)) and avg_pct > 0:
        factor = max(0.4, min(2.0, float(avg_pct) / 70.0))
        return round(views_f * factor, 4), "retention_weighted_views"
    return round(views_f, 4), "views"


def _extract_observed_post_installs(installs_data, post_id):
    """Return observed install count (int >= 0) ONLY if explicitly attributed to post_id; else None (unknown)."""
    if not isinstance(installs_data, dict) or not post_id:
        return None
    raw_utm = installs_data.get("utm_campaigns")
    if isinstance(raw_utm, dict) and post_id in raw_utm and raw_utm[post_id] is not None:
        try:
            return max(0, int(raw_utm[post_id]))
        except (TypeError, ValueError):
            return None
    raw_events = installs_data.get("events")
    if isinstance(raw_events, list):
        matched = False
        total = 0
        for ev in raw_events:
            if not isinstance(ev, dict):
                continue
            camp = ev.get("utm_campaign") or ev.get("post_id")
            if camp == post_id and ev.get("installs") is not None:
                try:
                    total += max(0, int(ev["installs"]))
                    matched = True
                except (TypeError, ValueError):
                    pass
        if matched:
            return total
    return None


def default_observations_store():
    return {
        "schema_version": 1,
        "updated_at": None,
        "entries": {},
    }


def ingest_observations(pack, metrics, learning_cfg, existing_observations=None, now=None):
    """Idempotently ingest 48h/7d checkpoint observations from metrics & installs.

    Never double-counts replays; distinguishes unknown (None) from observed zero (0).
    """
    now_dt = now or datetime.now(timezone.utc)
    store = default_observations_store()
    if isinstance(existing_observations, dict) and isinstance(existing_observations.get("entries"), dict):
        store["entries"] = {k: dict(v) for k, v in existing_observations["entries"].items() if isinstance(v, dict)}

    queue_posts = pack.get("queue", {}).get("posts", []) if isinstance(pack.get("queue"), dict) else []
    post_by_id = {p["id"]: p for p in queue_posts if isinstance(p, dict) and p.get("id")}
    videos = (metrics or {}).get("videos") if isinstance(metrics, dict) else {}
    if not isinstance(videos, dict):
        videos = {}
    installs_data = pack.get("installs") if isinstance(pack.get("installs"), dict) else {}
    granularity = learning_cfg["effective_granularity"]
    mature_cp = learning_cfg["mature_checkpoint"]

    # Collect publications from history + any reconciled videos in metrics
    pubs = {}
    for entry in pack.get("history") or []:
        if not isinstance(entry, dict) or entry.get("target") != "youtube":
            continue
        vid = entry.get("video_id")
        if not vid:
            continue
        pub_id = f"yt:{vid}"
        pubs[pub_id] = {
            "publication_id": pub_id,
            "video_id": vid,
            "post_id": entry.get("post_id"),
            "published_at": entry.get("published_at"),
        }
    for vid, vinfo in videos.items():
        if not isinstance(vinfo, dict):
            continue
        pub_id = f"yt:{vid}"
        if pub_id not in pubs:
            pubs[pub_id] = {
                "publication_id": pub_id,
                "video_id": vid,
                "post_id": vinfo.get("post_id"),
                "published_at": vinfo.get("published_at"),
            }
        elif not pubs[pub_id].get("published_at") and vinfo.get("published_at"):
            pubs[pub_id]["published_at"] = vinfo.get("published_at")

    for pub_id, pub in pubs.items():
        vid = pub["video_id"]
        vinfo = videos.get(vid)
        post_id = pub.get("post_id") or (vinfo.get("post_id") if isinstance(vinfo, dict) else None)
        post_obj = post_by_id.get(post_id) or {
            "id": post_id,
            "persona": vinfo.get("persona") if isinstance(vinfo, dict) else None,
            "language": vinfo.get("language") if isinstance(vinfo, dict) else None,
        }
        arm_id = arm_id_for_post(post_obj, granularity=granularity)

        pub_ts = (vinfo.get("published_at") if isinstance(vinfo, dict) else None) or pub.get("published_at")
        pub_dt = parse_iso_timestamp(pub_ts)
        if pub_dt is None:
            continue
        age_hours = (now_dt - pub_dt).total_seconds() / 3600.0

        for cp_hours in learning_cfg["checkpoints_hours"]:
            if age_hours < cp_hours:
                continue
            cp_label = _checkpoint_label(cp_hours)
            obs_key = f"{pub_id}@{cp_label}"
            prev = store["entries"].get(obs_key)

            if not isinstance(vinfo, dict) or vinfo.get("views") is None:
                if prev and prev.get("measurement_status") in ("mature", "diagnostic"):
                    # Keep previously captured valid observation rather than degrading to missing
                    continue
                store["entries"][obs_key] = {
                    "observation_key": obs_key,
                    "publication_id": pub_id,
                    "video_id": vid,
                    "post_id": post_id,
                    "arm_id": arm_id,
                    "checkpoint": cp_label,
                    "checkpoint_hours": cp_hours,
                    "published_at": pub_dt.isoformat(),
                    "first_observed_at": prev.get("first_observed_at") if prev else now_dt.isoformat(),
                    "last_observed_at": now_dt.isoformat(),
                    "age_hours": round(age_hours, 2),
                    "measurement_status": "missing",
                    "attribution_status": "unknown",
                    "attribution_level": "none",
                    "attributed_installs": None,
                    "reward_objective": None,
                    "reward_proxy": None,
                    "proxy_name": None,
                }
                continue

            proxy_val, proxy_name = compute_proxy_reward(vinfo, learning_cfg["proxy_objective"])
            obs_installs = _extract_observed_post_installs(installs_data, post_id)
            attr_status = "observed" if obs_installs is not None else "unknown"
            attr_level = "publication" if obs_installs is not None else "none"
            m_status = "mature" if cp_label == mature_cp else "diagnostic"

            new_entry = {
                "observation_key": obs_key,
                "publication_id": pub_id,
                "video_id": vid,
                "post_id": post_id,
                "arm_id": arm_id,
                "checkpoint": cp_label,
                "checkpoint_hours": cp_hours,
                "published_at": pub_dt.isoformat(),
                "first_observed_at": prev.get("first_observed_at") if prev else now_dt.isoformat(),
                "last_observed_at": now_dt.isoformat(),
                "age_hours": round(age_hours, 2),
                "views": int(vinfo.get("views", 0) or 0),
                "likes": int(vinfo.get("likes", 0) or 0),
                "comments": int(vinfo.get("comments", 0) or 0),
                "avg_view_duration_s": vinfo.get("avg_view_duration_s"),
                "avg_view_pct": vinfo.get("avg_view_pct"),
                "subscribers_gained": int(vinfo.get("subscribers_gained", 0) or 0),
                "attributed_installs": obs_installs,
                "attribution_status": attr_status,
                "attribution_level": attr_level,
                "reward_objective": float(obs_installs) if obs_installs is not None else None,
                "reward_proxy": proxy_val,
                "proxy_name": proxy_name,
                "measurement_status": m_status,
                "revisions": (prev.get("revisions", 0) + 1) if prev else 0,
            }
            # Preserve immutability if already captured with identical values
            if prev and (
                prev.get("views") == new_entry["views"]
                and prev.get("avg_view_pct") == new_entry["avg_view_pct"]
                and prev.get("attributed_installs") == new_entry["attributed_installs"]
                and prev.get("measurement_status") == new_entry["measurement_status"]
            ):
                continue
            store["entries"][obs_key] = new_entry

    store["updated_at"] = now_dt.isoformat()
    return store


def _compute_gamma_poisson_arm(rewards, prior, discount):
    a0 = prior["alpha0"]
    b0 = prior["beta0"]
    alpha = a0
    beta = b0
    for r in rewards:
        val = max(0.0, float(r))
        alpha = a0 + discount * (alpha - a0) + val
        beta = b0 + discount * (beta - b0) + 1.0
    expected = alpha / beta
    uncertainty = math.sqrt(alpha) / beta
    return {
        "n": len(rewards),
        "effective_n": round(beta - b0, 4),
        "expected_reward": round(expected, 4),
        "uncertainty": round(uncertainty, 4),
        "posterior": {"alpha": round(alpha, 6), "beta": round(beta, 6)},
    }


def _compute_log_nig_arm(rewards, prior, discount):
    mu0 = prior["mu0"]
    kappa0 = prior["kappa0"]
    alpha0 = prior["alpha0"]
    beta0 = prior["beta0"]

    n = len(rewards)
    if n == 0:
        expected = math.expm1(mu0)
        uncertainty = math.sqrt(beta0 / max(1e-6, (alpha0 - 1.0) * kappa0))
        return {
            "n": 0,
            "effective_n": 0.0,
            "expected_reward": round(expected, 4),
            "uncertainty": round(uncertainty, 4),
            "posterior": {
                "mu": round(mu0, 6),
                "kappa": round(kappa0, 6),
                "alpha": round(alpha0, 6),
                "beta": round(beta0, 6),
            },
        }

    ys = [math.log1p(max(0.0, float(r))) for r in rewards]
    # Oldest gets smallest weight discount^(n-1), newest gets weight 1.0
    weights = [discount ** (n - 1 - i) for i in range(n)]
    w_sum = sum(weights)
    mean_y = sum(w * y for w, y in zip(weights, ys)) / w_sum
    ss = sum(w * ((y - mean_y) ** 2) for w, y in zip(weights, ys))

    kappa_n = kappa0 + w_sum
    mu_n = (kappa0 * mu0 + w_sum * mean_y) / kappa_n
    alpha_n = alpha0 + 0.5 * w_sum
    beta_n = beta0 + 0.5 * ss + 0.5 * (kappa0 * w_sum / kappa_n) * ((mean_y - mu0) ** 2)

    expected = math.expm1(min(20.0, mu_n))
    uncertainty = math.sqrt(beta_n / max(1e-6, (alpha_n - 1.0) * kappa_n))
    return {
        "n": n,
        "effective_n": round(w_sum, 4),
        "expected_reward": round(expected, 4),
        "uncertainty": round(uncertainty, 4),
        "posterior": {
            "mu": round(mu_n, 6),
            "kappa": round(kappa_n, 6),
            "alpha": round(alpha_n, 6),
            "beta": round(beta_n, 6),
        },
    }


def next_score_at(publish_times, learning_cfg, now):
    """When the next posted clip is old enough to be scored, or None when none is waiting."""
    due = (t + timedelta(hours=learning_cfg["mature_hours"]) for t in publish_times)
    return min((t for t in due if t > now), default=None)


def rebuild_learning_state(pack, observations_store, learning_cfg, now=None):
    """Deterministically rebuild per-app posterior state from deduplicated mature observations."""
    now_dt = now or datetime.now(timezone.utc)
    slug = (pack.get("config") or {}).get("slug") or pack["root"].name
    granularity = learning_cfg["effective_granularity"]
    mature_cp = learning_cfg["mature_checkpoint"]

    entries = (observations_store or {}).get("entries") if isinstance(observations_store, dict) else {}
    if not isinstance(entries, dict):
        entries = {}

    mature_obs = [
        e for e in entries.values()
        if isinstance(e, dict)
        and e.get("checkpoint") == mature_cp
        and e.get("measurement_status") == "mature"
    ]
    mature_obs.sort(key=lambda e: str(e.get("published_at") or ""))

    mature_with_objective = [e for e in mature_obs if e.get("reward_objective") is not None]
    if len(mature_with_objective) >= learning_cfg["min_objective_observations"]:
        using_proxy = False
        active_objective = learning_cfg["objective"]
        model_type = "gamma_poisson"
        attribution_level = "publication"
        used_obs = mature_with_objective
    else:
        using_proxy = True
        has_retention = any(e.get("proxy_name") == "retention_weighted_views" for e in mature_obs)
        active_objective = "retention_weighted_views" if has_retention else "views"
        model_type = "log_nig"
        install_summary = correlate_installs(pack.get("installs"))
        attribution_level = "app_daily" if install_summary["daily_totals"] else "none"
        used_obs = [e for e in mature_obs if e.get("reward_proxy") is not None]

    # Collect every arm from the queue + any observed arm so all eligible arms have a weak prior
    all_arms = set()
    queue_posts = pack.get("queue", {}).get("posts", []) if isinstance(pack.get("queue"), dict) else []
    for p in queue_posts:
        if isinstance(p, dict) and p.get("id"):
            all_arms.add(arm_id_for_post(p, granularity=granularity))
    for obs in used_obs:
        if obs.get("arm_id"):
            all_arms.add(obs["arm_id"])

    rewards_by_arm = {arm: [] for arm in all_arms}
    for obs in used_obs:
        arm = obs.get("arm_id")
        if arm not in rewards_by_arm:
            continue
        val = obs["reward_objective"] if not using_proxy else obs["reward_proxy"]
        if val is not None:
            rewards_by_arm[arm].append(float(val))

    arms_state = {}
    for arm in sorted(all_arms):
        rewards = rewards_by_arm[arm]
        if model_type == "gamma_poisson":
            stats = _compute_gamma_poisson_arm(rewards, learning_cfg["gamma_prior"], learning_cfg["discount"])
        else:
            stats = _compute_log_nig_arm(rewards, learning_cfg["nig_prior"], learning_cfg["discount"])

        recent_reward = None
        older_reward = None
        if len(rewards) >= 2:
            mid = len(rewards) // 2
            older_reward = round(sum(rewards[:mid]) / max(1, mid), 2)
            recent_reward = round(sum(rewards[mid:]) / max(1, len(rewards) - mid), 2)
        elif len(rewards) == 1:
            recent_reward = round(rewards[0], 2)

        stats["recent_reward"] = recent_reward
        stats["older_reward"] = older_reward
        arms_state[arm] = stats

    total_pubs = sum(1 for e in (pack.get("history") or []) if isinstance(e, dict) and e.get("target") == "youtube")
    missing_obs = sum(1 for e in entries.values() if isinstance(e, dict) and e.get("measurement_status") == "missing")
    completeness = round(len(used_obs) / total_pubs, 4) if total_pubs > 0 else 0.0

    return {
        "schema_version": 1,
        "slug": slug,
        "updated_at": now_dt.isoformat(),
        "policy": learning_cfg["policy"],
        "policy_version": learning_cfg["policy_version"],
        "arm_granularity": granularity,
        "configured_objective": learning_cfg["objective"],
        "active_objective": active_objective,
        "using_proxy": using_proxy,
        "attribution_level": attribution_level,
        "model_type": model_type,
        "mature_checkpoint": mature_cp,
        "discount": learning_cfg["discount"],
        "eligible_publication_count": len(used_obs),
        "total_youtube_publications": total_pubs,
        "missing_observations": missing_obs,
        "data_completeness": min(1.0, completeness),
        "arms": arms_state,
    }


def _sample_arm(arm_stats, model_type, rng):
    post = arm_stats["posterior"]
    if model_type == "gamma_poisson":
        alpha = max(1e-6, float(post["alpha"]))
        beta = max(1e-6, float(post["beta"]))
        return rng.gammavariate(alpha, 1.0 / beta)
    # log_nig
    mu = float(post["mu"])
    kappa = max(1e-6, float(post["kappa"]))
    alpha = max(1e-6, float(post["alpha"]))
    beta = max(1e-6, float(post["beta"]))
    precision = rng.gammavariate(alpha, 1.0 / beta)
    sigma2 = 1.0 / max(1e-9, precision)
    sample_log = rng.gauss(mu, math.sqrt(sigma2 / kappa))
    return sample_log


def _filter_eligible_posts(queue, history, language=None, repeat_policy="never", max_cycles=None, cooldown_hours=0, now=None):
    now_dt = now or datetime.now(timezone.utc)
    posts = [p for p in (queue.get("posts") or []) if isinstance(p, dict) and p.get("id")]
    if language:
        posts = [p for p in posts if p.get("language") == language]
    if not posts:
        return [], {}

    posted_counts = {p["id"]: 0 for p in posts}
    last_posted_at = {}
    for entry in history or []:
        if not isinstance(entry, dict):
            continue
        pid = entry.get("post_id")
        if pid in posted_counts:
            posted_counts[pid] += 1
            ts = parse_iso_timestamp(entry.get("published_at"))
            if ts and (pid not in last_posted_at or ts > last_posted_at[pid]):
                last_posted_at[pid] = ts

    policy = str(repeat_policy or "never").strip().lower()
    if policy == "never":
        eligible = [p for p in posts if posted_counts[p["id"]] == 0]
        return balance_characters(eligible, posts, posted_counts), posted_counts

    eligible = []
    cooldown_delta = timedelta(hours=max(0, int(cooldown_hours)))
    for p in posts:
        pid = p["id"]
        if max_cycles is not None and posted_counts[pid] >= int(max_cycles):
            continue
        if cooldown_hours > 0 and pid in last_posted_at and (now_dt - last_posted_at[pid]) < cooldown_delta:
            continue
        eligible.append(p)
    return eligible, posted_counts


def select_post_with_learning(
    queue,
    history,
    learning_state,
    learning_cfg,
    *,
    requested_id=None,
    language=None,
    repeat_policy="never",
    max_cycles=None,
    now=None,
    rng=None,
):
    """Select next post using Thompson Sampling or Random policy, returning (post, cycle, decision_record)."""
    now_dt = now or datetime.now(timezone.utc)
    rand = rng or random.Random()
    posts = [p for p in (queue.get("posts") or []) if isinstance(p, dict) and p.get("id")]
    post_by_id = {p["id"]: p for p in posts}

    if requested_id:
        if requested_id not in post_by_id:
            raise SystemExit(f"Post id not found: {requested_id}")
        cnt = sum(1 for e in (history or []) if isinstance(e, dict) and e.get("post_id") == requested_id)
        chosen = post_by_id[requested_id]
        decision = {
            "decision_id": str(uuid.uuid4()),
            "decided_at": now_dt.isoformat(),
            "policy": learning_cfg["policy"],
            "policy_version": learning_cfg["policy_version"],
            "configured_objective": learning_cfg["objective"],
            "active_objective": learning_state.get("active_objective"),
            "using_proxy": learning_state.get("using_proxy", True),
            "model_type": learning_state.get("model_type"),
            "arm_granularity": learning_cfg["effective_granularity"],
            "candidate_arms": [arm_id_for_post(chosen, learning_cfg["effective_granularity"])],
            "sampled_scores": {},
            "chosen_arm": arm_id_for_post(chosen, learning_cfg["effective_granularity"]),
            "chosen_post_id": chosen["id"],
            "reason": "explicit_post_id",
        }
        return chosen, cnt, decision

    eligible, posted_counts = _filter_eligible_posts(
        queue,
        history,
        language=language,
        repeat_policy=repeat_policy,
        max_cycles=max_cycles,
        cooldown_hours=learning_cfg["reuse_cooldown_hours"],
        now=now_dt,
    )
    if not eligible:
        return None, 0, None

    granularity = learning_cfg["effective_granularity"]
    arms_map = {}
    for p in eligible:
        arm = arm_id_for_post(p, granularity=granularity)
        arms_map.setdefault(arm, []).append(p)

    candidate_arms = sorted(arms_map.keys())
    policy = learning_cfg["policy"]
    model_type = learning_state.get("model_type") or "log_nig"
    arm_states = learning_state.get("arms") or {}
    sampled_scores = {}

    if policy == "random":
        chosen_arm = rand.choice(candidate_arms)
        chosen_post = rand.choice(arms_map[chosen_arm])
        reason = "random_uniform"
    else:
        # Thompson Sampling with cold-start protection and exploration floor
        min_exp = learning_cfg["cold_start_min_per_arm"]
        # A result takes days to mature. Count posts still waiting for one, or a new arm would take every post until then.
        posted_by_arm = {}
        for p in posts:
            arm = arm_id_for_post(p, granularity=granularity)
            posted_by_arm[arm] = posted_by_arm.get(arm, 0) + posted_counts.get(p["id"], 0)
        underexposed = [
            arm for arm in candidate_arms
            if max(int((arm_states.get(arm) or {}).get("n", 0)), posted_by_arm[arm]) < min_exp
        ]
        if underexposed:
            chosen_arm = rand.choice(underexposed)
            reason = "cold_start_underexposed"
        elif learning_cfg["exploration_floor"] > 0 and rand.random() < learning_cfg["exploration_floor"]:
            chosen_arm = rand.choice(candidate_arms)
            reason = "exploration_floor"
        else:
            for arm in candidate_arms:
                st = arm_states.get(arm)
                if not st:
                    st = (
                        _compute_gamma_poisson_arm([], learning_cfg["gamma_prior"], learning_cfg["discount"])
                        if model_type == "gamma_poisson"
                        else _compute_log_nig_arm([], learning_cfg["nig_prior"], learning_cfg["discount"])
                    )
                sampled_scores[arm] = round(_sample_arm(st, model_type, rand), 6)
            chosen_arm = max(candidate_arms, key=lambda a: (sampled_scores[a], a))
            reason = "thompson_sample"

        # Within the chosen arm, prefer unposted posts first, then lowest posted count
        arm_posts = sorted(arms_map[chosen_arm], key=lambda p: (posted_counts[p["id"]], p["id"]))
        chosen_post = arm_posts[0]

    decision = {
        "decision_id": str(uuid.uuid4()),
        "decided_at": now_dt.isoformat(),
        "policy": policy,
        "policy_version": learning_cfg["policy_version"],
        "configured_objective": learning_cfg["objective"],
        "active_objective": learning_state.get("active_objective"),
        "using_proxy": learning_state.get("using_proxy", True),
        "model_type": model_type,
        "arm_granularity": granularity,
        "language": language,
        "candidate_arms": candidate_arms,
        "sampled_scores": sampled_scores,
        "chosen_arm": chosen_arm,
        "chosen_post_id": chosen_post["id"],
        "reason": reason,
    }
    return chosen_post, posted_counts[chosen_post["id"]], decision


def update_learning_artifacts(pack, metrics, now=None):
    """Ingest observations and rebuild + persist observations.json and learning.json for an app."""
    learning_cfg = resolve_learning_config(pack.get("config"))
    obs = ingest_observations(
        pack,
        metrics,
        learning_cfg,
        existing_observations=pack.get("observations"),
        now=now,
    )
    state = rebuild_learning_state(pack, obs, learning_cfg, now=now)
    pack["observations"] = obs
    pack["learning"] = state
    if "observations" in pack["paths"]:
        save_json(pack["paths"]["observations"], obs)
    if "learning" in pack["paths"]:
        save_json(pack["paths"]["learning"], state)
    return obs, state


def append_decision(pack, decision):
    if not decision:
        return
    decisions = pack.get("decisions")
    if not isinstance(decisions, list):
        decisions = []
    decisions.append(decision)
    pack["decisions"] = decisions
    if "decisions" in pack["paths"]:
        save_json(pack["paths"]["decisions"], decisions)
