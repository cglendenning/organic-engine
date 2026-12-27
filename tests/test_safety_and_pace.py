import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from PIL import Image

ENGINE_ROOT = Path(__file__).resolve().parent.parent
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from engine.analytics import (
    build_metrics_from_videos,
    correlate_installs,
    fetch_retention_safe,
    reconcile_posted_history,
    score_post,
    select_next_post,
    sync_youtube_metrics,
)
from engine.config import lint_app_pack, load_app_pack
from engine.dashboard import collect_dashboard_data, handle_dashboard_route, render_dashboard_html
from engine.fleet import (
    check_fleet_health,
    clear_fleet_pause,
    default_fleet_state,
    report_channel_status,
)
from engine.pace import (
    advance_pace,
    detect_reach_drop,
    detect_violations,
    init_pace_state,
    is_slot_due,
    resolve_pace_config,
    resume_pace,
    step_back,
)
from engine.publish import execute_publish, prepare_video
from engine.registry import lint_registry, load_registered_pack, resolve_matrix_for_schedule
from engine.render import build_overlay_png, _extract_brand
from engine.youtube import ChannelMismatchError, YouTubeError


class FakeYouTubeClient:
    def __init__(
        self,
        channel_id="UC_NEON_123",
        long_uploads="allowed",
        uploads=None,
        upload_privacy="public",
        fail_upload_reason=None,
        fail_api_reason=None,
    ):
        self.access_token = "fake-token"
        self.channel_id = channel_id
        self.long_uploads = long_uploads
        self.uploads = list(uploads or [])
        self.upload_privacy = upload_privacy
        self.fail_upload_reason = fail_upload_reason
        self.fail_api_reason = fail_api_reason
        self.uploaded_calls = []

    def get_channel(self):
        if self.fail_api_reason:
            raise YouTubeError(self.fail_api_reason, reason=self.fail_api_reason, status_code=403)
        return {
            "id": self.channel_id,
            "uploads_playlist_id": "UU_PLAYLIST",
            "long_uploads_status": self.long_uploads,
        }

    def verify_channel(self, expected_channel_id):
        expected = str(expected_channel_id or "").strip()
        if not expected:
            raise ChannelMismatchError("Missing expected YouTube channel ID", reason="missingExpectedChannelId")
        info = self.get_channel()
        if info["id"] != expected:
            raise ChannelMismatchError(
                f"Channel mismatch: got {info['id']}, expected {expected}",
                reason="channelMismatch",
            )
        return info

    def list_uploads(self, uploads_playlist_id, known_video_ids=()):
        if self.fail_api_reason:
            raise YouTubeError(self.fail_api_reason, reason=self.fail_api_reason, status_code=403)
        return list(self.uploads)

    def fetch_videos_by_id(self, video_ids, part="snippet,statistics,status"):
        if self.fail_api_reason:
            raise YouTubeError(self.fail_api_reason, reason=self.fail_api_reason, status_code=403)
        wanted = set(video_ids)
        return [v for v in self.uploads if v.get("id") in wanted]

    def upload_video(
        self,
        video_path,
        title,
        description,
        tags=(),
        category_id="20",
        privacy="public",
        made_for_kids=False,
        language=None,
    ):
        if self.fail_upload_reason:
            raise YouTubeError(self.fail_upload_reason, reason=self.fail_upload_reason, status_code=403)
        vid = f"vid_{len(self.uploaded_calls) + 1}"
        call = {
            "video_id": vid,
            "video_path": str(video_path),
            "title": title,
            "description": description,
            "tags": list(tags),
            "category_id": category_id,
            "privacy": privacy,
            "made_for_kids": made_for_kids,
            "language": language,
        }
        self.uploaded_calls.append(call)
        video_obj = {
            "id": vid,
            "snippet": {
                "title": title,
                "tags": list(tags),
                "publishedAt": datetime.now(timezone.utc).isoformat(),
            },
            "statistics": {"viewCount": "0", "likeCount": "0", "commentCount": "0"},
            "status": {"privacyStatus": self.upload_privacy, "uploadStatus": "processed"},
        }
        self.uploads.append(video_obj)
        return video_obj


