"""覆盖两路回调的时序、并发取消、断点恢复与书签版本冲突。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import permutations
import json
from threading import Barrier
import unittest

from cases.reader import (Bookmark, Lesson, ProgressConflict, ProgressStore, Reader,
                          Step, Ticket, example_lesson, scenario)


class ReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.course = example_lesson()
        self.store = ProgressStore(self.course)
        self.reader = Reader(self.course, self.store)

    def start(self) -> Ticket:
        for lane in ("motion", "voice"):
            self.assertTrue(self.reader.ready(self.reader.ticket(lane)))
        return self.reader.ticket("clock")

    def test_both_orders_wait_for_both_lanes_and_deduplicate(self) -> None:
        for first, second in permutations(("motion", "voice")):
            reader = Reader(self.course, self.store)
            ticket = reader.ticket(first)
            self.assertTrue(reader.ready(ticket))
            self.assertFalse(reader.ready(ticket))
            self.assertEqual(reader.snapshot().phase, "loading")
            with self.assertRaises(ValueError):
                reader.ticket("clock")
            self.assertTrue(reader.ready(reader.ticket(second)))
            self.assertEqual(reader.snapshot().phase, "playing")
            self.assertFalse(reader.ready(reader.ticket("clock")))

    def test_delayed_ready_and_failure_do_not_cross_steps(self) -> None:
        old = [self.reader.ticket(lane) for lane in ("motion", "voice")]
        self.reader.move(1)
        before = self.reader.snapshot()
        for ticket in old:
            self.assertTrue(ticket.cancelled)
            self.assertFalse(self.reader.ready(ticket))
            self.assertFalse(self.reader.fail(ticket, "过期失败"))
        self.assertEqual(self.reader.snapshot(), before)

    def test_returning_to_same_step_never_revives_an_old_ticket(self) -> None:
        old = self.reader.ticket("voice")
        self.reader.move(2)
        self.reader.move(0)
        self.assertFalse(self.reader.ready(old))
        self.assertTrue(self.reader.ready(self.reader.ticket("voice")))

    def test_numeric_generation_cannot_replace_identity(self) -> None:
        peer = Reader(self.course, self.store)
        same_generation = peer.ticket("motion")
        self.assertEqual(same_generation.generation, self.reader.snapshot().generation)
        self.assertFalse(self.reader.ready(same_generation))
        self.assertFalse(self.reader.ready(Ticket("motion", same_generation.generation)))
        self.assertFalse(self.reader.snapshot().ready)

    def test_ready_while_paused_only_prepares_playback(self) -> None:
        self.reader.pause()
        for lane in ("voice", "motion"):
            self.reader.ready(self.reader.ticket(lane))
        self.assertEqual(self.reader.snapshot().phase, "paused")
        with self.assertRaises(ValueError):
            self.reader.ticket("clock")
        self.reader.resume()
        self.assertEqual(self.reader.snapshot().phase, "playing")

    def test_pause_invalidates_clock_but_keeps_media(self) -> None:
        clock = self.start()
        voice = self.reader.ticket("voice")
        self.reader.advance(clock, 2000)
        self.reader.pause()
        self.assertTrue(clock.cancelled)
        self.assertFalse(voice.cancelled)
        self.reader.resume()
        self.assertFalse(self.reader.advance(clock, 5000))
        self.assertEqual(self.reader.snapshot().position_ms, 2000)
        self.assertTrue(self.reader.advance(self.reader.ticket("clock"), 3000))

    def test_monotone_absolute_positions_and_exact_completion(self) -> None:
        clock = self.start()
        self.assertTrue(self.reader.advance(clock, 1000))
        for time in (1000, 500, 0):
            self.assertFalse(self.reader.advance(clock, time))
        for time in (-1, 6001, True, 0.25):
            with self.assertRaises(ValueError):
                self.reader.advance(clock, time)
        self.assertTrue(self.reader.advance(clock, 6000))
        self.assertTrue(clock.cancelled)
        self.assertFalse(self.reader.advance(clock, 6000))
        self.assertEqual(self.reader.snapshot().phase, "done")
        self.reader.save()
        reopened = Reader(self.course, self.store)
        self.assertEqual(reopened.snapshot().phase, "done")
        reopened.move(0)
        self.assertEqual(reopened.snapshot().position_ms, 0)

    def test_runtime_error_cancels_siblings_and_preserves_position(self) -> None:
        clock = self.start()
        self.reader.advance(clock, 2300)
        motion = self.reader.ticket("motion")
        voice = self.reader.ticket("voice")
        self.assertTrue(self.reader.fail(motion, "动画不可用"))
        self.assertTrue(all(t.cancelled for t in (motion, voice, clock)))
        self.assertFalse(self.reader.fail(voice, "晚到的另一条错误"))
        self.assertEqual(self.reader.snapshot().error, "动画不可用")
        self.reader.retry()
        self.assertEqual(self.reader.snapshot().error, "")
        self.assertFalse(self.reader.ready(motion))
        new_clock = self.start()
        self.assertFalse(self.reader.advance(new_clock, 0))
        self.assertEqual(self.reader.snapshot().position_ms, 2300)

    def test_concurrent_cancel_and_ready_cannot_restart_playback(self) -> None:
        voice = self.reader.ticket("voice")
        motion = self.reader.ticket("motion")
        gate = Barrier(3)

        def deliver(ticket: Ticket) -> None:
            gate.wait(timeout=5)
            self.reader.ready(ticket)

        def cancel() -> None:
            gate.wait(timeout=5)
            self.reader.cancel()

        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(deliver, voice), pool.submit(deliver, motion), pool.submit(cancel)]
            for future in futures:
                future.result(timeout=10)
        final = self.reader.snapshot()
        self.assertEqual(final.phase, "cancelled")
        self.assertFalse(final.ready)
        self.assertTrue(voice.cancelled and motion.cancelled)
        self.reader.retry()
        self.assertFalse(self.reader.ready(voice))
        self.assertFalse(self.reader.ready(motion))

    def test_invalid_navigation_never_cancels_the_current_step(self) -> None:
        ticket = self.reader.ticket("motion")
        before = self.reader.snapshot()
        for index in (-1, 3, True, 1.5):
            with self.assertRaises(ValueError):
                self.reader.move(index)
        self.assertEqual(self.reader.snapshot(), before)
        self.assertFalse(ticket.cancelled)

    def test_invalid_operations_preserve_state(self) -> None:
        before = self.reader.snapshot()
        for operation in (self.reader.save, self.reader.resume, self.reader.retry):
            with self.assertRaises(ValueError):
                operation()
        with self.assertRaises(ValueError):
            self.reader.fail(self.reader.ticket("motion"), "")
        self.assertEqual(self.reader.snapshot(), before)

    def test_restore_in_a_different_window_starts_paused(self) -> None:
        self.reader.move(2)
        self.reader.advance(self.start(), 3570)
        self.reader.pause()
        saved = self.reader.save()
        self.assertEqual(saved, Bookmark(2, 3570, 1))
        peer = Reader(self.course, self.store)
        self.assertEqual(peer.snapshot().phase, "paused")
        self.assertEqual(peer.snapshot().position_ms, 3570)
        peer.resume()
        self.assertEqual(peer.snapshot().phase, "loading")
        self.assertEqual(peer.snapshot().step, 2)
        self.assertFalse(peer.ready(self.reader.ticket("motion")))

    def test_version_conflict_preserves_local_position_and_stored_value(self) -> None:
        peer = Reader(self.course, self.store)
        peer.move(1)
        peer.pause()
        self.reader.pause()
        winner = peer.save()
        local = self.reader.snapshot()
        with self.assertRaises(ProgressConflict):
            self.reader.save()
        self.assertEqual(self.reader.snapshot(), local)
        self.assertEqual(self.store.load(self.course), winner)
        self.reader.restore()
        self.assertEqual(self.reader.snapshot().step, 1)
        self.assertEqual(self.reader.save().version, 2)

    def test_two_writers_racing_from_one_version_do_not_overwrite(self) -> None:
        second = Reader(self.course, self.store)
        self.reader.pause()
        second.move(1)
        second.pause()
        gate = Barrier(2)

        def save(window: Reader) -> Bookmark | None:
            gate.wait(timeout=5)
            try:
                return window.save()
            except ProgressConflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, (self.reader, second)))
        self.assertEqual(results.count(None), 1)
        self.assertIn(self.store.load(self.course), results)
        self.assertEqual(self.store.load(self.course).version, 1)

    def test_new_edition_or_changed_order_cannot_reuse_old_offsets(self) -> None:
        for change in ({"revision": 2}, {"key": "other"}, {"steps": self.course.steps[::-1]}):
            other_book = replace(self.course, **change)
            with self.assertRaises(ValueError):
                Reader(other_book, self.store)
            with self.assertRaises(ValueError):
                self.store.save(other_book, 0, 0, 0)
        self.assertEqual(self.store.load(self.course), Bookmark(0, 0, 0))

    def test_bad_progress_or_lesson_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Lesson("empty", 1, ())
        with self.assertRaises(ValueError):
            Lesson("duplicate", 1, self.course.steps[:1] * 2)
        with self.assertRaises(ValueError):
            Step("s", "示例", 0)
        for index, pos in ((-1, 0), (3, 0), (0, 6001), (2, -1), (1, False)):
            with self.assertRaises(ValueError):
                self.store.save(self.course, 0, index, pos)
        self.assertEqual(self.store.load(self.course).version, 0)


class ScenarioTests(unittest.TestCase):
    def test_two_late_events_and_restore_after_conflict(self) -> None:
        path = ["next", "late", "late"]
        view = scenario(path)
        self.assertEqual(view["facts"], scenario(["next"])["facts"])
        self.assertIn("语音", view["timeline"][-2])
        self.assertIn("动画", view["timeline"][-1])
        path += ["voice", "motion", "tick", "pause", "other", "save"]
        self.assertEqual(scenario(path)["state"], "进度冲突")
        restored = scenario(path + ["restore"])
        self.assertEqual(restored["state"], "已暂停")
        self.assertEqual(restored["facts"][0]["name"], "第3步")

    def test_visible_actions_across_error_playback_and_restore(self) -> None:
        playing = ["voice", "motion"]
        paths = [[], ["voice"], ["motion"], ["next"], ["next", "next"], ["fail"],
                 ["fail", "late"], ["pause"], playing, playing + ["cancel"],
                 playing + ["finish"], playing + ["finish", "save"], ["pause", "other", "save"],
                 ["next", "voice", "motion", "pause", "save"], ["next", "voice", "motion"]]
        actions = set()
        for path in paths:
            view = scenario(path)
            self.assertTrue(1 <= len(view["actions"]) <= 6)
            self.assertEqual(view, json.loads(json.dumps(view)))
            self.assertLessEqual(len(view["summary"]), 92)
            for button in view["actions"]:
                action = button["id"]
                actions.add(action)
                extended = path + [action]
                result = scenario(extended)
                self.assertEqual(result, scenario(extended))
                self.assertTrue(all(len(row) <= 60 for row in result["timeline"]))
        self.assertEqual(actions, {"voice", "motion", "late", "next", "back", "pause", "resume",
                                   "cancel", "tick", "finish", "fail", "retry", "save", "other",
                                   "restore", "repeat"})

    def test_hidden_unknown_and_out_of_range_events(self) -> None:
        for seq in (None, "motion", [[]], [1], ["tick"], ["back"], ["unknown"],
                    ["pause", "restore"], ["voice", "voice"], ["pause", "resume"] * 33):
            with self.assertRaises(ValueError):
                scenario(seq)
        last = scenario(["pause", "resume"] * 32)
        self.assertEqual(len(last["timeline"]), 6)
        self.assertEqual(last["actions"], [])


if __name__ == "__main__":
    unittest.main()
