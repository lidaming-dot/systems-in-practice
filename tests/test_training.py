"""验证回执、截止边界、并发提交和界面重放。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import unittest

from cases.training import AssignmentBox, Counts, DeadlinePassed, Receipt, scenario


class AssignmentBoxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.start = datetime(2026, 1, 2, 9, 0, tzinfo=timezone(timedelta(hours=8)))
        self.due = self.start + timedelta(minutes=5)
        self.box = AssignmentBox(frozenset({"甲", "乙"}), "教师", self.start, self.due, 12)

    def test_four_buckets_are_disjoint_and_exhaustive(self) -> None:
        self.assertEqual(self.box.counts("教师"), Counts(2, 0, 0, 0, 2))
        file = self.box.upload("甲", "U", "题.txt", b"one")
        self.assertEqual(self.box.counts("教师"), Counts(2, 0, 0, 1, 1))
        self.box.confirm("甲", file)
        self.box.confirm("甲", file)
        self.assertEqual(self.box.counts("教师"), Counts(2, 0, 1, 0, 1))
        self.box.submit("甲", "S", file)
        self.assertEqual(self.box.counts("教师"), Counts(2, 1, 0, 0, 1))

    def test_upload_is_not_formal_submission(self) -> None:
        file = self.box.upload("甲", "U", "附件.txt", b"one")
        self.assertIsNone(self.box.lookup("甲", "U"))
        with self.assertRaises(ValueError):
            self.box.submit("甲", "S", file)
        self.assertIsNone(self.box.lookup("甲", "S"))
        self.box.confirm("甲", file)
        self.assertIsNotNone(self.box.submit("甲", "S", file))

    def test_invalid_upload_keeps_confirmation_intact(self) -> None:
        file = self.box.upload("甲", "ok", "学习.txt", "甲乙丙丁".encode())
        self.assertEqual(len(file.body), 12)
        self.box.confirm("甲", file)
        for name, body in [("", b"a"), ("../外.txt", b"x"), ("a.exe", b"x"),
                           ("a.txt", b"\xff"), ("a.txt", b" "), ("a.txt", b"a\x00b"),
                           ("a.txt", b""), ("a.txt", "甲乙丙丁戊".encode()),
                           ("a.txt", bytearray(b"x"))]:
            with self.assertRaises(ValueError):
                self.box.upload("甲", "bad", name, body)
        self.assertEqual(self.box.counts("教师").confirmed_only, 1)
        self.assertEqual(self.box.preview("甲"), file)
        self.assertEqual(self.box.submit("甲", "S", file).attachment, file)

    def test_replacing_same_name_invalidates_old_confirmation(self) -> None:
        old = self.box.upload("甲", "U", "a.txt", b"one")
        self.box.confirm("甲", old)
        new = self.box.upload("甲", "U2", "a.txt", b"two")
        self.assertEqual(new.revision, 2)
        self.assertEqual(self.box.counts("教师"), Counts(2, 0, 0, 1, 1))
        with self.assertRaises(ValueError):
            self.box.confirm("甲", old)
        for draft in (old, new):
            with self.assertRaises(ValueError):
                self.box.submit("甲", "S", draft)
        self.box.confirm("甲", new)
        self.assertEqual(self.box.submit("甲", "S", new).attachment.revision, 2)

    def test_replaying_an_old_upload_does_not_roll_back(self) -> None:
        old = self.box.upload("甲", "U1", "a.txt", b"one")
        new = self.box.upload("甲", "U2", "a.txt", b"two")
        self.box.confirm("甲", new)
        self.assertEqual(self.box.upload("甲", "U1", "a.txt", b"one"), old)
        self.assertEqual(self.box.preview("甲"), new)
        self.assertEqual(self.box.counts("教师").confirmed_only, 1)
        with self.assertRaises(ValueError):
            self.box.upload("甲", "U1", "a.txt", b"changed")

    def test_retries_after_deadline_return_original_receipt_only(self) -> None:
        file = self.box.upload("甲", "U", "a.txt", b"one")
        self.box.confirm("甲", file)
        final = self.due - timedelta(microseconds=1)
        self.box.advance(final)
        original = self.box.submit("甲", "S", file)
        self.box.advance(self.due + timedelta(hours=1))
        self.assertEqual(original.accepted_at, final)
        self.assertEqual(self.box.submit("甲", "S", file), original)
        self.assertEqual(self.box.lookup("甲", "S"), original)
        with self.assertRaises(DeadlinePassed):
            self.box.submit("甲", "S-new", file)
        self.assertEqual(self.box.counts("教师").submitted, 1)

    def test_exact_deadline_rejects_first_effect_in_other_timezone(self) -> None:
        file = self.box.upload("甲", "U", "a.txt", b"one")
        self.box.confirm("甲", file)
        self.box.advance(self.due.astimezone(timezone.utc))
        with self.assertRaises(DeadlinePassed):
            self.box.submit("甲", "S", file)
        with self.assertRaises(DeadlinePassed):
            self.box.upload("乙", "U", "a.txt", b"two")
        with self.assertRaises(DeadlinePassed):
            self.box.confirm("甲", file)
        self.assertIsNone(self.box.lookup("甲", "S"))
        self.assertEqual(self.box.counts("教师").submitted, 0)

    def test_clock_requires_timezone_and_never_rewinds(self) -> None:
        for moment in (self.start.replace(tzinfo=None), self.start - timedelta(seconds=1)):
            with self.assertRaises(ValueError):
                self.box.advance(moment)
        self.assertEqual(self.box.now, self.start)

    def test_operations_bound_to_identity_and_action(self) -> None:
        first = self.box.upload("甲", "U", "a.txt", b"one")
        second = self.box.upload("乙", "U", "a.txt", b"two")
        self.box.confirm("甲", first)
        self.box.confirm("乙", second)
        with self.assertRaises(ValueError):
            self.box.submit("甲", "U", first)
        with self.assertRaises(ValueError):
            self.box.submit("乙", "S", first)
        receipt = self.box.submit("甲", "S", first)
        self.assertIsNone(self.box.lookup("乙", "S"))
        self.assertNotEqual(receipt, self.box.submit("乙", "S", second))
        self.assertEqual(self.box.counts("教师"), Counts(2, 2, 0, 0, 0))

    def test_receipt_cannot_be_reassigned_or_rewritten(self) -> None:
        file = self.box.upload("甲", "U", "a.txt", b"one")
        self.box.confirm("甲", file)
        receipt = self.box.submit("甲", "S", file)
        for fake in (replace(file, body=b"two"), replace(file, revision=2),
                     replace(file, name="other.txt")):
            with self.assertRaises(ValueError):
                self.box.submit("甲", "S", fake)
        with self.assertRaises(ValueError):
            self.box.upload("甲", "U2", "a.txt", b"new")
        with self.assertRaises(ValueError):
            self.box.submit("甲", "S2", file)
        self.assertEqual(self.box.lookup("甲", "S"), receipt)

    def test_authorization_is_checked_on_reads_and_replays(self) -> None:
        with self.assertRaises(PermissionError):
            self.box.counts("甲")
        for actor in ("教师", "访客"):
            with self.assertRaises(PermissionError):
                self.box.preview(actor)
            with self.assertRaises(PermissionError):
                self.box.upload(actor, "U", "a.txt", b"one")
            with self.assertRaises(PermissionError):
                self.box.lookup(actor, "S")

    def test_rejects_bad_identifiers_and_configuration(self) -> None:
        for key in ("", "a b", "y" * 65, 12):
            with self.assertRaises(ValueError):
                self.box.upload("甲", key, "a.txt", b"one")
        for learners, teacher in ((frozenset(), "教师"), (frozenset({"甲"}), "甲"),
                                  (frozenset({" "}), "教师")):
            with self.assertRaises(ValueError):
                AssignmentBox(learners, teacher, self.start, self.due)
        with self.assertRaises(ValueError):
            AssignmentBox(frozenset({"甲"}), "教师", self.start, self.due, 0)

    def test_concurrent_identical_operations_have_one_outcome(self) -> None:
        def send(_: int) -> Receipt:
            return self.box.submit("甲", "one-send", file)

        file = self.box.upload("甲", "U", "a.txt", b"one")
        self.box.confirm("甲", file)
        with ThreadPoolExecutor(max_workers=4) as pool:
            receipts = list(pool.map(send, range(20)))
        self.assertEqual(len(set(receipts)), 1)
        self.assertEqual(self.box.counts("教师").submitted, 1)

    def test_concurrent_distinct_operations_do_not_both_win(self) -> None:
        file = self.box.upload("甲", "U", "a.txt", b"one")
        self.box.confirm("甲", file)

        def attempt(key: str) -> bool:
            try:
                self.box.submit("甲", key, file)
            except ValueError:
                return False
            return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, ["left", "right"]))
        self.assertEqual(sum(results), 1)
        self.assertEqual(sum(self.box.lookup("甲", k) is not None for k in ("left", "right")), 1)


class ScenarioTests(unittest.TestCase):
    def test_timeout_and_lost_request_are_different(self) -> None:
        start = ["upload", "confirm", "near"]
        for event, expected, count in (("timeout", "提交已确认", "已交2/3"),
                                       ("unsent", "截止未交", "已交1/3")):
            path = start + [event]
            self.assertEqual(scenario(path)["state"], "结果待核")
            for repair in ("retry", "lookup"):
                final = scenario(path + ["close", repair])
                self.assertEqual(final["state"], expected)
                self.assertIn(count, final["facts"][-1]["value"])

    def test_redelivery_before_cutoff_and_receipt_time(self) -> None:
        path = ["upload", "confirm", "unsent", "lookup", "near", "submit", "close", "retry"]
        final = scenario(path)
        self.assertEqual(final["state"], "提交已确认")
        self.assertIn("09:59:59", final["facts"][3]["value"])
        self.assertEqual(len(final["timeline"]), 6)

    def test_invalid_transitions_do_not_run(self) -> None:
        for events in (None, "upload", [[]], [True], ["confirm"], ["unknown"],
                       ["close", "upload"], ["upload", "confirm", "replace", "submit"],
                       ["upload", "submit"], ["invalid"] * 65):
            with self.assertRaises(ValueError):
                scenario(events)
        last = scenario(["invalid"] * 64)
        self.assertEqual(len(last["timeline"]), 6)
        self.assertEqual(last["actions"], [])

    def test_all_representative_screens_can_replay_every_listed_action(self) -> None:
        ready = ["upload", "confirm"]
        paths = [[], ["invalid"], ["upload"], ready, ready + ["replace"]]
        for branch in ("timeout", "unsent", "submit"):
            paths.extend([ready + [branch], ready + [branch, "retry"]])
        seen: set[str] = set()
        for path in paths:
            for clock in ([], ["near"], ["close"]):
                view = scenario(path + clock)
                self.assertEqual(view, json.loads(json.dumps(view)))
                self.assertTrue(0 <= len(view["actions"]) <= 6)
                self.assertLessEqual(len(view["summary"]), 92)
                self.assertTrue(all(len(row) <= 60 for row in view["timeline"]))
                for action in view["actions"]:
                    seen.add(action["id"])
                    next_path = path + clock + [action["id"]]
                    self.assertEqual(scenario(next_path), scenario(next_path))
        self.assertEqual(seen, {"upload", "invalid", "confirm", "replace", "near", "close",
                                "submit", "timeout", "unsent", "lookup", "retry"})


if __name__ == "__main__":
    unittest.main()
