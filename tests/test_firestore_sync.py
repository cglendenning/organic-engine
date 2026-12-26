import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parent.parent
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from engine.firestore_sync import sync_registry_to_firestore, to_firestore_value


class FirestoreSyncTests(unittest.TestCase):
    def test_to_firestore_value_encoding(self):
        self.assertEqual(to_firestore_value(None), {"nullValue": None})
        self.assertEqual(to_firestore_value(True), {"booleanValue": True})
        self.assertEqual(to_firestore_value(42), {"integerValue": "42"})
        self.assertEqual(to_firestore_value(3.5), {"doubleValue": 3.5})
        self.assertEqual(to_firestore_value("hi"), {"stringValue": "hi"})
        self.assertEqual(
            to_firestore_value([1, {"a": None}]),
            {
                "arrayValue": {
                    "values": [
                        {"integerValue": "1"},
                        {"mapValue": {"fields": {"a": {"nullValue": None}}}},
                    ]
                }
            },
        )

    def test_sync_registry_to_firestore_writes_snapshot_and_app_docs(self):
        requests_made = []

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=30):
            requests_made.append((req.get_method(), req.full_url, json.loads(req.data.decode("utf-8"))))
            return FakeResp(b'{"name": "projects/test-proj/databases/(default)/documents/ok"}')

        res = sync_registry_to_firestore(
            ENGINE_ROOT / "apps.json",
            project_id="test-proj",
            read_key="secret-feed-key-123",
            access_token="fake-access-token",
            urlopen=fake_urlopen,
            now=datetime(2026, 12, 26, tzinfo=timezone.utc),
        )
        self.assertEqual(res["project_id"], "test-proj")
        self.assertTrue({"neon-connect", "tread-shred"}.issubset(set(res["apps_synced"])))
        self.assertEqual(len(requests_made), 1 + len(res["apps_synced"]))

        urls = [u for _, u, _ in requests_made]
        self.assertTrue(any(u.endswith("/documents/organic_engine_feeds/secret-feed-key-123") for u in urls))
        self.assertTrue(any(u.endswith("/documents/organic_engine_apps/tread-shred") for u in urls))
        self.assertTrue(any(u.endswith("/documents/organic_engine_apps/neon-connect") for u in urls))

        # Snapshot payload encodes all expected top-level fields
        snap_body = requests_made[0][2]
        self.assertIn("fields", snap_body)
        for key in ("summary", "fleet", "apps", "top_posts", "recent_posts", "generated_at"):
            self.assertIn(key, snap_body["fields"])


if __name__ == "__main__":
    unittest.main()
