import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parent.parent
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from engine.analytics import extract_youtube_video_id, score_post, select_next_post
from engine.config import lint_app_pack, load_app_pack
from engine.publish import _format_tiktok_title
from engine.render import render_short


def write_temp_pack(root, config, posts, create_media=True, marketing_dir="marketing"):
    marketing = root / marketing_dir
    marketing.mkdir(parents=True, exist_ok=True)
    if create_media:
        media_paths = [config["sources"]["default"]]
        if config.get("brand", {}).get("font"):
            media_paths.append(config["brand"]["font"])
        if config.get("brand", {}).get("music"):
            media_paths.append(config["brand"]["music"])
        for rel in media_paths:
            media_path = root / rel
            media_path.parent.mkdir(parents=True, exist_ok=True)
            media_path.write_bytes(b"stub")
    (marketing / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    (marketing / "queue.json").write_text(json.dumps({"posts": posts}, indent=2), encoding="utf-8")
    (marketing / "history.json").write_text("[]\n", encoding="utf-8")


def base_config():
    return {
        "slug": "sample-app",
        "name": "Sample App",
        "youtube": {
            "category_id": "28",
        },
        "tiktok": {
            "hashtag": "#productivity",
        },
        "brand": {
            "title": "SAMPLE APP",
            "cta": "DOWNLOAD ON IOS & ANDROID",
            "default_badge": "TRY FREE",
            "bg": "#0B1020",
            "primary": "#4FD1C5",
            "accent": "#F6AD55",
            "text": "#FFFFFF",
            "muted": "#CBD5E0",
            "end_variants": ["BUILT FOR SPEED"],
        },
        "store_links": {
            "ios": "https://example.com/ios",
            "android": "https://example.com/android",
        },
        "sources": {
            "default": "media/clip.mp4",
        },
        "cadence": {
            "posts_per_day": 3,
            "posts_per_week": 21,
            "utc_hours": [2, 16, 21],
            "max_daily_youtube": 3,
        },
        "banned_title_terms": [],
    }


def base_post(post_id="post-1", persona="alpha", title="Clean Short Title"):
    return {
        "id": post_id,
        "persona": persona,
        "hook_angle": "angle-" + post_id,
        "title": title,
        "description": "Play now on iOS and Android.",
        "tags": ["SampleGame", "Shorts"],
        "segments": [
            {
                "start": 0.5,
                "dur": 4.0,
                "mode": "zoom_center",
                "top": "TOP LINE",
                "bottom": "BOTTOM LINE",
                "badge": "BADGE",
            }
        ],
        "end_subtitle": "PLAY NOW",
    }


class EngineTests(unittest.TestCase):
    def test_multi_app_custom_marketing_dir_and_non_game_options(self):
        with tempfile.TemporaryDirectory(prefix="oe-multi-app-") as tmp:
            root = Path(tmp)
            cfg = base_config()
            write_temp_pack(root, cfg, [base_post("p1", title="Focus Faster #Shorts")], marketing_dir="marketing/app-a")
            errors = lint_app_pack(root, check_media=True, marketing_dir="marketing/app-a")
            self.assertEqual(errors, [])
            pack = load_app_pack(root, marketing_dir="marketing/app-a")
            self.assertEqual(_format_tiktok_title(pack, pack["queue"]["posts"][0]), "Focus Faster #productivity")

    def test_lint_catches_bad_title_length_duplicate_ids_and_missing_sources(self):
        with tempfile.TemporaryDirectory(prefix="oe-lint-valid-") as tmp:
            root = Path(tmp)
            write_temp_pack(root, base_config(), [base_post("p1"), base_post("p2")])
            self.assertEqual(lint_app_pack(root, check_media=True), [])

        with tempfile.TemporaryDirectory(prefix="oe-lint-title-") as tmp:
            root = Path(tmp)
            long_title = "X" * 105
            write_temp_pack(root, base_config(), [base_post("p1", title=long_title)])
            errors = lint_app_pack(root, check_media=True)
            self.assertTrue(len(errors) >= 1)

        with tempfile.TemporaryDirectory(prefix="oe-lint-dup-") as tmp:
            root = Path(tmp)
            write_temp_pack(root, base_config(), [base_post("dup-id"), base_post("dup-id")])
            errors = lint_app_pack(root, check_media=True)
            self.assertTrue(len(errors) >= 1)

        with tempfile.TemporaryDirectory(prefix="oe-lint-missing-") as tmp:
            root = Path(tmp)
            cfg = base_config()
            write_temp_pack(root, cfg, [base_post("p1")], create_media=True)
            (root / cfg["sources"]["default"]).unlink()
            errors = lint_app_pack(root, check_media=True)
            self.assertTrue(len(errors) >= 1)

    def test_extract_youtube_video_id(self):
        self.assertEqual(
            extract_youtube_video_id("https://youtube.com/shorts/-H62kA02wEs"),
            "-H62kA02wEs",
        )
        self.assertEqual(
            extract_youtube_video_id("https://www.youtube.com/shorts/1XSZ8poKnY0?feature=share"),
            "1XSZ8poKnY0",
        )
        self.assertEqual(
            extract_youtube_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
            "dQw4w9WgXcQ",
        )
        self.assertEqual(
            extract_youtube_video_id("https://youtube.com/watch?v=abc_123-XYZ&t=42s"),
            "abc_123-XYZ",
        )
        self.assertEqual(
            extract_youtube_video_id("https://youtu.be/J6Z_lpnuxms"),
            "J6Z_lpnuxms",
        )
        self.assertEqual(
            extract_youtube_video_id("https://youtu.be/J6Z_lpnuxms?si=sharetoken"),
            "J6Z_lpnuxms",
        )
        self.assertIsNone(extract_youtube_video_id("https://bsky.app/profile/demo/post/123"))
        self.assertIsNone(extract_youtube_video_id(""))

    def test_select_next_post_unposted_first_and_alternates_personas(self):
        queue = {
            "posts": [
                base_post("p1", persona="alpha"),
                base_post("p2", persona="alpha"),
                base_post("p3", persona="beta"),
                base_post("p4", persona="gamma"),
            ]
        }
        history = [
            {"post_id": "p1", "persona": "alpha", "target": "youtube"},
        ]
        chosen, cycle = select_next_post(queue, history)
        self.assertEqual(cycle, 0)
        self.assertNotEqual(chosen["id"], "p1")
        self.assertNotEqual(chosen["persona"], "alpha")

        requested, req_cycle = select_next_post(queue, history, requested_id="p1")
        self.assertEqual(requested["id"], "p1")
        self.assertEqual(req_cycle, 1)

    def test_score_post_and_winner_weighting(self):
        posts = [
            base_post("p_loser", persona="weak"),
            base_post("p_mid1", persona="mid-a"),
            base_post("p_mid2", persona="mid-b"),
            base_post("p_mid3", persona="mid-c"),
            base_post("p_mid4", persona="mid-d"),
            base_post("p_winner", persona="strong"),
        ]
        queue = {"posts": posts}

        thin_metrics = {
            "updated_at": "2026-12-25T00:00:00+00:00",
            "videos": {
                "v1": {"post_id": "p_loser", "persona": "weak", "views": 60, "likes": 0, "comments": 0, "engagement_rate": 0.0},
                "v2": {"post_id": "p_mid1", "persona": "mid-a", "views": 400, "likes": 20, "comments": 2, "engagement_rate": 0.055},
                "v3": {"post_id": "p_winner", "persona": "strong", "views": 5000, "likes": 450, "comments": 40, "engagement_rate": 0.098},
                "v4": {"post_id": "p_mid2", "persona": "mid-b", "views": 12, "likes": 0, "comments": 0, "engagement_rate": 0.0},
            },
            "post_scores": {
                "p_loser": 60.0,
                "p_mid1": 500.0,
                "p_winner": 7500.0,
                "p_mid2": 12.0,
            },
            "persona_scores": {
                "weak": 60.0,
                "mid-a": 500.0,
                "strong": 7500.0,
                "mid-b": 12.0,
            },
        }
        self.assertEqual(score_post(posts[0], thin_metrics), 1.0)
        self.assertEqual(score_post(posts[5], thin_metrics), 1.0)

        warm_metrics = {
            "updated_at": "2026-12-25T00:00:00+00:00",
            "videos": {
                "v1": {"post_id": "p_loser", "persona": "weak", "views": 60, "likes": 0, "comments": 0, "engagement_rate": 0.0},
                "v2": {"post_id": "p_mid1", "persona": "mid-a", "views": 400, "likes": 20, "comments": 2, "engagement_rate": 0.055},
                "v3": {"post_id": "p_mid2", "persona": "mid-b", "views": 450, "likes": 22, "comments": 3, "engagement_rate": 0.0556},
                "v4": {"post_id": "p_mid3", "persona": "mid-c", "views": 500, "likes": 25, "comments": 3, "engagement_rate": 0.056},
                "v5": {"post_id": "p_mid4", "persona": "mid-d", "views": 550, "likes": 30, "comments": 4, "engagement_rate": 0.0618},
                "v6": {"post_id": "p_winner", "persona": "strong", "views": 5000, "likes": 450, "comments": 40, "engagement_rate": 0.098},
            },
            "post_scores": {
                "p_loser": 60.0,
                "p_mid1": 500.0,
                "p_mid2": 550.0,
                "p_mid3": 600.0,
                "p_mid4": 680.0,
                "p_winner": 7500.0,
            },
            "persona_scores": {
                "weak": 60.0,
                "mid-a": 500.0,
                "mid-b": 550.0,
                "mid-c": 600.0,
                "mid-d": 680.0,
                "strong": 7500.0,
            },
        }
        loser_weight = score_post(posts[0], warm_metrics)
        winner_weight = score_post(posts[5], warm_metrics)
        self.assertGreaterEqual(loser_weight, 0.25)
        self.assertLessEqual(winner_weight, 2.5)
        self.assertGreater(winner_weight, 1.5)
        self.assertLessEqual(loser_weight, 0.5)
        self.assertGreaterEqual(winner_weight, loser_weight * 2.0)

        history = [
            {"post_id": p["id"], "persona": p["persona"], "target": "youtube"}
            for p in posts
        ]
        history.append({"post_id": "p_mid1", "persona": "mid-a", "target": "youtube"})

        first_pick, first_cycle = select_next_post(queue, history, metrics=warm_metrics, repeat_policy="recycle")
        self.assertEqual(first_pick["id"], "p_winner")
        self.assertEqual(first_cycle, 1)

        counts = {p["id"]: 0 for p in posts}
        sim_history = list(history)
        for _ in range(12):
            picked, _ = select_next_post(queue, sim_history, metrics=warm_metrics, repeat_policy="recycle")
            counts[picked["id"]] += 1
            sim_history.append({"post_id": picked["id"], "persona": picked["persona"], "target": "youtube"})
        self.assertGreaterEqual(counts["p_winner"], counts["p_loser"] * 2)
        self.assertGreater(counts["p_winner"], counts["p_loser"])

    def test_render_short_from_synthetic_app_pack(self):
        with tempfile.TemporaryDirectory(prefix="oe-render-") as tmp:
            root = Path(tmp)
            cfg = base_config()
            clip_path = root / cfg["sources"]["default"]
            clip_path.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [
                    "ffmpeg",
                    "-loglevel",
                    "error",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=1280x720:rate=30:duration=4",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(clip_path),
                ],
                check=True,
            )
            post = base_post("synth-1", title="Synthetic App Demo #Shorts")
            post["segments"] = [
                {
                    "start": 0.2,
                    "dur": 2.0,
                    "mode": "zoom_center",
                    "top": "FAST WORKFLOW",
                    "bottom": "TRY IT FREE",
                    "badge": "NO ADS",
                },
                {
                    "start": 1.0,
                    "dur": 1.5,
                    "mode": "fill_vertical",
                    "top": "BUILT FOR MOBILE",
                    "bottom": "IOS & ANDROID",
                    "badge": "DOWNLOAD",
                },
            ]
            write_temp_pack(root, cfg, [post], create_media=False)
            self.assertEqual(lint_app_pack(root, check_media=True), [])
            pack = load_app_pack(root)
            out_path = root / "rendered-short.mp4"
            rendered = Path(render_short(pack, post, out_path, cycle=0))
            self.assertTrue(rendered.is_file())
            self.assertGreater(rendered.stat().st_size, 10000)
            proc = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-print_format",
                    "json",
                    "-show_format",
                    "-show_streams",
                    str(rendered),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            probe = json.loads(proc.stdout)
            video_streams = [s for s in probe.get("streams", []) if s.get("codec_type") == "video"]
            self.assertGreaterEqual(len(video_streams), 1)
            stream = video_streams[0]
            self.assertEqual(int(stream["width"]), 1080)
            self.assertEqual(int(stream["height"]), 1920)
            duration = float(probe["format"]["duration"])
            self.assertGreater(duration, 4.5)


if __name__ == "__main__":
    unittest.main()
