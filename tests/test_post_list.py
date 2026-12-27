import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import post_list
from engine.post_list import post_pages, published_posts
from engine.registry import load_registered_pack
from tests.test_iphone_sorting import MODELS

REGISTRY = Path(__file__).resolve().parents[1] / "apps.json"
CHECKS = """
import Foundation

func page(_ total: Int, _ ids: [String]) -> (total: Int, posts: [RecentPost]) {
    FirestoreDecoder.decodePostPage(from: ["fields": [
        "total": ["integerValue": String(total)],
        "posts": ["arrayValue": ["values": ids.map { ["mapValue": ["fields": [
            "post_id": ["stringValue": $0], "slug": ["stringValue": "a"], "views": ["integerValue": "1234"]]]] }]],
    ]])
}
func show(_ list: PostList) { print(list.posts.map(\\.postId).joined(separator: ","), list.hasMore) }
var list = PostList()
show(list)
list.add(page(3, ["x", "y"])); show(list)
list.add(page(3, ["y", "z"])); show(list)
print(list.posts[0].viewsText)
var short = PostList()
short.add(page(3, ["x"])); short.add(page(3, [])); show(short)
"""


def pack(history, videos):
    return {"config": {"slug": "a", "name": "Alpha"}, "queue": {"posts": [{"id": "p1", "title": "First"}]},
            "metrics": {"videos": videos}, "history": history}


def entry(post, **more):
    return {"post_id": post, "target": "youtube", "published_at": "2026-12-27T00:00:00+00:00", **more}


class PostListTests(unittest.TestCase):
    def test_a_post_known_only_by_its_address_still_has_its_views(self):
        posts = published_posts(pack(
            [entry("p1", url="https://youtube.com/shorts/aQKmRY4T-ns"), entry("p2", video_id="none")],
            {"aQKmRY4T-ns": {"views": 7}}))
        self.assertEqual([(post["title"], post["views"]) for post in posts], [("First", 7), ("p2", None)])

    def test_pages_go_by_views_and_the_uncounted_come_last(self):
        posts = [{"post_id": name, "views": views, "published_at": name} for name, views in
                 (("a", None), ("b", 5), ("c", 0), ("d", 90))]
        with mock.patch.object(post_list, "PAGE_SIZE", 3):
            pages = post_pages(posts)
        self.assertEqual([[post["post_id"] for post in page["posts"]] for page in pages], [["d", "b", "c"], ["a"]])
        self.assertEqual([page["total"] for page in pages], [4, 4])
        self.assertEqual(post_pages([]), [{"total": 0, "posts": []}])

    def test_every_post_of_every_game_is_listed_with_a_title(self):
        for slug in json.loads(REGISTRY.read_text(encoding="utf-8"))["apps"]:
            game = load_registered_pack(REGISTRY, slug, fetch_remote_queue=False, include_bot_posts=True)
            posts = published_posts(game)
            self.assertEqual(len(posts), len(game["history"]))
            self.assertEqual([post["post_id"] for post in posts if post["title"] == post["post_id"]], [])


@unittest.skipUnless(sys.platform == "darwin", "the iPhone app's code is checked on a Mac")
class ScrollingTests(unittest.TestCase):
    def test_pages_join_without_repeats_until_every_post_is_loaded(self):
        with tempfile.TemporaryDirectory() as folder:
            main, program = Path(folder) / "main.swift", Path(folder) / "check"
            main.write_text(CHECKS, encoding="utf-8")
            subprocess.run(["xcrun", "swiftc", str(MODELS), str(main), "-o", str(program)], check=True)
            lines = subprocess.check_output([str(program)], text=True).splitlines()
        self.assertEqual(lines, [" true", "x,y true", "x,y,z false", "1,234 views", "x false"])


if __name__ == "__main__":
    unittest.main()