def make_neon_like_pack(root, num_per_lang=20, fleet_path=None):
    marketing = root / "marketing"
    marketing.mkdir(parents=True, exist_ok=True)
    config = {
        "slug": "neon-connect",
        "name": "Neon Connect",
        "youtube": {
            "channel_id": "UC_NEON_123",
            "category_id": "20",
            "made_for_kids": False,
            "id_tag_prefix": "clip-",
        },
        "media": {
            "github_release": "shorts-library",
            "asset_pattern": "{id}.mp4",
        },
        "cadence": {
            "repeat_policy": "never",
            "settling_days": 4,
            "confirm_seconds": 0,
            "low_stock_warning": 6,
            "adaptive": {
                "enabled": True,
                "rates": [2, 3, 4, 5, 6],
                "clean_days": 14,
                "clean_share": 0.8,
                "stock_days": 14,
                "reach_sample": 10,
                "reach_floor": 50,
                "reach_drop_ratio": 0.4,
                "slots": [
                    {"cron": "17 23 * * *", "order": 1, "language": "en"},
                    {"cron": "17 11 * * *", "order": 2, "language": "ja"},
                    {"cron": "17 17 * * *", "order": 3, "language": "en"},
                    {"cron": "17 22 * * *", "order": 4, "language": "ja"},
                    {"cron": "17 2 * * *", "order": 5, "language": "en"},
                    {"cron": "17 3 * * *", "order": 6, "language": "ja"},
                ],
            },
        },
    }
    if fleet_path:
        config["fleet"] = {
            "enabled": True,
            "local_path": str(fleet_path),
            "on_peer_incident": "pause",
        }
    angles = ["challenge", "calm", "brain"]
    posts = []
    for lang in ("en", "ja"):
        for idx in range(1, num_per_lang + 1):
            angle = angles[(idx - 1) % len(angles)]
            posts.append({
                "id": f"{lang}-{angle}-{idx:02d}",
                "language": lang,
                "persona": angle,
                "title": f"{lang.upper()} {angle} puzzle #{idx} #Shorts",
                "description": f"Play Neon Connect ({lang}).",
                "tags": ["puzzle", "neon connect"],
            })
    (marketing / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    (marketing / "queue.json").write_text(json.dumps({"posts": posts}, indent=2), encoding="utf-8")
    (marketing / "history.json").write_text("[]\n", encoding="utf-8")
    return load_app_pack(root)


class SafetyAndPaceTests(unittest.TestCase):
    def test_gap1_finished_local_and_release_clips_lint_and_prepare(self):
        with tempfile.TemporaryDirectory(prefix="oe-gap1-local-") as tmp:
            root = Path(tmp)
            clip = root / "clips" / "ready.mp4"
            clip.parent.mkdir(parents=True, exist_ok=True)
            clip.write_bytes(b"fake-mp4-bytes")
            (root / "marketing").mkdir(parents=True, exist_ok=True)
            (root / "marketing" / "config.json").write_text(
                json.dumps({"slug": "ready-app", "cadence": {"max_daily_youtube": 2}}),
                encoding="utf-8",
            )
            (root / "marketing" / "queue.json").write_text(
                json.dumps({
                    "posts": [{
                        "id": "ready-01",
                        "title": "Ready Clip #Shorts",
                        "description": "Pre-rendered video without segments.",
                        "video": "clips/ready.mp4",
                    }]
                }),
                encoding="utf-8",
            )
            self.assertEqual(lint_app_pack(root, check_media=True), [])
            pack = load_app_pack(root)
            path, generated = prepare_video(pack, pack["queue"]["posts"][0], 0, root)
            self.assertFalse(generated)
            self.assertEqual(path, clip.resolve())

        with tempfile.TemporaryDirectory(prefix="oe-gap1-release-") as tmp:
            root = Path(tmp)
            pack = make_neon_like_pack(root, num_per_lang=2)
            self.assertEqual(lint_app_pack(root, check_media=True), [])
            downloaded = []

            def fake_dl(tag, asset, temp_dir, github_repo=None):
                downloaded.append((tag, asset, github_repo))
                out = Path(temp_dir) / asset
                out.write_bytes(b"release-mp4")
                return out

            with tempfile.TemporaryDirectory() as dl_dir:
                path, generated = prepare_video(pack, pack["queue"]["posts"][0], 0, dl_dir, release_downloader=fake_dl)
                self.assertFalse(generated)
                self.assertTrue(path.is_file())
                self.assertEqual(downloaded[0][0], "shorts-library")
                self.assertEqual(downloaded[0][1], "en-challenge-01.mp4")

    def test_gap2_adaptive_pace_slots_and_gradual_increase(self):
        with tempfile.TemporaryDirectory(prefix="oe-gap2-") as tmp:
            pack = make_neon_like_pack(Path(tmp), num_per_lang=40)
            pace_cfg = resolve_pace_config(pack["config"])
            t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
            state = init_pace_state(pace_cfg, long_uploads="allowed", now=t0)
            self.assertEqual(state["rate"], 2)
            self.assertTrue(is_slot_due(state, pace_cfg, "17 23 * * *"))
            self.assertTrue(is_slot_due(state, pace_cfg, "17 11 * * *"))
            self.assertFalse(is_slot_due(state, pace_cfg, "17 17 * * *"))

            # Before 14 days, pace stays at 2
            st_early, note_early = advance_pace(state, [], {"en": 40, "ja": 40}, pace_cfg, now=t0 + timedelta(days=10))
            self.assertEqual(st_early["rate"], 2)
            self.assertIn("more clean days", note_early)

            # After 14 clean days with >= 80% posts (23+ of 28) and >= 14 days stock at rate 3 (28 en, 14 ja)
            posted = [{"published_dt": t0 + timedelta(hours=12 * i)} for i in range(26)]
            st_low_stock, note_stock = advance_pace(state, posted, {"en": 10, "ja": 40}, pace_cfg, now=t0 + timedelta(days=14))
            self.assertEqual(st_low_stock["rate"], 2)
            self.assertIn("Holding", note_stock)

            st_up, note_up = advance_pace(state, posted, {"en": 30, "ja": 30}, pace_cfg, now=t0 + timedelta(days=14))
            self.assertEqual(st_up["rate"], 3)
            self.assertIn("Raised to 3", note_up)
            self.assertTrue(is_slot_due(st_up, pace_cfg, "17 17 * * *"))

    def test_gap3_violations_reach_drop_step_back_pause_and_resume(self):
        with tempfile.TemporaryDirectory(prefix="oe-gap3-") as tmp:
            pack = make_neon_like_pack(Path(tmp), num_per_lang=10)
            pace_cfg = resolve_pace_config(pack["config"])
            t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
            state = init_pace_state(pace_cfg, long_uploads="allowed", now=t0)
            state["rate"] = 3
            state["posts"] = [
                {"video_id": "v_ok", "post_id": "en-challenge-01", "rate": 2, "expected_privacy": "public"},
                {"video_id": "v_hidden", "post_id": "en-calm-02", "rate": 3, "expected_privacy": "public"},
                {"video_id": "v_removed", "post_id": "en-brain-03", "rate": 3, "expected_privacy": "public"},
                {"video_id": "v_rejected", "post_id": "ja-challenge-01", "rate": 3, "expected_privacy": "public"},
            ]
            videos = [
                {"id": "v_ok", "status": {"privacyStatus": "public", "uploadStatus": "processed"}},
                {"id": "v_hidden", "status": {"privacyStatus": "private", "uploadStatus": "processed"}},
                {"id": "v_rejected", "status": {"privacyStatus": "public", "uploadStatus": "rejected", "rejectionReason": "duplicate"}},
            ]
            problems = detect_violations(state, videos, long_uploads="disallowed")
            self.assertIn("v_hidden", problems)
            self.assertIn("v_removed", problems)
            self.assertIn("v_rejected", problems)
            self.assertIn("channel", problems)

            # Stepping back from 3 drops to 2 and lowers ceiling to 2
            backed = step_back(state, problems, pace_cfg, now=t0 + timedelta(days=1))
            self.assertEqual(backed["rate"], 2)
            self.assertEqual(backed["ceiling"], 2)
            self.assertIsNone(backed["paused"])

            # Another problem at lowest rate (2) pauses posting
            paused = step_back(backed, {"v_new": "was removed"}, pace_cfg, now=t0 + timedelta(days=2))
            self.assertIsNotNone(paused["paused"])

            # Resume clears pause and resets to lowest pace
            resumed = resume_pace(paused, {"v_new": "was removed"}, "allowed", pace_cfg, now=t0 + timedelta(days=3))
            self.assertIsNone(resumed["paused"])
            self.assertEqual(resumed["rate"], 2)

            # Reach drop detection
            rd_state = init_pace_state(pace_cfg, long_uploads="allowed", now=t0)
            rd_state["rate"] = 3
            rd_videos = []
            for i in range(10):
                vid_b = f"vb_{i}"
                vid_n = f"vn_{i}"
                rd_state["posts"].append({"video_id": vid_b, "post_id": f"b-{i}", "rate": 2, "expected_privacy": "public"})
                rd_state["posts"].append({"video_id": vid_n, "post_id": f"n-{i}", "rate": 3, "expected_privacy": "public"})
                old_ts = (t0 - timedelta(days=10)).isoformat()
                rd_videos.append({
                    "id": vid_b,
                    "snippet": {"tags": [f"clip-b-{i}"], "publishedAt": old_ts},
                    "statistics": {"viewCount": "500", "likeCount": "10"},
                    "status": {"privacyStatus": "public"},
                })
                rd_videos.append({
                    "id": vid_n,
                    "snippet": {"tags": [f"clip-n-{i}"], "publishedAt": old_ts},
                    "statistics": {"viewCount": "50", "likeCount": "1"},
                    "status": {"privacyStatus": "public"},
                })
            self.assertTrue(detect_reach_drop(rd_state, rd_videos, pace_cfg, id_tag_prefix="clip-", now=t0))

    def test_gap4_duplicate_prevention_reconciliation_and_partial_failure(self):
        with tempfile.TemporaryDirectory(prefix="oe-gap4-") as tmp:
            root = Path(tmp)
            pack = make_neon_like_pack(root, num_per_lang=2)
            # Simulate a lost history.json commit: clip en-challenge-01 is already on YouTube
            yt_uploads = [{
                "id": "yt_existing_1",
                "snippet": {
                    "tags": ["puzzle", "clip-en-challenge-01"],
                    "publishedAt": "2026-01-01T00:00:00Z",
                },
                "statistics": {"viewCount": "100", "likeCount": "5", "commentCount": "0"},
                "status": {"privacyStatus": "public", "uploadStatus": "processed"},
            }]
            reconciled = reconcile_posted_history(pack["queue"], [], channel_videos=yt_uploads, id_tag_prefix="clip-")
            chosen, _ = select_next_post(pack["queue"], reconciled, language="en", repeat_policy="never")
            self.assertNotEqual(chosen["id"], "en-challenge-01")

            # Simulate YouTube succeeding while webhook fails: YouTube upload MUST still be recorded in history & pace
            fake_yt = FakeYouTubeClient(channel_id="UC_NEON_123")

            def fake_dl(tag, asset, temp_dir, github_repo=None):
                out = Path(temp_dir) / asset
                out.write_bytes(b"mp4")
                return out

            with self.assertRaises(SystemExit) as ctx:
                execute_publish(
                    pack,
                    target="all",
                    language="en",
                    webhook_url="http://127.0.0.1:1/unreachable",
                    youtube_client=fake_yt,
                    release_downloader=fake_dl,
                )
            self.assertIn("webhook", str(ctx.exception))
            reloaded = load_app_pack(root)
            self.assertEqual(len(reloaded["history"]), 1)
            self.assertEqual(reloaded["history"][0]["target"], "youtube")
            self.assertEqual(len(reloaded["pace"]["posts"]), 1)

    def test_gap5_never_reposts_by_default(self):
        posts = [
            {"id": "p1", "persona": "a", "title": "T1", "description": "D1"},
            {"id": "p2", "persona": "b", "title": "T2", "description": "D2"},
        ]
        queue = {"posts": posts}
        history = [
            {"post_id": "p1", "persona": "a", "target": "youtube"},
            {"post_id": "p2", "persona": "b", "target": "youtube"},
        ]
        chosen, cycle = select_next_post(queue, history)
        self.assertIsNone(chosen)
        self.assertEqual(cycle, 0)

        # Explicit opt-in recycle respects max_cycles
        recycled, rcycle = select_next_post(queue, history, repeat_policy="recycle", max_cycles=2)
        self.assertIsNotNone(recycled)
        self.assertEqual(rcycle, 1)
        history_twice = history * 2
        exhausted, _ = select_next_post(queue, history_twice, repeat_policy="recycle", max_cycles=2)
        self.assertIsNone(exhausted)

    def test_gap6_language_slots_guarantee_en_and_ja_daily_and_set_yt_language(self):
        with tempfile.TemporaryDirectory(prefix="oe-gap6-") as tmp:
            root = Path(tmp)
            pack = make_neon_like_pack(root, num_per_lang=20)
            fake_yt = FakeYouTubeClient(channel_id="UC_NEON_123")

            def fake_dl(tag, asset, temp_dir, github_repo=None):
                out = Path(temp_dir) / asset
                out.write_bytes(b"mp4")
                return out

            start = datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc)
            daily_langs = []
            for day in range(14):
                day_set = set()
                for slot_cron in ("17 23 * * *", "17 11 * * *"):
                    res = execute_publish(
                        load_app_pack(root),
                        target="youtube",
                        slot=slot_cron,
                        youtube_client=fake_yt,
                        release_downloader=fake_dl,
                        now=start + timedelta(days=day, hours=1 if "11" in slot_cron else 13),
                    )
                    self.assertEqual(res["status"], "published")
                    day_set.add(fake_yt.uploaded_calls[-1]["language"])
                daily_langs.append(day_set)

            self.assertEqual(len(daily_langs), 14)
            for day_set in daily_langs:
                self.assertEqual(day_set, {"en", "ja"})
            self.assertEqual(len({c["tags"][-1] for c in fake_yt.uploaded_calls}), 28)

    def test_gap7_no_scraping_and_preserves_metrics_on_api_failure(self):
        with tempfile.TemporaryDirectory(prefix="oe-gap7-") as tmp:
            root = Path(tmp)
            pack = make_neon_like_pack(root, num_per_lang=2)
            pack["history"].append({"post_id": "en-challenge-01", "target": "youtube", "video_id": "v1"})
            existing_metrics = {"updated_at": "2026-01-01T00:00:00Z", "videos": {"v1": {"views": 999}}}
            pack["paths"]["metrics"].write_text(json.dumps(existing_metrics), encoding="utf-8")

            failing_client = FakeYouTubeClient(fail_api_reason="quotaExceeded")
            with self.assertRaises(YouTubeError):
                sync_youtube_metrics(pack, youtube_client=failing_client)

            # Existing metrics.json must NOT be overwritten with zeros
            preserved = json.loads(pack["paths"]["metrics"].read_text(encoding="utf-8"))
            self.assertEqual(preserved["videos"]["v1"]["views"], 999)

    def test_gap8_channel_id_guard_blocks_mismatch_and_missing(self):
        with tempfile.TemporaryDirectory(prefix="oe-gap8-") as tmp:
            root = Path(tmp)
            pack = make_neon_like_pack(root, num_per_lang=2)
            wrong_yt = FakeYouTubeClient(channel_id="UC_WRONG_CHANNEL")

            def fake_dl(tag, asset, temp_dir, github_repo=None):
                out = Path(temp_dir) / asset
                out.write_bytes(b"mp4")
                return out

            with self.assertRaises(SystemExit) as ctx:
                execute_publish(pack, target="youtube", language="en", youtube_client=wrong_yt, release_downloader=fake_dl)
            self.assertIn("Channel mismatch", str(ctx.exception))
            self.assertEqual(len(wrong_yt.uploaded_calls), 0)

            # Missing channel ID when require_channel_id is default True
            del pack["config"]["youtube"]["channel_id"]
            with self.assertRaises(SystemExit) as ctx2:
                execute_publish(pack, target="youtube", language="en", youtube_client=wrong_yt, release_downloader=fake_dl)
            self.assertIn("Missing expected YouTube channel ID", str(ctx2.exception))

    def test_gap9_fleet_coordination_pauses_peers_on_suspension(self):
        with tempfile.TemporaryDirectory(prefix="oe-gap9-") as tmp:
            root = Path(tmp)
            fleet_file = root / "fleet-status.json"
            app_a = root / "app-a"
            app_b = root / "app-b"
            pack_a = make_neon_like_pack(app_a, num_per_lang=2, fleet_path=fleet_file)
            pack_b = make_neon_like_pack(app_b, num_per_lang=2, fleet_path=fleet_file)
            pack_b["config"]["slug"] = "tread-shred"
            pack_b["paths"]["config"].write_text(json.dumps(pack_b["config"], indent=2), encoding="utf-8")
            pack_b = load_app_pack(app_b)

            def fake_dl(tag, asset, temp_dir, github_repo=None):
                out = Path(temp_dir) / asset
                out.write_bytes(b"mp4")
                return out

            # App A hits channelSuspended -> writes fleet pause
            suspended_yt = FakeYouTubeClient(channel_id="UC_NEON_123", fail_upload_reason="channelSuspended")
            with self.assertRaises(SystemExit):
                execute_publish(
                    pack_a, target="youtube", language="en",
                    youtube_client=suspended_yt, release_downloader=fake_dl,
                )

            # App B is blocked by fleet safety gate before even touching YouTube
            healthy_yt = FakeYouTubeClient(channel_id="UC_NEON_123")
            with self.assertRaises(SystemExit) as ctx:
                execute_publish(
                    pack_b, target="youtube", language="en",
                    youtube_client=healthy_yt, release_downloader=fake_dl,
                )
            self.assertIn("Fleet safety gate blocked", str(ctx.exception))
            self.assertEqual(len(healthy_yt.uploaded_calls), 0)

            # Clearing fleet pause unblocks peer check
            st = json.loads(fleet_file.read_text(encoding="utf-8"))
            cleared = clear_fleet_pause(st, clear_all=True)
            health = check_fleet_health(cleared, "tread-shred", on_peer_incident="pause")
            self.assertFalse(health["blocked"])

    def test_smaller_fixes_caption_made_for_kids_and_settling_window(self):
        # 1. Caption renders visible pixels on overlay PNG
        with tempfile.TemporaryDirectory(prefix="oe-caption-") as tmp:
            root = Path(tmp)
            ov = root / "overlay.png"
            brand = _extract_brand({"root": root, "config": {"brand": {"title": "APP"}}})
            build_overlay_png(ov, 1080, 1920, "NO ENERGY TIMERS", "", "", brand)
            img = Image.open(ov)
            alpha_pixels = sum(1 for px in img.getdata() if px[3] > 0)
            self.assertGreater(alpha_pixels, 10000)

        # 2. made_for_kids propagates to YouTube upload
        with tempfile.TemporaryDirectory(prefix="oe-kids-") as tmp:
            root = Path(tmp)
            pack = make_neon_like_pack(root, num_per_lang=2)
            pack["config"]["youtube"]["made_for_kids"] = True
            pack["paths"]["config"].write_text(json.dumps(pack["config"], indent=2), encoding="utf-8")
            pack = load_app_pack(root)
            fake_yt = FakeYouTubeClient(channel_id="UC_NEON_123")

            def fake_dl(tag, asset, temp_dir, github_repo=None):
                out = Path(temp_dir) / asset
                out.write_bytes(b"mp4")
                return out

            execute_publish(pack, target="youtube", language="en", youtube_client=fake_yt, release_downloader=fake_dl)
            self.assertTrue(fake_yt.uploaded_calls[0]["made_for_kids"])

        # 3. Settling window excludes brand-new videos (< 4 days old) from scoring
        now = datetime(2026, 3, 10, tzinfo=timezone.utc)
        fresh_ts = (now - timedelta(hours=6)).isoformat()
        settled_ts = (now - timedelta(days=7)).isoformat()
        metrics = {
            "videos": {
                "v1": {"post_id": "p1", "persona": "a", "views": 100, "likes": 1, "comments": 0, "published_at": settled_ts},
                "v2": {"post_id": "p2", "persona": "b", "views": 200, "likes": 2, "comments": 0, "published_at": settled_ts},
                "v3": {"post_id": "p3", "persona": "c", "views": 300, "likes": 3, "comments": 0, "published_at": settled_ts},
                "v4": {"post_id": "p4", "persona": "d", "views": 400, "likes": 4, "comments": 0, "published_at": settled_ts},
                "v5": {"post_id": "p5", "persona": "e", "views": 5000, "likes": 50, "comments": 5, "published_at": settled_ts},
                "v_new": {"post_id": "p_new", "persona": "newp", "views": 5, "likes": 0, "comments": 0, "published_at": fresh_ts},
            }
        }
        # Fresh video with 5 views must NOT be penalized to 0.25x before settling
        self.assertEqual(score_post({"id": "p_new", "persona": "newp"}, metrics, now=now, settling_days=4), 1.0)
        # Settled winner still scores > 1.5x
        self.assertGreater(score_post({"id": "p5", "persona": "e"}, metrics, now=now, settling_days=4), 1.5)

    def test_dashboard_monitoring_app_data_export_and_server(self):
        with tempfile.TemporaryDirectory(prefix="oe-dash-") as tmp:
            root = Path(tmp)
            app1 = root / "neon-connect"
            make_neon_like_pack(app1, num_per_lang=4)
            legacy_app = root / "legacy-game"
            (legacy_app / "marketing").mkdir(parents=True, exist_ok=True)
            (legacy_app / "marketing" / "clips.json").write_text(json.dumps({"clips": [{"id": "c1"}]}), encoding="utf-8")

            data = collect_dashboard_data([app1, legacy_app])
            self.assertEqual(data["summary"]["total_apps"], 2)
            self.assertEqual(data["summary"]["healthy_apps"], 1)
            self.assertEqual(data["summary"]["legacy_apps"], 1)

            html = render_dashboard_html(initial_data=data)
            self.assertIn("Organic Engine Monitor", html)
            self.assertIn("neon-connect", html)

            status, ctype, body = handle_dashboard_route("/api/snapshot", [app1, legacy_app])
            self.assertEqual(status, 200)
            self.assertIn("application/json", ctype)
            payload = json.loads(body.decode("utf-8"))
            self.assertEqual(payload["summary"]["total_apps"], 2)

            h_status, _, h_body = handle_dashboard_route("/health", [app1, legacy_app])
            self.assertEqual(h_status, 200)
            self.assertEqual(json.loads(h_body.decode("utf-8")), {"ok": True})

            idx_status, idx_ctype, idx_body = handle_dashboard_route("/", [app1, legacy_app])
            self.assertEqual(idx_status, 200)
            self.assertIn("text/html", idx_ctype)
            self.assertIn("Organic Engine Monitor", idx_body.decode("utf-8"))

            nf_status, _, _ = handle_dashboard_route("/missing", [app1, legacy_app])
            self.assertEqual(nf_status, 404)

    def test_centralized_apps_json_registry_matrix_and_dashboard(self):
        registry_file = ENGINE_ROOT / "apps.json"
        self.assertTrue(registry_file.is_file())

        per_app, all_errors = lint_registry(registry_file, check_media=False, fetch_remote_queue=False)
        self.assertEqual(all_errors, [])
        self.assertIn("tread-shred", per_app)
        self.assertIn("neon-connect", per_app)

        ts_matrix = resolve_matrix_for_schedule(registry_file, cron_expr="0 2 * * *")
        self.assertEqual([m["slug"] for m in ts_matrix], ["tread-shred"])
        self.assertEqual(ts_matrix[0]["environment"], "tread-shred")
        self.assertEqual(ts_matrix[0]["source_repo"], "cglendenning/tanks-vs-tank")

        nc_matrix = resolve_matrix_for_schedule(registry_file, cron_expr="17 23 * * *")
        self.assertEqual([m["slug"] for m in nc_matrix], ["neon-connect"])
        self.assertEqual(nc_matrix[0]["environment"], "neon-connect")
        self.assertEqual(nc_matrix[0]["source_repo"], "")

        all_matrix = resolve_matrix_for_schedule(registry_file, app_slug="all")
        switched_on = {slug for slug, app in json.loads(registry_file.read_text(encoding="utf-8"))["apps"].items() if app["enabled"]}
        self.assertEqual({m["slug"] for m in all_matrix}, switched_on)
        self.assertLessEqual({"tread-shred", "neon-connect", "ceo-swing", "sky-swirl"}, switched_on)

        nc_pack = load_registered_pack(registry_file, "neon-connect", fetch_remote_queue=False)
        self.assertEqual(len(nc_pack["queue"]["posts"]), 180)
        self.assertEqual(nc_pack["config"]["youtube"]["id_tag_prefix"], "clip-")

        dash_data = collect_dashboard_data(registry_path=str(registry_file))
        self.assertGreaterEqual(dash_data["summary"]["total_apps"], 2)
        self.assertEqual(dash_data["summary"]["legacy_apps"], 0)
        self.assertTrue(all(a["migrated"] and a["lint"]["ok"] for a in dash_data["apps"]))

    def test_retention_scoring_install_attribution_graceful_fallback_and_studio_links(self):
        # 1. Retention multiplier boosts high-retention looping Short over swipe-away Short with same views
        now = datetime(2026, 4, 10, tzinfo=timezone.utc)
        settled_ts = (now - timedelta(days=8)).isoformat()
        with tempfile.TemporaryDirectory(prefix="oe-retention-") as tmp:
            root = Path(tmp)
            pack = make_neon_like_pack(root, num_per_lang=6)
            pack["installs"] = {
                "utm_campaigns": {"en-calm-02": 15},
                "daily": {"2026-04-02": {"ios": 10, "android": 15}},
            }
            installs_info = correlate_installs(pack["installs"])
            self.assertEqual(installs_info["by_post"]["en-calm-02"], 15)
            self.assertEqual(installs_info["total_installs"], 25)

            api_videos = [
                {
                    "id": "v_swipe",
                    "snippet": {"tags": ["clip-en-challenge-01"], "publishedAt": settled_ts},
                    "statistics": {"viewCount": "500", "likeCount": "10", "commentCount": "0"},
                    "status": {"privacyStatus": "public", "uploadStatus": "processed"},
                },
                {
                    "id": "v_loop",
                    "snippet": {"tags": ["clip-en-calm-02"], "publishedAt": settled_ts},
                    "statistics": {"viewCount": "500", "likeCount": "10", "commentCount": "0"},
                    "status": {"privacyStatus": "public", "uploadStatus": "processed"},
                },
            ]
            retention = {
                "v_swipe": {"avg_view_duration_s": 3.5, "avg_view_pct": 28.0, "subscribers_gained": 0},
                "v_loop": {"avg_view_duration_s": 14.2, "avg_view_pct": 115.0, "subscribers_gained": 4},
            }
            metrics = build_metrics_from_videos(
                pack, api_videos, id_tag_prefix="clip-", now=now, settling_days=4, retention_by_video=retention
            )
            self.assertTrue(metrics["retention_available"])
            self.assertEqual(metrics["installs_total"], 25)
            self.assertEqual(metrics["videos"]["v_loop"]["avg_view_pct"], 115.0)
            self.assertEqual(metrics["videos"]["v_loop"]["attributed_installs"], 15)
            self.assertGreater(metrics["post_scores"]["en-calm-02"], metrics["post_scores"]["en-challenge-01"] * 3)

            # 2. Dashboard exposes avg_view_pct and 1-click YouTube Studio edit link
            pack["paths"]["metrics"].write_text(json.dumps(metrics, indent=2), encoding="utf-8")
            pack["paths"]["history"].write_text(
                json.dumps([{"post_id": "en-calm-02", "target": "youtube", "video_id": "v_loop", "url": "https://youtube.com/shorts/v_loop", "published_at": settled_ts}]),
                encoding="utf-8",
            )
            dash = collect_dashboard_data([root], now=now)
            app_snap = dash["apps"][0]
            self.assertTrue(app_snap["performance"]["retention_available"])
            self.assertEqual(app_snap["performance"]["installs_total"], 25)
            top = app_snap["top_posts"][0]
            self.assertEqual(top["post_id"], "en-calm-02")
            self.assertEqual(top["avg_view_pct"], 115.0)
            self.assertEqual(top["studio_url"], "https://studio.youtube.com/video/v_loop/edit")

        # 3. Graceful fallback when Analytics API returns 403 insufficientPermissions
        class ForbiddenAnalyticsClient:
            access_token = "tok"
            def fetch_video_retention(self, ids):
                raise YouTubeError("insufficientPermissions", reason="insufficientPermissions", status_code=403)

        self.assertEqual(fetch_retention_safe(ForbiddenAnalyticsClient(), ["v1"]), {})

        # 4. Endcard with search_cta renders cleanly
        from engine.render import build_endcard_mp4
        with tempfile.TemporaryDirectory(prefix="oe-search-cta-") as tmp:
            work = Path(tmp)
            brand = _extract_brand({
                "root": work,
                "config": {
                    "brand": {
                        "title": "TREAD SHRED",
                        "cta": "IOS & ANDROID",
                        "search_cta": 'SEARCH "TREAD SHRED" ON APP STORE & PLAY',
                    }
                },
            })
            out_mp4 = work / "end.mp4"
            build_endcard_mp4(work, 1080, 1920, 1.0, "NO ADS. JUST COMBAT.", out_mp4, brand)
            self.assertTrue(out_mp4.is_file())
            self.assertGreater(out_mp4.stat().st_size, 5000)

    def test_catch_up_schedule_resilience(self):
        now = datetime(2026, 12, 26, 15, 47, tzinfo=timezone.utc)
        today_ts = "2026-12-26T05:30:00+00:00"
        with tempfile.TemporaryDirectory(prefix="oe-catchup-") as tmp:
            root = Path(tmp)
            reg_path = root / "apps.json"
            reg_path.write_text(json.dumps({
                "schema_version": 2,
                "apps": {
                    "fixed-app": {
                        "slug": "fixed-app",
                        "name": "Fixed App",
                        "enabled": True,
                        "environment": "fixed-app",
                        "state_dir": "state/fixed-app",
                        "queue": "queues/fixed.json",
                        "cadence": {
                            "max_daily_youtube": 3,
                            "slots": [
                                {"cron": "0 2 * * *", "order": 1},
                                {"cron": "0 16 * * *", "order": 2},
                                {"cron": "0 21 * * *", "order": 3},
                            ],
                        },
                    },
                    "bilingual-app": {
                        "slug": "bilingual-app",
                        "name": "Bilingual App",
                        "enabled": True,
                        "environment": "bilingual-app",
                        "state_dir": "state/bilingual-app",
                        "queue": "queues/bilingual.json",
                        "cadence": {
                            "max_daily_youtube": 6,
                            "adaptive": {
                                "enabled": True,
                                "rates": [2, 4, 6],
                                "slots": [
                                    {"cron": "17 23 * * *", "order": 1, "language": "en"},
                                    {"cron": "17 11 * * *", "order": 2, "language": "ja"},
                                    {"cron": "17 17 * * *", "order": 3, "language": "en"},
                                ],
                            },
                        },
                    },
                    "paused-app": {
                        "slug": "paused-app",
                        "name": "Paused App",
                        "enabled": True,
                        "environment": "paused-app",
                        "state_dir": "state/paused-app",
                        "queue": "queues/paused.json",
                        "cadence": {
                            "max_daily_youtube": 2,
                            "adaptive": {
                                "enabled": True,
                                "rates": [2],
                                "slots": [{"cron": "17 10 * * *", "order": 1, "language": "en"}],
                            },
                        },
                    },
                },
            }), encoding="utf-8")

            for slug in ("fixed-app", "bilingual-app", "paused-app"):
                (root / "state" / slug).mkdir(parents=True, exist_ok=True)
                (root / "state" / slug / "history.json").write_text("[]", encoding="utf-8")
            (root / "state" / "paused-app" / "pace.json").write_text(
                json.dumps({"rate": 2, "paused": "manual-test"}), encoding="utf-8"
            )

            # At UTC hour 15 with nothing published today:
            # fixed-app catches up 02:00, bilingual-app catches up ja 11:00, paused-app skipped.
            m15 = resolve_matrix_for_schedule(reg_path, utc_hour=15, catch_up=True, now=now)
            by_slug = {e["slug"]: e["slot"] for e in m15}
            self.assertEqual(by_slug, {"fixed-app": "0 2 * * *", "bilingual-app": "17 11 * * *"})

            # After fixed-app publishes 1 and bilingual-app publishes 1 ja today:
            (root / "state" / "fixed-app" / "history.json").write_text(
                json.dumps([{"target": "youtube", "published_at": today_ts, "post_id": "p1"}]),
                encoding="utf-8",
            )
            (root / "state" / "bilingual-app" / "history.json").write_text(
                json.dumps([{"target": "youtube", "language": "ja", "published_at": today_ts, "post_id": "ja-1"}]),
                encoding="utf-8",
            )
            # At hour 15, both are caught up -> empty!
            self.assertEqual(resolve_matrix_for_schedule(reg_path, utc_hour=15, catch_up=True, now=now), [])
            # At hour 18, fixed-app's 16:00 slot is due; bilingual-app's order-3 17:00 slot is inactive at rate=2.
            m18 = resolve_matrix_for_schedule(reg_path, utc_hour=18, catch_up=True, now=now)
            self.assertEqual({e["slug"]: e["slot"] for e in m18}, {"fixed-app": "0 16 * * *"})
            # At hour 23, bilingual-app's order-1 en 23:00 slot becomes due.
            m23 = resolve_matrix_for_schedule(reg_path, utc_hour=23, catch_up=True, now=now)
            self.assertEqual({e["slug"]: e["slot"] for e in m23}["bilingual-app"], "17 23 * * *")


if __name__ == "__main__":
    unittest.main()
