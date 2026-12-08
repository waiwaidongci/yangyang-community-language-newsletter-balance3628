"""Planning consequences of an incremental, Spanish-only transit revision."""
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


class RevisionPlanningTests(Workbench):
    def make_plan(self, **changes):
        return self.run_step(3, **changes)

    def test_original_layout_keeps_original_language_and_basis_after_revision(self):
        self.start()
        first = self.make_plan(plan_id="before-revision")
        self.run_step(4, plan_id="before-revision")
        self.app.dispatch("submit-notice-revision", REVISION_ES)
        shown = self.app.dispatch("inspect-proposal", {"plan_id": "before-revision"})[0]
        self.assertEqual(shown["options"], first["options"])
        chosen = shown["options"][0]["evidence"]["editions"][0]
        self.assertEqual(chosen["id"], "bus-change")
        self.assertEqual(chosen["language"], "es")
        self.assertEqual(chosen["reference"], "draft-es")
        self.assertEqual(shown["version"], 1)
        handoff = self.app.dispatch("inspect-handoff", {"handoff": "first-review"})[0]
        self.assertEqual(handoff["option"], first["options"][0])

    def test_new_plan_uses_revised_spanish_edition_and_records_basis(self):
        self.start()
        self.app.dispatch("submit-notice-revision", REVISION_ES)
        refreshed = self.make_plan(plan_id="after-revision", known_at=1796680120)
        bus = next(item for item in refreshed["options"][0]["evidence"]["editions"]
                   if item["id"] == "bus-change")
        self.assertEqual(bus["language"], "es")
        self.assertEqual(bus["reference"], "draft-es-r2")
        self.assertEqual(bus["deadline"], 1796687500)
        basis = refreshed["options"][0]["evidence"]["revision_basis"]["bus-change"]
        self.assertEqual(basis["basis"], "incremental_revision")
        self.assertEqual(basis["revision"], "bus-es-reroute-1")
        self.assertEqual(basis["superseded_editions"], ["en"])
        self.assertEqual(basis["reroute_stops"], ["Plaza Norte", "Mercado Central"])

    def test_old_english_edition_is_omitted_with_recorded_business_reason(self):
        self.start()
        self.app.dispatch("submit-notice-revision", REVISION_ES)
        refreshed = self.make_plan(plan_id="english-only", known_at=1796680120,
                              languages=["en"], required_topics=["transit"],
                              previous_coverage={"en": 12})
        # No Spanish candidate in an English-only request: the stale English text cannot
        # be silently reused, and the omission carries the business rationale.
        self.assertEqual(refreshed["status"], "no_match")
        self.assertEqual(refreshed["omissions"]["bus-change"], "edition_superseded_by_revision")

    def test_repeated_revision_request_does_not_change_saved_plan_digest(self):
        self.start()
        first = self.make_plan(plan_id="stable-plan")
        self.app.dispatch("submit-notice-revision", REVISION_ES)
        # Same plan request is still idempotent; revisions never rewrite stored evidence.
        self.assertEqual(self.make_plan(plan_id="stable-plan"), first)

    def test_three_single_notice_revisions_keep_other_notices_as_candidates(self):
        self.start()
        for number in range(1, 4):
            self.app.dispatch("submit-notice-revision", REVISION_ES | {
                "revision": f"bus-es-reroute-{number}",
                "recorded_at": 1796680100 + number,
                "deadline": 1796687500 + number,
                "reroute_stops": ["Plaza Norte", f"Parada {number}"],
            })
        refreshed = self.make_plan(plan_id="after-three", known_at=1796680200)
        ids = {item["id"] for item in refreshed["options"][0]["evidence"]["editions"]}
        self.assertEqual(ids, {"bus-change", "hall-reopen"})
        with self.app.storage.connection() as db:
            self.assertEqual(feeds.active(db)["version"], 1)
            chain = revisions.history_rows(db, "morning-feed", "bus-change")
        self.assertEqual([entry["sequence"] for entry in chain], [1, 2, 3])

    def test_feed_publication_history_is_unchanged_by_revision_burst(self):
        self.start()
        for number in range(1, 4):
            self.app.dispatch("submit-notice-revision", REVISION_ES | {
                "revision": f"bus-es-reroute-{number}",
                "recorded_at": 1796680100 + number,
                "deadline": 1796687500 + number,
            })
        history = self.app.dispatch("feed-publications", {})[0]
        self.assertEqual([entry["version"] for entry in history["releases"]], [1])
        self.assertEqual(history["active"]["version"], 1)

    def test_withdrawn_fact_still_excludes_revised_notice(self):
        self.start()
        self.app.dispatch("submit-notice-revision", REVISION_ES)
        self.app.dispatch("record-translation-clearance", {
            "fact_id": "bus-pull", "subject": "bus-change",
            "recorded_at": 1796680130, "effective_at": 1796680130,
            "state": {"verified_languages": [], "withdrawn": True}, "expected_event": 0,
        })
        refreshed = self.make_plan(plan_id="withdrawn-check", known_at=1796680140,
                              languages=["en", "es"], required_topics=["transit"],
                              previous_coverage={"en": 12, "es": 2})
        self.assertEqual(refreshed["omissions"]["bus-change"], "notice_withdrawn")
