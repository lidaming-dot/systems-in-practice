"""观测站的时序、补录、重复与异常输入测试。"""

import math
import unittest
from concurrent.futures import ThreadPoolExecutor

from cases.weather import BatchConflict, Outcome, Sample, Station, scenario


class StationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.station = Station(100, max_age=10)
        self.first = Sample("A", 100, 20.0)
        self.station.receive(self.first)

    def test_real_time_disappears_during_disconnect(self) -> None:
        self.station.disconnect()
        self.assertIsNone(self.station.snapshot().live)
        with self.assertRaises(ValueError):
            self.station.receive(Sample("B", 100, 10))
        self.assertEqual(self.station.snapshot().batches, 1)
        self.assertEqual(self.station.record("A").sample, self.first)

    def test_backfill_while_down_is_only_history(self) -> None:
        self.station.disconnect()
        result = self.station.receive(Sample("B", 98, 18.0), backfill=True)
        self.assertEqual(result, Outcome.HISTORY)
        self.assertEqual(self.station.record("B").received_at, 100)
        self.assertIsNone(self.station.snapshot().live)

    def test_reconnect_requires_a_newer_observation(self) -> None:
        self.station.disconnect()
        self.station.tick(3)
        self.station.connect()
        self.assertIsNone(self.station.snapshot().live)
        self.assertEqual(self.station.receive(Sample("B", 102, 18.5)), Outcome.HISTORY)
        self.assertIsNone(self.station.snapshot().live)
        self.assertEqual(self.station.receive(Sample("C", 103, 21.5)), Outcome.LIVE)
        self.assertEqual(self.station.snapshot().live.batch, "C")

    def test_two_fast_reconnections_do_not_revive_same_minute_reading(self) -> None:
        for _ in range(2):
            self.station.disconnect()
            self.station.connect()
        self.assertEqual(self.station.receive(Sample("B", 100, 20.5)), Outcome.HISTORY)
        self.assertIsNone(self.station.snapshot().live)

    def test_age_boundary_uses_sample_time_not_arrival(self) -> None:
        fresh = Station(200, max_age=10)
        self.assertEqual(fresh.receive(Sample("A", 190, 20)), Outcome.LIVE)
        self.assertIsNotNone(fresh.snapshot().live)
        fresh.tick(1)
        self.assertIsNone(fresh.snapshot().live)
        self.assertEqual(fresh.receive(Sample("B", 189, 18)), Outcome.HISTORY)

    def test_recent_backfill_cannot_be_reclassified_as_live_by_retry(self) -> None:
        self.station.tick(1)
        sample = Sample("B", 101, 21.0)
        self.assertEqual(self.station.receive(sample, backfill=True), Outcome.HISTORY)
        self.assertEqual(self.station.receive(sample), Outcome.DUPLICATE)
        self.assertEqual(self.station.snapshot().live, self.first)
        self.assertEqual(self.station.record("B").outcome, Outcome.HISTORY)

    def test_same_id_changed_content_is_a_conflict_not_a_duplicate(self) -> None:
        before = self.station.snapshot()
        for sample in (Sample("A", 100, 25), Sample("A", 99, 20)):
            with self.assertRaises(BatchConflict):
                self.station.receive(sample)
        self.assertEqual(self.station.snapshot(), before)
        self.assertEqual(self.station.record("A").sample, self.first)

    def test_delayed_and_same_time_batches_do_not_push_live_back(self) -> None:
        self.station.tick(5)
        latest = Sample("B", 105, 22.0)
        self.station.receive(latest)
        for sample in (Sample("C", 103, 10.0), Sample("D", 105, 11.0)):
            self.assertEqual(self.station.receive(sample), Outcome.HISTORY)
        self.assertEqual(self.station.snapshot().live, latest)
        self.assertEqual(self.station.snapshot().batches, 4)

    def test_retry_does_not_extend_freshness(self) -> None:
        self.station.tick(11)
        self.assertEqual(self.station.receive(self.first), Outcome.DUPLICATE)
        self.assertEqual(self.station.record("A").received_at, 100)
        self.assertIsNone(self.station.snapshot().live)

    def test_future_sample_and_invalid_fields_leave_no_record(self) -> None:
        with self.assertRaises(ValueError):
            self.station.receive(Sample("B", 101, 25))
        self.assertIsNone(self.station.record("B"))
        for temp in (True, "20", math.inf, -math.inf, math.nan):
            with self.subTest(temp=temp), self.assertRaises(ValueError):
                Sample("C", 100, temp)
        with self.assertRaises(ValueError):
            Sample(" ", 100, 20)
        for step in (True, -1, 2.5):
            with self.assertRaises(ValueError):
                self.station.tick(step)
        self.assertEqual(self.station.snapshot().now, 100)

    def test_concurrent_same_batch_only_stored_once(self) -> None:
        self.station.tick(1)
        recent = Sample("B", 101, 20.5)
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(self.station.receive, [recent] * 40))
        self.assertEqual(results.count(Outcome.LIVE), 1)
        self.assertEqual(self.station.snapshot().duplicates, 39)
        self.assertEqual(self.station.snapshot().batches, 2)

    def test_permuted_batches_always_end_at_latest(self) -> None:
        samples = [Sample(str(n), n, n / 4) for n in range(101, 111)]
        self.station.tick(10)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.station.receive, samples[::2] + samples[1::2]))
        self.assertEqual(self.station.snapshot().live, samples[-1])
        self.assertEqual(self.station.snapshot().batches, 11)

    def test_zero_age_and_day_rollover(self) -> None:
        station = Station(1439, max_age=0)
        station.receive(Sample("a", 1439, 0))
        station.tick(1)
        self.assertIsNone(station.snapshot().live)
        self.assertEqual(station.receive(Sample("b", 1440, -5)), Outcome.LIVE)


class WeatherReplayTests(unittest.TestCase):
    def test_outage_is_distinct_from_backfill_and_reconnection(self) -> None:
        for end in (1, 2, 3, 4):
            view = scenario(["pause", "backfill", "duplicate", "link"][:end])
            self.assertEqual(view["facts"][0]["value"], "暂无")
        path = ["pause", "backfill", "duplicate", "recover", "late"]
        results = dict((f["name"], f["value"]) for f in scenario(path)["facts"])
        self.assertEqual(results["采样时刻"], "08:10")
        self.assertEqual(results["历史批次"], "4")
        self.assertEqual(results["重复到达"], "1")

    def test_only_valid_replay_actions(self) -> None:
        for events in (None, "pause", [False], [[]], ["link"], ["pause", "pause"],
                       ["wait", "wait"], ["duplicate"] * 65):
            with self.subTest(events=events), self.assertRaises(ValueError):
                scenario(events)
        self.assertEqual(scenario(["duplicate"] * 64)["actions"], [])
        self.assertEqual(scenario(["wait", "late"])["facts"][0]["value"], "暂无")


if __name__ == "__main__":
    unittest.main()
