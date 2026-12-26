import json
import math
import random
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parent.parent
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from engine.analytics import build_metrics_from_videos
from engine.config import lint_app_pack, load_app_pack, save_json
from engine.dashboard import collect_dashboard_data
from engine.learning import (
    append_decision,
    ingest_observations,
    rebuild_learning_state,
    resolve_learning_config,
    select_post_with_learning,
    update_learning_artifacts,
)
from engine.registry import resolve_matrix_for_schedule


def make_pack(root, slug="app-a", repeat_policy="never", learning_overrides=None, num_arms=4, posts_per_arm=25):
    mdir = root / "marketing"
    mdir.mkdir(parents=True, exist_ok=True)
    learning_cfg = {
        "policy": "thompson",
        "objective": "downloads",
        "proxy_objective": "retention_weighted_views",
        "arm_granularity": "auto",
        "checkpoints_hours": [48, 168],
        "mature_checkpoint": "7d",
        "cold_start_min_per_arm": 1,
        "exploration_floor": 0.05,
        "discount": 1.0,
        "reuse_cooldown_hours": 168,
    }
    if learning_overrides:
        learning_cfg.update(learning_overrides)

    config = {
        "slug": slug,
        "name": slug.title(),
        "media": {"github_release": "shorts-library", "asset_pattern": "{id}.mp4"},
        "cadence": {"max_daily_youtube": 3, "repeat_policy": repeat_policy},
        "learning": learning_cfg,
    }
    posts = []
    for a in range(num_arms):
        persona = f"arm-{a:02d}"
        for idx in range(posts_per_arm):
            posts.append({
                "id": f"{persona}-p{idx:03d}",
                "language": "en",
                "persona": persona,
                "title": f"Title {persona} #{idx}",
                "description": "Description.",
            })
    save_json(mdir / "config.json", config)
    save_json(mdir / "queue.json", {"posts": posts})
    save_json(mdir / "history.json", [])
    return load_app_pack(root)


