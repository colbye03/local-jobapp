"""The posting-detail cache: what it saves, what it must never serve, and that losing it is harmless."""

import tempfile
import unittest
from pathlib import Path

import backup_northstar
import detail_cache
from test_ats_adapters import WORKDAY_ROBOTS, Clock, Net, Plan, context, workday, workday_detail, workday_posting


class Time:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


class DetailCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.time = Time()
        self.cache = detail_cache.DetailCache(self.temp.name, clock=self.time, ttl=3600, spread=0)

    def read(self, count=3, detail=None, **options):
        rows = [workday_posting(number) for number in range(1, count + 1)]
        net = Net([("robots.txt", WORKDAY_ROBOTS), ("/jobs", {"total": count, "jobPostings": rows}),
                   ("/job/", detail or (lambda url, _: workday_detail(int(url.rsplit("JR", 1)[1]))))])
        adapter, clock = workday(net, **options)
        run_context = context(net, clock)
        run_context.plan, run_context.detail_cache = Plan("data architect"), self.cache
        jobs, coverage = adapter.search(run_context)
        return jobs, coverage[adapter.name], len(net.urls("/job/"))

    def test_the_next_run_reuses_descriptions_and_still_lists_the_tenant(self):
        first, _, requested = self.read()
        self.assertEqual(requested, 3)
        second, coverage, requested = self.read()
        self.assertEqual((requested, coverage["details_reused"]), (0, 3))
        self.assertEqual([job["description"] for job in second], [job["description"] for job in first])
        self.assertEqual(coverage["requests"], 2, "robots.txt and the listing are still requested")

    def test_reused_descriptions_do_not_use_up_the_request_ceiling(self):
        self.read(count=2)
        jobs, coverage, requested = self.read(count=5, max_requests=5)
        self.assertEqual((requested, coverage["details_reused"]), (3, 2))
        self.assertFalse(any(job.get("description_incomplete") for job in jobs))

    def test_an_old_entry_is_requested_again(self):
        self.read(count=1)
        self.time.now += 3601
        self.assertEqual(self.read(count=1)[2], 1)

    def test_a_posting_that_left_the_listing_is_not_served_from_the_cache(self):
        self.read(count=3)
        jobs, _, _ = self.read(count=1)
        self.assertEqual(len(jobs), 1)

    def test_an_unusable_response_is_not_remembered(self):
        jobs, coverage, _ = self.read(count=1, detail={"errorCode": "temporarily unavailable"})
        self.assertEqual((jobs, coverage["failed_requests"]), ([], 1))
        jobs, _, requested = self.read(count=1)
        self.assertEqual((len(jobs), requested), (1, 1))

    def test_a_damaged_cache_file_is_ignored(self):
        Path(self.temp.name, detail_cache.DATABASE).write_bytes(b"not a database" * 100)
        jobs, _, requested = self.read(count=1)
        self.assertEqual((len(jobs), requested), (1, 1))

    def test_expiry_is_spread_so_entries_do_not_all_refresh_in_one_cycle(self):
        spread = detail_cache.DetailCache(self.temp.name, clock=self.time, ttl=100, spread=1000)
        lifetimes = {spread._lifetime(f"https://example.test/{n}") for n in range(20)}
        self.assertGreater(len(lifetimes), 15)
        self.assertTrue(all(100 <= value < 1100 for value in lifetimes))

    def test_backups_leave_the_cache_out(self):
        self.read(count=1)
        selected, excluded, _ = backup_northstar.collect(self.temp.name)
        self.assertIn(detail_cache.DATABASE, excluded)
        self.assertFalse(any(name.endswith(detail_cache.DATABASE) for name, _, _ in selected))


if __name__ == "__main__":
    unittest.main()
