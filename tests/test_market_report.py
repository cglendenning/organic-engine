import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as Obj

from engine import claude, market_report
from tests.test_market import day

NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
FACTS = [{"id": "F1", "text": "At least 4 of 5 rivals sell hints from $0.99.", "label": "Rivals", "url": "https://a", "app": "mine"}]
PROFILES = {"mine": {"profile": "Hints cost one ad. 180 levels.", "searches": ["line"], "version": "1", "read_at": NOW.isoformat()}}


def answer(**changes):
    base = {
        "findings": [{"text": "4 of 5 rivals sell hints.", "evidence": ["F1"]} for _ in range(3)],
        "move": {
            "keep": False, "kind": "change_game", "game": "mine", "constraint": "earnings",
            "diagnosis": "This game has 180 levels.", "headline": "Sell 10 hints for $1.99.",
            "why": "4 of 5 rivals sell hints.", "evidence": ["F1"],
            "attributes": [{"name": "Pack", "build": "Ten hints.", "seen_in": "4 of 5 rivals.", "evidence": ["F1"]}] * 3,
            "considered": [{"option": "New game", "lost": "Slower."}] * 3, "proof": "Stop if none sell.", "strength": "moderate",
        },
    }
    return dict(copy.deepcopy(base), **changes)


class Store:
    def __init__(self):
        self.saved, self.cards = {}, []

    def read(self, name):
        return copy.deepcopy(self.saved.get(name))

    def write(self, name, record):
        self.saved[name] = json.loads(json.dumps(record))

    def publish_card(self, card):
        self.cards.append(copy.deepcopy(card))


class Client:
    """Stands in for the Claude SDK and answers every batch with the next prepared answer."""

    def __init__(self, answers, input_tokens=1000):
        self.answers, self.sent, self.status, self.input_tokens = list(answers), [], "ended", input_tokens
        self.messages = Obj(
            count_tokens=lambda **_: Obj(input_tokens=self.input_tokens),
            batches=Obj(create=self.create, retrieve=lambda _: Obj(processing_status=self.status), results=self.results))

    def create(self, requests):
        self.sent.append(requests)
        return Obj(id=f"batch-{len(self.sent)}")

    def results(self, _):
        reply = self.answers.pop(0)
        for item in self.sent[-1]:
            message = Obj(stop_reason="end_turn", usage=Obj(input_tokens=1000, output_tokens=100),
                          content=[Obj(type="thinking"), Obj(type="text", text=json.dumps(reply))])
            yield Obj(custom_id=item["custom_id"], result=Obj(type="succeeded", message=message))


