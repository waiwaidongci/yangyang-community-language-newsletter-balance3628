"""Incremental single-notice revisions: overlays, staleness rationale and replay."""
from concurrent.futures import ThreadPoolExecutor
import time
import unittest

from service.domain import feeds, revisions
from service.errors import ServiceError
from tests.test_domain_workflow import Workbench


REVISION_ES = {
    "feed": "morning-feed",
    "notice": "bus-change",
    "revision": "bus-es-reroute-1",
    "recorded_at": 1796680100,
    "deadline": 1796687500,
    "reroute_stops": ["Plaza Norte", "Mercado Central"],
    "editions": [
        {"language": "es", "words": 42, "cleared": True, "reference": "draft-es-r2"}
    ],
}


class RevisionTests(Workbench):
    def revise(self, **changes):
        return self.app.dispatch("submit-notice-revision", REVISION_ES | changes)[0]

    def version(self):
        with self.app.storage.connection() as db:
            return feeds.active(db)["version"]

    def test_revision_does_not_mint_a_feed_publication(self):
        self.start()
        before = self.version()
        result = self.revise()
        after = self.version()
        self.assertEqual(after, before)
        self.assertEqual(result["sequence"], 1)
        self.assertEqual(result["editions"], {"es": {"words": 42, "cleared": True,
                                                      "reference": "draft-es-r2"}})
        self.assertEqual(result["reroute_stops"], ["Plaza Norte", "Mercado Central"])

    def test_same_revision_retry_returns_first_result_and_creates_no_extra_row(self):
        self.start()
        first = self.revise()
        replay = self.app.dispatch("submit-notice-revision", REVISION_ES, "retry-key")[0]
        again = self.app.dispatch("submit-notice-revision", REVISION_ES, "retry-key")[0]
        self.assertEqual(replay, first)
        self.assertEqual(again, first)
        with self.app.storage.connection() as db:
            count = db.execute("SELECT count(*) FROM notice_revisions").fetchone()[0]
            publications = db.execute("SELECT count(*) FROM feed_publications").fetchone()[0]
        self.assertEqual(count, 1)
        self.assertEqual(publications, 1)

    def test_same_revision_id_with_other_content_is_conflict(self):
        self.start()
        self.revise()
        with self.assertRaises(ServiceError) as failure:
            self.revise(deadline=1796687600)
        self.assertEqual(failure.exception.code, "revision_conflict")

    def test_unknown_feed_and_unknown_notice_are_rejected(self):
        self.start()
        with self.assertRaises(ServiceError) as failure:
            self.revise(feed="missing-feed")
        self.assertEqual(failure.exception.code, "feed_unknown")
        with self.assertRaises(ServiceError) as failure:
            self.revise(notice="no-such-notice")
        self.assertEqual(failure.exception.code, "notice_unknown")

    def test_revision_capture_time_cannot_move_backwards(self):
        self.start()
        self.revise()
        with self.assertRaises(ServiceError) as failure:
            self.revise(revision="bus-es-reroute-2", recorded_at=1796680050)
        self.assertEqual(failure.exception.code, "revision_clock")

    def test_validation_rejects_duplicate_languages_and_bad_stops(self):
        self.start()
        bad_editions = REVISION_ES | {"editions": [
            {"language": "es", "words": 42, "cleared": True, "reference": "a"},
            {"language": "ES", "words": 42, "cleared": True, "reference": "b"},
        ]}
        with self.assertRaises(ServiceError) as failure:
            self.app.dispatch("submit-notice-revision", bad_editions)
        self.assertEqual(failure.exception.status, 422)
        with self.assertRaises(ServiceError) as failure:
            self.revise(revision="bus-es-reroute-2", reroute_stops=["same", "same"])
        self.assertEqual(failure.exception.status, 422)

    def test_sixteen_concurrent_submissions_apply_once(self):
        self.start()

        def attempt(_):
            return self.app.dispatch("submit-notice-revision", REVISION_ES, "concurrent-key")

        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=16) as pool:
            outcomes = list(pool.map(attempt, range(16)))
        elapsed = time.perf_counter() - started
        self.assertEqual({result["sequence"] for result, _ in outcomes}, {1})
        self.assertEqual(sum(not replayed for _, replayed in outcomes), 1)
        with self.app.storage.connection() as db:
            rows = db.execute("SELECT count(*) FROM notice_revisions").fetchone()[0]
            publications = db.execute("SELECT count(*) FROM feed_publications").fetchone()[0]
        self.assertEqual(rows, 1)
        self.assertEqual(publications, 1)
        self.assertLess(elapsed, 1.6)

    def test_concurrent_distinct_keys_same_revision_id_settle_without_duplicates(self):
        self.start()

        def attempt(index):
            return self.app.dispatch("submit-notice-revision", REVISION_ES, f"key-{index}")

        with ThreadPoolExecutor(max_workers=16) as pool:
            outcomes = list(pool.map(attempt, range(16)))
        # Every call returns 200 with the same single revision; racing writers lose the
        # UNIQUE constraint race transparently instead of minting duplicate source rows.
        self.assertEqual({result["sequence"] for result, _ in outcomes}, {1})
        self.assertEqual({result["revision"] for result, _ in outcomes}, {"bus-es-reroute-1"})
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM notice_revisions").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM feed_publications").fetchone()[0], 1)