class LearningAndBanditTests(unittest.TestCase):
    def test_json_only_onboarding_hourly_dispatcher_without_code_changes(self):
        with tempfile.TemporaryDirectory(prefix="oe-reg-hourly-") as tmp:
            reg_dir = Path(tmp)
            save_json(reg_dir / "queues" / "ceo-swing.json", {
                "posts": [{"id": "c1", "title": "Swing #Shorts", "description": "Play", "video": "clip.mp4"}]
            })
            reg_path = reg_dir / "apps.json"
            save_json(reg_path, {
                "schema_version": 1,
                "apps": {
                    "ceo-swing": {
                        "slug": "ceo-swing",
                        "name": "Skyline CEO",
                        "enabled": True,
                        "environment": "ceo-swing",
                        "queue": "queues/ceo-swing.json",
                        "cadence": {
                            "max_daily_youtube": 2,
                            "slots": [
                                {"cron": "17 15 * * *", "order": 1, "language": "en"},
                                {"cron": "17 20 * * *", "order": 2, "language": "en"},
                            ],
                        },
                    }
                },
            })
            m15 = resolve_matrix_for_schedule(reg_path, utc_hour=15)
            self.assertEqual([x["slug"] for x in m15], ["ceo-swing"])
            self.assertEqual(m15[0]["slot"], "17 15 * * *")
            self.assertEqual(resolve_matrix_for_schedule(reg_path, utc_hour=16), [])

    def test_no_cross_app_evidence_or_winner_leakage(self):
        with tempfile.TemporaryDirectory(prefix="oe-iso-") as tmp:
            root = Path(tmp)
            pack_a = make_pack(root / "app-a", slug="app-a", num_arms=2, posts_per_arm=3)
            pack_b = make_pack(root / "app-b", slug="app-b", num_arms=2, posts_per_arm=3)
            now = datetime(2026, 6, 15, tzinfo=timezone.utc)
            old_ts = (now - timedelta(days=10)).isoformat()

            pack_a["history"].append({"post_id": "arm-00-p000", "target": "youtube", "video_id": "va1", "published_at": old_ts})
            metrics_a = {
                "videos": {
                    "va1": {
                        "post_id": "arm-00-p000",
                        "persona": "arm-00",
                        "language": "en",
                        "published_at": old_ts,
                        "views": 25000,
                        "likes": 900,
                        "comments": 50,
                        "avg_view_pct": 120.0,
                    }
                }
            }
            _, state_a = update_learning_artifacts(pack_a, metrics_a, now=now)
            _, state_b = update_learning_artifacts(pack_b, {"videos": {}}, now=now)

            self.assertEqual(state_a["arms"]["en:arm-00"]["n"], 1)
            self.assertGreater(state_a["arms"]["en:arm-00"]["expected_reward"], 1000)
            self.assertEqual(state_b["arms"]["en:arm-00"]["n"], 0)
            self.assertEqual(state_b["eligible_publication_count"], 0)

    def test_unknown_vs_zero_and_missing_pending_do_not_alter_posterior(self):
        with tempfile.TemporaryDirectory(prefix="oe-unknown-") as tmp:
            root = Path(tmp)
            pack = make_pack(root, num_arms=3, posts_per_arm=5)
            self.assertEqual(lint_app_pack(root, check_media=False), [])
            now = datetime(2026, 6, 15, tzinfo=timezone.utc)
            pending_ts = (now - timedelta(hours=60)).isoformat()   # >= 48h diagnostic, < 168h mature!
            mature_ts = (now - timedelta(days=10)).isoformat()     # >= 168h mature

            # 1. No installs.json -> attributed_installs MUST be None (unknown), NEVER 0
            api_videos = [
                {
                    "id": "v_pos",
                    "snippet": {"tags": ["organic-id:arm-00-p000"], "publishedAt": mature_ts},
                    "statistics": {"viewCount": "8000", "likeCount": "100", "commentCount": "5"},
                    "status": {"privacyStatus": "public", "uploadStatus": "processed"},
                },
                {
                    "id": "v_zero_1",
                    "snippet": {"tags": ["organic-id:arm-01-p000"], "publishedAt": mature_ts},
                    "statistics": {"viewCount": "0", "likeCount": "0", "commentCount": "0"},
                    "status": {"privacyStatus": "public", "uploadStatus": "processed"},
                },
                {
                    "id": "v_zero_2",
                    "snippet": {"tags": ["organic-id:arm-01-p001"], "publishedAt": mature_ts},
                    "statistics": {"viewCount": "0", "likeCount": "0", "commentCount": "0"},
                    "status": {"privacyStatus": "public", "uploadStatus": "processed"},
                },
                {
                    "id": "v_pending",
                    "snippet": {"tags": ["organic-id:arm-02-p000"], "publishedAt": pending_ts},
                    "statistics": {"viewCount": "99999", "likeCount": "999", "commentCount": "99"},
                    "status": {"privacyStatus": "public", "uploadStatus": "processed"},
                },
            ]
            pack["history"] = [
                {"post_id": "arm-00-p000", "target": "youtube", "video_id": "v_pos", "published_at": mature_ts},
                {"post_id": "arm-01-p000", "target": "youtube", "video_id": "v_zero_1", "published_at": mature_ts},
                {"post_id": "arm-01-p001", "target": "youtube", "video_id": "v_zero_2", "published_at": mature_ts},
                {"post_id": "arm-02-p000", "target": "youtube", "video_id": "v_pending", "published_at": pending_ts},
                {"post_id": "arm-02-p001", "target": "youtube", "video_id": "v_missing", "published_at": mature_ts},
            ]
            metrics = build_metrics_from_videos(pack, api_videos, now=now)
            self.assertIsNone(metrics["videos"]["v_pos"]["attributed_installs"])
            self.assertEqual(metrics["videos"]["v_pos"]["attribution_status"], "unknown")
            self.assertIsNone(metrics["installs_total"])

            obs, state = update_learning_artifacts(pack, metrics, now=now)
            self.assertTrue(state["using_proxy"])
            self.assertEqual(state["configured_objective"], "downloads")
            self.assertEqual(state["active_objective"], "views")
            self.assertEqual(state["model_type"], "log_nig")

            # Pending (60h) captured at 48h diagnostic ONLY; missing recorded as missing; NEITHER updates arm-02 posterior!
            self.assertEqual(obs["entries"]["yt:v_pending@48h"]["measurement_status"], "diagnostic")
            self.assertNotIn("yt:v_pending@7d", obs["entries"])
            self.assertEqual(obs["entries"]["yt:v_missing@7d"]["measurement_status"], "missing")
            self.assertEqual(state["arms"]["en:arm-02"]["n"], 0)

            # Mature positive arm beats untried prior; repeated mature zeros drop below untried prior
            self.assertGreater(
                state["arms"]["en:arm-00"]["expected_reward"],
                state["arms"]["en:arm-02"]["expected_reward"],
            )
            self.assertLess(
                state["arms"]["en:arm-01"]["expected_reward"],
                state["arms"]["en:arm-02"]["expected_reward"],
            )

    def test_idempotency_replays_corrections_and_restart_preservation(self):
        with tempfile.TemporaryDirectory(prefix="oe-idemp-") as tmp:
            root = Path(tmp)
            pack = make_pack(root, num_arms=2, posts_per_arm=3)
            now = datetime(2026, 6, 15, tzinfo=timezone.utc)
            old_ts = (now - timedelta(days=10)).isoformat()
            pack["history"] = [{"post_id": "arm-00-p000", "target": "youtube", "video_id": "v1", "published_at": old_ts}]
            metrics = {
                "videos": {
                    "v1": {"post_id": "arm-00-p000", "persona": "arm-00", "language": "en", "published_at": old_ts, "views": 1000}
                }
            }
            # Ingest the same observation 5 times
            for _ in range(5):
                _, state = update_learning_artifacts(pack, metrics, now=now)
            self.assertEqual(state["arms"]["en:arm-00"]["n"], 1)
            self.assertEqual(state["arms"]["en:arm-00"]["effective_n"], 1.0)

            # Correct observation views from 1000 -> 2000: count must stay n=1 (no double-counting!)
            metrics["videos"]["v1"]["views"] = 2000
            _, corrected = update_learning_artifacts(pack, metrics, now=now)
            self.assertEqual(corrected["arms"]["en:arm-00"]["n"], 1)
            self.assertGreater(corrected["arms"]["en:arm-00"]["expected_reward"], state["arms"]["en:arm-00"]["expected_reward"])

            # Simulate worker restart by reloading pack fresh from disk
            reloaded = load_app_pack(root)
            self.assertEqual(reloaded["learning"]["arms"]["en:arm-00"], corrected["arms"]["en:arm-00"])

    def test_100_unseen_assets_and_seeded_thompson_beats_random(self):
        # 1. With 100 unseen arms, cold-start/Thompson gives every arm nonzero opportunity
        with tempfile.TemporaryDirectory(prefix="oe-100-") as tmp:
            pack = make_pack(Path(tmp), num_arms=100, posts_per_arm=1, learning_overrides={"cold_start_min_per_arm": 1})
            lcfg = resolve_learning_config(pack["config"])
            state = rebuild_learning_state(pack, {}, lcfg)
            rng = random.Random(42)
            seen_first_picks = set()
            for _ in range(300):
                post, _, _ = select_post_with_learning(pack["queue"], [], state, lcfg, rng=rng)
                seen_first_picks.add(post["persona"])
            self.assertGreater(len(seen_first_picks), 80)

        # 2. Seeded simulation: log_nig proxy with heavily overdispersed rewards (Thompson vs Random)
        def run_sim(policy, seed, true_means, use_downloads=False):
            with tempfile.TemporaryDirectory(prefix=f"oe-sim-{policy}-") as tmp:
                overrides = {
                    "policy": policy,
                    "cold_start_min_per_arm": 1,
                    "exploration_floor": 0.05,
                    "discount": 1.0,
                    "min_objective_observations": 4 if use_downloads else 999,
                }
                pack = make_pack(Path(tmp), num_arms=len(true_means), posts_per_arm=60, learning_overrides=overrides)
                lcfg = resolve_learning_config(pack["config"])
                rng = random.Random(seed)
                base_time = datetime(2026, 1, 1, tzinfo=timezone.utc)
                obs_store = {"schema_version": 1, "entries": {}}
                metrics = {"videos": {}}
                pack["installs"] = {"utm_campaigns": {}} if use_downloads else {}
                total_reward = 0.0
                arm_picks = {f"en:arm-{i:02d}": 0 for i in range(len(true_means))}

                for step in range(45):
                    now_step = base_time + timedelta(days=step * 8)
                    state = rebuild_learning_state(pack, obs_store, lcfg, now=now_step)
                    post, _, dec = select_post_with_learning(
                        pack["queue"], pack["history"], state, lcfg, now=now_step, rng=rng
                    )
                    arm_idx = int(post["persona"].split("-")[1])
                    arm_key = f"en:{post['persona']}"
                    arm_picks[arm_key] += 1

                    # Draw realistic reward (lognormal overdispersed views OR Poisson downloads)
                    if use_downloads:
                        lam = true_means[arm_idx]
                        # Simple Poisson draw via Knuth algorithm
                        L = math.exp(-lam)
                        k, p = 0, 1.0
                        while p > L:
                            k += 1
                            p *= rng.random()
                        reward = max(0, k - 1)
                        pack["installs"]["utm_campaigns"][post["id"]] = reward
                        views = reward * 20
                    else:
                        reward = max(1.0, rng.lognormvariate(math.log(true_means[arm_idx]), 0.6))
                        views = int(reward)

                    total_reward += reward
                    vid = f"v_{step}"
                    pub_ts = now_step.isoformat()
                    pack["history"].append({"post_id": post["id"], "target": "youtube", "video_id": vid, "published_at": pub_ts})
                    metrics["videos"][vid] = {
                        "post_id": post["id"],
                        "persona": post["persona"],
                        "language": "en",
                        "published_at": pub_ts,
                        "views": views,
                    }
                    # Mature after 8 days
                    obs_store = ingest_observations(pack, metrics, lcfg, existing_observations=obs_store, now=now_step + timedelta(days=8))
                    append_decision(pack, dec)

                final_state = rebuild_learning_state(pack, obs_store, lcfg, now=base_time + timedelta(days=400))
                return total_reward / 45.0, arm_picks, final_state

        # Proxy (log_nig) simulation: arm 2 is a 15x breakout winner
        th_proxy, th_picks, th_state = run_sim("thompson", seed=7, true_means=[80, 120, 2500, 100], use_downloads=False)
        rd_proxy, _, _ = run_sim("random", seed=7, true_means=[80, 120, 2500, 100], use_downloads=False)
        self.assertEqual(th_state["model_type"], "log_nig")
        self.assertTrue(th_state["using_proxy"])
        self.assertGreater(th_proxy, rd_proxy * 1.4)
        self.assertGreater(th_picks["en:arm-02"], th_picks["en:arm-00"] * 2)

        # Downloads (gamma_poisson) simulation: arm 1 drives 8 downloads/post vs 0.5
        th_dl, dl_picks, dl_state = run_sim("thompson", seed=11, true_means=[0.5, 8.0, 1.0, 0.5], use_downloads=True)
        rd_dl, _, _ = run_sim("random", seed=11, true_means=[0.5, 8.0, 1.0, 0.5], use_downloads=True)
        self.assertEqual(dl_state["model_type"], "gamma_poisson")
        self.assertFalse(dl_state["using_proxy"])
        self.assertEqual(dl_state["active_objective"], "downloads")
        self.assertGreater(th_dl, rd_dl * 1.4)
        self.assertGreater(dl_picks["en:arm-01"], dl_picks["en:arm-00"] * 2)

    def test_recycle_asset_arms_respect_reuse_cooldown_and_dashboard_surfaces_learning(self):
        with tempfile.TemporaryDirectory(prefix="oe-cooldown-") as tmp:
            root = Path(tmp)
            pack = make_pack(
                root,
                repeat_policy="recycle",
                num_arms=2,
                posts_per_arm=1,
                learning_overrides={"reuse_cooldown_hours": 168},
            )
            lcfg = resolve_learning_config(pack["config"])
            self.assertEqual(lcfg["effective_granularity"], "asset")
            now = datetime(2026, 6, 15, tzinfo=timezone.utc)
            pack["history"] = [
                {"post_id": "arm-00-p000", "target": "youtube", "video_id": "v1", "published_at": (now - timedelta(hours=24)).isoformat()}
            ]
            state = rebuild_learning_state(pack, {}, lcfg, now=now)
            # arm-00-p000 is within 168h cooldown -> MUST pick arm-01-p000
            post, _, _ = select_post_with_learning(
                pack["queue"], pack["history"], state, lcfg, repeat_policy="recycle", now=now, rng=random.Random(1)
            )
            self.assertEqual(post["id"], "arm-01-p000")

            # Dashboard surfaces learning telemetry cleanly
            dash = collect_dashboard_data([root], now=now)
            app_snap = dash["apps"][0]
            self.assertEqual(app_snap["learning"]["policy"], "thompson")
            self.assertEqual(app_snap["learning"]["configured_objective"], "downloads")
            self.assertTrue(app_snap["learning"]["using_proxy"])
            self.assertEqual(len(app_snap["learning"]["arms"]), 2)


if __name__ == "__main__":
    unittest.main()