class ReportTests(unittest.TestCase):
    def make(self, answers, store=None, **client):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        registry = Path(folder.name, "apps.json")
        registry.write_text(json.dumps({"apps": {"mine": {"name": "Mine", "app_store_id": "9", "bot": {"repo": "me/mine"}}}}))
        self.store, self.client, self.log = store or Store(), Client(answers, **client), []
        return market_report.Report(
            registry, self.store, claude.Claude(self.client), collect=lambda *_: day(),
            listings=lambda ids: {"9": {"version": "1", "ratings": 4}}, code=lambda repo: "class Game {}",
            downloads=lambda _: "100+", recent=lambda _: [], log=self.log.append)

    def finish(self, report, now=NOW):
        return market_report.run(report, minutes=5, clock=lambda: now, sleep=lambda _: None)

    def good(self):
        return answer(
            findings=[{"text": "Games sell starter packs.", "evidence": ["F3"]}] * 3,
            move=dict(answer()["move"], diagnosis="Players pay nothing.", why="A rival sells ad removal.", evidence=["F5"],
                      attributes=[dict(answer()["move"]["attributes"][0], seen_in="A rival.", evidence=["F5"])] * 3))

    def test_reads_the_game_then_publishes_one_card_a_day(self):
        report = self.make([{"profile": "Hints cost one ad.", "searches": ["line"]}, self.good()])
        self.assertEqual(self.finish(report), "done")
        card = self.store.cards[-1]
        self.assertEqual((card["date"], len(card["findings"]), card["note"]), ("2026-12-26", 3, ""))
        self.assertEqual(card["move"]["headline"], "Sell 10 hints for $1.99.")
        self.assertTrue(card["move"]["sources"][0]["url"].startswith("https://"))
        self.assertEqual(self.finish(report), "done")
        self.assertEqual(len(self.client.sent), 2)

    def test_spending_is_reserved_first_and_settled_to_what_was_used(self):
        report = self.make([{"profile": "p", "searches": ["line"]}, self.good()])
        self.finish(report)
        self.assertAlmostEqual(self.store.saved["state"]["budget"]["spent"], 2 * claude.cost(1000, 100))

    def test_never_sends_a_request_that_could_pass_the_cap(self):
        store = Store()
        store.saved["state"] = {"budget": {"month": "2026-12", "spent": 14.95}}
        report = self.make([], store)
        self.assertEqual(self.finish(report), "capped")
        self.assertEqual(self.client.sent, [])
        self.assertIn("cap", self.store.cards[-1]["note"])

    def test_a_new_month_starts_a_new_budget(self):
        self.assertEqual(claude.month_budget({"month": "2026-11", "spent": 14.0}, NOW), {"month": "2026-12", "spent": 0.0})

    def test_an_unfinished_batch_is_picked_up_by_the_next_run(self):
        report = self.make([{"profile": "p", "searches": ["line"]}, self.good()])
        report.step(NOW)
        self.client.status = "in_progress"
        self.assertEqual(report.step(NOW), "waiting")
        self.client.status = "ended"
        again = self.make([], self.store)
        again.writer = report.writer
        self.assertEqual(self.finish(again), "done")

    def test_an_unsupported_report_is_retried_then_the_last_card_stays(self):
        bad = answer(findings=[{"text": "99 games win.", "evidence": ["F1"]}] * 3)
        report = self.make([{"profile": "p", "searches": ["line"]}, bad, bad])
        report.state["card"] = {"date": "2026-12-25", "generated_at": "", "note": "", "findings": [], "move": None}
        with self.assertRaises(RuntimeError):
            self.finish(report)
        self.assertEqual(len(self.client.sent), 3)
        self.assertEqual(self.store.cards[-1]["date"], "2026-12-25")
        self.assertIn("tries again", self.store.cards[-1]["note"])


class EvidenceTests(unittest.TestCase):
    def test_a_supported_report_has_no_problems(self):
        self.assertEqual(market_report.problems(answer(), FACTS, PROFILES), [])

    def test_made_up_numbers_facts_and_games_are_caught(self):
        for wrong, expected in (
            (answer(findings=[{"text": "7 of 5 sell hints.", "evidence": ["F1"]}] * 3), "numbers"),
            (answer(findings=[{"text": "Hints sell.", "evidence": ["F9"]}] * 3), "unknown facts"),
            (answer(findings=[{"text": "Hints sell.", "evidence": []}] * 3), "cites nothing"),
            (answer(findings=[]), "0 findings"),
            (answer(move=dict(answer()["move"], game="other")), "change_game for game 'other'"),
            (answer(move=dict(answer()["move"], keep=True, why="88 do.")), "numbers"),
        ):
            self.assertIn(expected, "; ".join(market_report.problems(wrong, FACTS, PROFILES)))


class ProfileTests(unittest.TestCase):
    def test_a_game_is_read_again_only_after_an_update_and_two_weeks(self):
        profile, later = PROFILES["mine"], NOW + timedelta(days=15)
        self.assertTrue(market_report.needs_profile(None, "1", NOW))
        self.assertFalse(market_report.needs_profile(profile, "2", NOW))
        self.assertFalse(market_report.needs_profile(profile, "1", later))
        self.assertTrue(market_report.needs_profile(profile, "2", later))

    def test_every_game_the_report_reads_can_be_found_on_the_app_store(self):
        apps = json.loads((Path(__file__).resolve().parents[1] / "apps.json").read_text(encoding="utf-8"))["apps"]
        read = {slug: cfg for slug, cfg in apps.items() if "bot" in cfg}
        self.assertTrue(read)
        for slug, cfg in read.items():
            self.assertRegex(market_report.apple_id(cfg) or "", r"^\d+$", slug)
