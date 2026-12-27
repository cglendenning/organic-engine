import copy
import json
import unittest
from datetime import datetime, timezone

from engine import market, market_report

NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
PROFILES = {"mine": {"profile": "Hints cost one ad. 180 levels.", "searches": ["line"]}}
FACTS = [
    {"id": "F1", "text": "A racing game by one maker ranks 6 after 16 days.", "label": "Racer", "url": "https://a"},
    {"id": "F2", "text": "The owner's game Mine has 4 US App Store ratings.", "label": "Mine", "url": "https://b", "ours": True},
]


def answer(**move):
    attribute = {"name": "Core play", "build": "One-thumb drag race of 20 seconds.", "seen_in": "The racer ranks 6.", "evidence": ["F1"]}
    base = {
        "keep": False, "kind": "new_game", "game": "", "constraint": "product",
        "diagnosis": "Mine has 4 ratings.", "headline": "Build a one-thumb drag racing game.",
        "why": "It ranks 6 after 16 days. Mine has 4 ratings and 180 levels.", "evidence": ["F1", "F2"],
        "attributes": [dict(attribute) for _ in range(5)],
        "considered": [{"option": "Sell hints", "lost": "Too few players."}] * 3, "proof": "Stop under 500 views.", "strength": "weak",
    }
    return {"findings": [{"text": "A racer ranks 6.", "evidence": ["F1"]}] * 3, "move": dict(copy.deepcopy(base), **move)}


class MoveTests(unittest.TestCase):
    def test_a_supported_move_has_no_problems(self):
        self.assertEqual(market_report.problems(answer(), FACTS, PROFILES), [])
        self.assertEqual(market_report.problems(answer(kind="change_game", game="mine"), FACTS, PROFILES), [])

    def test_unsupported_moves_are_caught(self):
        bad = dict(answer()["move"]["attributes"][0], seen_in="It earns 90 dollars.")
        for move, expected in (
            ({"why": "It has 77 fans."}, "reason for the move uses numbers"),
            ({"diagnosis": "It has 55 players."}, "diagnosis uses numbers"),
            ({"considered": []}, "0 considered"),
            ({"kind": "business", "attributes": []}, "0 attributes instead of 3"),
            ({"evidence": []}, "cites nothing"),
            ({"attributes": [bad] * 5}, "Attribute 'Core play' uses numbers"),
            ({"attributes": []}, "0 attributes"),
            ({"kind": "change_game", "game": "other"}, "change_game for game 'other'"),
            ({"kind": "new_game", "game": "mine"}, "new_game for game 'mine'"),
        ):
            self.assertIn(expected, "; ".join(market_report.problems(answer(**move), FACTS, PROFILES)))

    def test_findings_are_never_about_our_own_games(self):
        report = dict(answer(), findings=[{"text": "Mine has 4 ratings.", "evidence": ["F2"]}] * 3)
        self.assertIn("owner's own games", "; ".join(market_report.problems(report, FACTS, PROFILES)))

    def test_the_card_carries_one_move_with_its_evidence(self):
        card = market_report.build_card(answer(), FACTS, {"mine": "Mine"}, None, NOW)
        self.assertEqual((card["move"]["kind"], card["move"]["game"], card["move"]["since"]), ("new_game", "", "2026-12-26"))
        self.assertEqual([s["label"] for s in card["move"]["sources"]], ["Racer", "Mine"])
        self.assertNotIn("suggestions", card)

    def test_a_kept_move_keeps_its_words_and_date(self):
        old = {"move": {"headline": "Old", "since": "2026-12-01"}}
        kept = answer(keep=True, headline="Reworded", why="99 reasons")
        self.assertEqual(market_report.problems(kept, FACTS, PROFILES, old["move"]), [])
        self.assertEqual(market_report.build_card(kept, FACTS, {}, old, NOW)["move"], old["move"])
        self.assertIn("numbers", "; ".join(market_report.problems(kept, FACTS, PROFILES)))


class OwnNumbersTests(unittest.TestCase):
    def test_our_own_funnel_is_described_by_its_real_numbers(self):
        game = {"name": "A", "apple_id": "1", "listing": {"ratings": 4}, "downloads": "100+", "rate": 4, "ceiling": 24,
                "videos": [{"views": 5, "published_at": "2026-12-25T01:00:00Z"}, {"views": 9, "published_at": "2026-12-24T01:00:00Z"}], "recent": ["2026-12-26 Submitted to Apple"]}
        rows = market_report.own_facts({"a": game, "b": dict(game, listing=None, downloads=None, videos=[], recent=[])}, 7)
        self.assertEqual([r["id"] for r in rows], ["F7", "F8", "F9", "F10"])
        self.assertIn("4 US App Store ratings. Android: Google Play shows 100+ downloads. Its 2 Shorts since 2026-12-24 have 14 views", rows[0]["text"])
        self.assertIn("Submitted to Apple", rows[1]["text"])
        self.assertIn("not found on the US App Store", rows[2]["text"])
        self.assertTrue(all(r["ours"] for r in rows))

    def test_the_public_download_band_is_read(self):
        page = '<div class="x">100+</div><div class="y">Downloads</div>'
        self.assertEqual(market.play_downloads("a.b", lambda _: page), "100+")
        self.assertIsNone(market.play_downloads("a.b", lambda _: "<p>nothing</p>"))

    def test_recent_work_keeps_the_date_and_first_line(self):
        commits = json.dumps([{"commit": {"author": {"date": "2026-12-26T01:00:00Z"}, "message": "Ship it\n\nmore"}}])
        done = type("Done", (), {"stdout": commits})
        self.assertEqual(market_report.recent_work("o/r", lambda *_, **__: done), ["2026-12-26 Ship it"])


class BreakoutTests(unittest.TestCase):
    def get(self, url):
        def game(app_id, maker, released):
            return {"wrapperType": "software", "trackId": app_id, "artistId": maker, "artistName": f"Maker {maker}",
                    "trackName": f"Game {app_id}", "releaseDate": released, "userRatingCount": 7, "averageUserRating": 4.5}
        if "/rss/customerreviews" in url:
            return json.dumps({"feed": {}})
        if "/rss/" in url:
            ids = [1, 2, 3] if "genre=7013/" in url else []
            return json.dumps({"feed": {"entry": [{"id": {"attributes": {"im:id": str(i)}}} for i in ids]}})
        if "entity=software" in url:
            big = [game(100 + n, 20, "2020-01-01T00:00:00Z") for n in range(9)]
            return json.dumps({"results": [game(2, 10, "2026-12-01T00:00:00Z")] + big})
        if "lookup" in url:
            return json.dumps({"results": [game(1, 30, "2019-01-01T00:00:00Z"), game(2, 10, "2026-12-01T00:00:00Z"),
                                           game(3, 20, "2026-11-01T00:00:00Z")]})
        return "<span>No Ads</span> <span>$3.99</span>"

    def test_only_new_games_count_and_small_makers_come_first(self):
        found = market.breakouts(NOW, self.get)
        self.assertEqual([g["name"] for g in found["games"]], ["Game 2", "Game 3"])
        self.assertEqual(found["genres"], {"Racing": {"ranked": 3, "new": 2, "small": 1}})
        rows = []
        market._add_breakouts(lambda text, *_: rows.append(text), found, "2026-12-26")
        self.assertIn("2 of the 3 games", rows[0])
        self.assertIn("Out for 25 days, it ranks 2 in Racing", rows[1])
        self.assertIn("No Ads $3.99", rows[1])


if __name__ == "__main__":
    unittest.main()
