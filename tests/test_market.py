import json
import unittest
from datetime import datetime, timezone

from engine import market

NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)


def game(name, ratings=100, updated="2026-12-20", genres=("Puzzle",)):
    return {"name": name, "genres": list(genres), "ratings": ratings, "stars": 4.5, "version": "1", "updated": updated, "notes": "New levels."}


def day(date="2026-12-26", grossing=("1", "2"), offers=None, ratings=100):
    return {
        "date": date, "charts": {"grossing": list(grossing), "free": ["2"]}, "rivals": {"mine": ["3"]},
        "games": {i: game(n, ratings) for i, n in (("1", "Alpha"), ("2", "Beta"), ("3", "Rival"))},
        "offers": offers or {"1": [["Starter Pack", "$1.99"]], "2": [], "3": [["Remove Ads", "$2.99"]]},
        "reviews": {"3": [{"stars": 1, "text": "Too many ads"}, {"stars": 5, "text": "Love it"}]}, "news": [],
    }


class OfferTests(unittest.TestCase):
    def test_reads_each_item_once_from_a_store_page(self):
        row = "<div><span>No Ads</span> <span>$2.99</span> </div>"
        page = row + row + "<div><span>Tom &amp; Co Pack</span> <span>$1,000.00</span></div><span>Size</span> <span>20 MB</span>"
        self.assertEqual(market.offers("1", lambda url: page), [["No Ads", "$2.99"], ["Tom & Co Pack", "$1,000.00"]])

    def test_offer_kinds(self):
        for name, kind in (
            ("No Ads", "ad removal"), ("Remove ADs", "ad removal"), ("Ad Removal", "ad removal"),
            ("Weekly Subscription", "a pass, membership or subscription"), ("10 Hints", "hints or solutions"),
            ("Welcome Offer", "a starter pack or limited offer"), ("Bag of Coins", "in-game currency"),
        ):
            self.assertTrue(market.sells([[name, "$1"]], kind), name)
        self.assertFalse(market.sells([["Shadow Loads", "$1"]], "ad removal"))


class FactTests(unittest.TestCase):
    def text(self, *args):
        return "\n".join(f["text"] for f in market.facts(*args))

    def test_facts_are_counted_and_numbered(self):
        facts = market.facts(day())
        self.assertEqual([f["id"] for f in facts], [f"F{n}" for n in range(1, len(facts) + 1)])
        self.assertTrue(all(f["url"].startswith("https://") for f in facts))
        text = self.text(day())
        self.assertIn("At least 1 of the 2 top-grossing games checked sell a starter pack or limited offer.", text)
        self.assertIn("At least 1 of 1 close rivals of mine sell ad removal: Rival.", text)
        self.assertIn("1 of the last 2 reviews of Rival gave 1 or 2 stars. Examples: Too many ads", text)
        self.assertNotIn("At least 0", text)

    def test_changes_since_an_earlier_day(self):
        before = day("2026-12-19", grossing=("2", "1"), offers={"1": [], "2": [], "3": []}, ratings=90)
        text = self.text(day(), before)
        self.assertIn("Alpha moved from 2 to 1 on the top-grossing games chart since 2026-12-19. It was updated on 2026-12-20", text)
        self.assertIn("newly lists: Starter Pack $1.99", text)
        self.assertIn("It gained 10 ratings since 2026-12-19", text)

    def test_a_new_chart_entry_is_named(self):
        self.assertIn("Alpha entered at 1", self.text(day(), day("2026-12-19", grossing=("2",))))


class SourceTests(unittest.TestCase):
    def test_rivals_are_the_most_rated_games_and_never_our_own(self):
        found = [{"trackId": n, "genres": ["Games"], "userRatingCount": n} for n in range(1, 9)]
        found.append({"trackId": 99, "genres": ["Utilities"], "userRatingCount": 999})
        self.assertEqual(market.rival_ids(["x"], "8", lambda url: json.dumps({"results": found})), ["7", "6", "5", "4", "3"])

    def test_only_recent_news_is_kept_and_a_dead_feed_is_skipped(self):
        def item(title, when):
            return f"<item><title><![CDATA[{title}]]></title><link>https://n/{title}</link><pubDate>{when}</pubDate><description>&lt;p&gt;Body&lt;/p&gt;</description></item>"

        def get(url):
            if url == "dead":
                raise OSError("down")
            return item("New", "Thu, 24 Dec 2026 13:02:00 +0000") + item("Old", "Thu, 01 Oct 2026 13:02:00 +0000")
        items = market.news(NOW, {"Dead": "dead", "Live": "live"}, get)
        self.assertEqual([(i["title"], i["text"], i["url"]) for i in items], [("New", "Body", "https://n/New")])
