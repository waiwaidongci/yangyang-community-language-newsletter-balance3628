"""Performance envelope for concurrent revision submission and planning.

The service must absorb a 16-way concurrent burst of the same revision batch:
every call succeeds, no extra source version is created, the first response is
replayed, P95 latency stays within 1.6 seconds and peak RSS within 112 MiB.
"""
from concurrent.futures import ThreadPoolExecutor
import resource
import time
import unittest

from service.domain import feeds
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
P95_BUDGET_SECONDS = 1.6
MEMORY_BUDGET_MIB = 112


class RevisionPerformanceTests(Workbench):
    def percentile(self, values, fraction):
        ordered = sorted(values)
        index = min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))
        return ordered[index]

    def test_sixteen_way_burst_meets_latency_and_memory_budget(self):
        self.start()

        def attempt(_):
            started = time.perf_counter()
            result, replayed = self.app.dispatch(
                "submit-notice-revision", REVISION_ES, "burst-key")
            return time.perf_counter() - started, result, replayed

        with ThreadPoolExecutor(max_workers=16) as pool:
            outcomes = list(pool.map(attempt, range(16)))
        latencies = [item[0] for item in outcomes]
        self.assertEqual(sum(not item[2] for item in outcomes), 1)
        self.assertTrue(all(item[1]["sequence"] == 1 for item in outcomes))
        first_response = next(item[1] for item in outcomes if not item[2])
        self.assertTrue(all(item[1] == first_response for item in outcomes))
        self.assertLessEqual(self.percentile(latencies, 0.95), P95_BUDGET_SECONDS)
        peak_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        self.assertLessEqual(peak_kib / 1024, MEMORY_BUDGET_MIB)
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM notice_revisions").fetchone()[0], 1)
            self.assertEqual(feeds.active(db)["version"], 1)

    def test_repeated_batches_replay_without_new_versions(self):
        self.start()
        durations = []
        for batch in range(8):
            key = f"batch-{batch}"
            payload = REVISION_ES | {"revision": f"bus-es-reroute-{batch + 1}",
                                     "recorded_at": 1796680100 + batch,
                                     "deadline": 1796687500 + batch}
            with ThreadPoolExecutor(max_workers=16) as pool:
                def attempt(_, body=payload, idem=key):
                    started = time.perf_counter()
                    result, replayed = self.app.dispatch("submit-notice-revision", body, idem)
                    return time.perf_counter() - started, result, replayed
                outcomes = list(pool.map(attempt, range(16)))
            durations.extend(item[0] for item in outcomes)
            self.assertEqual(sum(not item[2] for item in outcomes), 1)
        self.assertLessEqual(self.percentile(durations, 0.95), P95_BUDGET_SECONDS)
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM notice_revisions").fetchone()[0], 8)
            self.assertEqual(feeds.active(db)["version"], 1)