class MaterializationTests(Workbench):
    def setUp(self):
        super().setUp()
        self.start()
        self.app.dispatch("submit-notice-revision", REVISION_ES)

    def live_rows(self):
        with self.app.storage.connection() as db:
            active = feeds.active(db)
            return {row["id"]: row for row in revisions.materialize(
                db, active["feed"], feeds.rows(db, active["feed"]))}

    def test_overlay_patches_deadline_and_spanish_edition_only(self):
        rows = self.live_rows()
        bus = rows["bus-change"]
        self.assertEqual(bus["deadline"], 1796687500)
        self.assertEqual(bus["editions"]["es"]["reference"], "draft-es-r2")
        # The old English edition stays in the library, untouched and independently readable.
        self.assertEqual(bus["editions"]["en"],
                         {"words": 30, "cleared": True, "reference": "draft-en"})
        self.assertEqual(bus["sources"]["superseded_editions"], ["en"])
        self.assertEqual(bus["sources"]["reroute_stops"], ["Plaza Norte", "Mercado Central"])

    def test_unrevised_notices_remain_available_after_three_single_notice_revisions(self):
        for number in range(2, 4):
            self.app.dispatch("submit-notice-revision", REVISION_ES | {
                "revision": f"bus-es-reroute-{number}",
                "recorded_at": 1796680100 + number,
                "deadline": 1796687500 + number,
                "reroute_stops": ["Plaza Norte", f"Parada {number}"],
            })
        rows = self.live_rows()
        self.assertEqual(rows["bus-change"]["sources"]["revision_sequence"], 3)
        for untouched in ("hall-reopen", "old-sign"):
            self.assertEqual(rows[untouched]["sources"]["revision"], None)
            self.assertTrue(rows[untouched]["editions"])
        # Base feed rows themselves were never rewritten.
        with self.app.storage.connection() as db:
            base = next(row for row in feeds.rows(db, "morning-feed") if row["id"] == "bus-change")
        self.assertEqual(base["deadline"], 1796687200)
        self.assertEqual(base["editions"]["en"]["reference"], "draft-en")

    def test_inspect_action_shows_base_and_full_revision_chain(self):
        detail = self.app.dispatch("inspect-notice-revisions",
                                   {"feed": "morning-feed", "notice": "bus-change"})[0]
        self.assertEqual(detail["base"]["deadline"], 1796687200)
        self.assertEqual([entry["sequence"] for entry in detail["revisions"]], [1])
        self.assertEqual(detail["current"]["revision"], "bus-es-reroute-1")

    def test_inspect_unknown_notice_is_404(self):
        with self.assertRaises(ServiceError) as failure:
            self.app.dispatch("inspect-notice-revisions",
                              {"feed": "morning-feed", "notice": "ghost"})
        self.assertEqual(failure.exception.code, "notice_unknown")


if __name__ == "__main__":
    unittest.main()
