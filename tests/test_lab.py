"""实验室岗位的版本、资格复查与并发审批。"""

import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from cases.lab import Conflict, Handover, Permit, scenario


class HandoverTests(unittest.TestCase):
    def setUp(self) -> None:
        self.desk = Handover("登记", frozenset({"登记", "复核", "归档"}))
        self.initial = self.desk.snapshot().permit()

    def test_application_keeps_original_post(self) -> None:
        pending = self.desk.apply(0, "复核")
        self.assertEqual((pending.version, pending.generation, pending.role), (1, 1, "登记"))
        self.assertTrue(self.desk.allows(self.initial, "登记"))
        self.assertFalse(self.desk.allows(self.initial, "复核"))
        with self.assertRaises(ValueError):
            self.desk.apply(1, "归档")

    def test_approval_rotates_permission_and_rejects_duplicate(self) -> None:
        self.desk.apply(0, "复核")
        active = self.desk.approve(1)
        self.assertFalse(self.desk.allows(self.initial, "登记"))
        self.assertTrue(self.desk.allows(active.permit(), "复核"))
        with self.assertRaises(Conflict):
            self.desk.approve(1)
        self.assertEqual(self.desk.snapshot(), active)

    def test_reject_retains_permission_generation(self) -> None:
        self.desk.apply(0, "归档")
        state = self.desk.reject(1)
        self.assertEqual(state.permit(), self.initial)
        self.assertEqual(state.version, 2)
        self.assertIsNone(state.pending)

    def test_expiry_between_application_and_approval(self) -> None:
        self.desk.apply(0, "归档")
        expired = self.desk.qualify(1, "归档", False)
        with self.assertRaises(Conflict):
            self.desk.approve(1)
        with self.assertRaises(ValueError):
            self.desk.approve(2)
        self.assertEqual(self.desk.snapshot(), expired)
        self.desk.qualify(2, "归档", True)
        self.assertEqual(self.desk.snapshot().role, "登记")
        self.assertEqual(self.desk.approve(3).role, "归档")

    def test_old_decision_cannot_approve_a_different_application(self) -> None:
        self.desk.apply(0, "复核")
        self.desk.reject(1)
        self.desk.apply(2, "归档")
        with self.assertRaises(Conflict):
            self.desk.approve(1)
        self.assertEqual(self.desk.snapshot().pending, "归档")

    def test_emergency_withdrawal_aborts_pending_request(self) -> None:
        self.desk.apply(0, "复核")
        halted = self.desk.revoke(1)
        self.assertIsNone(halted.pending)
        self.assertIsNone(halted.permit())
        with self.assertRaises(ValueError):
            self.desk.approve(2)
        self.assertFalse(self.desk.allows(self.initial, "登记"))

    def test_restore_requires_current_qualification(self) -> None:
        self.desk.revoke(0)
        self.desk.qualify(1, "登记", False)
        with self.assertRaises(ValueError):
            self.desk.restore(2)
        renewed = self.desk.qualify(2, "登记", True)
        self.assertIsNone(renewed.role)
        active = self.desk.restore(3)
        self.assertEqual(active.generation, 3)
        self.assertFalse(self.desk.allows(self.initial, "登记"))
        self.assertTrue(self.desk.allows(active.permit(), "登记"))

    def test_active_qualification_expiry_immediately_removes_access(self) -> None:
        self.desk.apply(0, "复核")
        gone = self.desk.qualify(1, "登记", False)
        self.assertIsNone(gone.role)
        self.assertIsNone(gone.pending)
        self.assertFalse(self.desk.allows(self.initial, "登记"))

    def test_returning_to_original_role_never_revives_old_page(self) -> None:
        self.desk.apply(0, "复核")
        self.desk.approve(1)
        self.desk.apply(2, "登记")
        current = self.desk.approve(3)
        self.assertEqual((current.role, current.generation), ("登记", 3))
        self.assertFalse(self.desk.allows(self.initial, "登记"))

    def test_same_version_approve_and_reject_cannot_both_succeed(self) -> None:
        self.desk.apply(0, "归档")
        ready = Barrier(2)

        def decide(approve: bool) -> str:
            ready.wait(timeout=5)
            try:
                result = (self.desk.approve if approve else self.desk.reject)(1)
                return result.role
            except Conflict:
                return "冲突"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(decide, (True, False)))
        self.assertEqual(results.count("冲突"), 1)
        self.assertIn(self.desk.snapshot().role, results)
        self.assertEqual(self.desk.snapshot().version, 2)

    def test_unrecognized_roles_and_invalid_revisions(self) -> None:
        for target in ("登记", "不存在"):
            with self.assertRaises(ValueError):
                self.desk.apply(0, target)
        for expected in (-1, False, 1, 0.0):
            with self.assertRaises(Conflict):
                self.desk.apply(expected, "复核")
        self.assertFalse(self.desk.allows(Permit("登记", True), "登记"))
        self.assertFalse(self.desk.allows(None, "登记"))
        self.assertEqual(self.desk.snapshot().version, 0)


class LabReplayTests(unittest.TestCase):
    def test_recovery_and_out_of_order_decision(self) -> None:
        path = ["apply", "approve", "revoke", "expire", "renew", "restore"]
        view = scenario(path)
        replay = scenario(path + ["stale", "check"])
        self.assertEqual(view["facts"], replay["facts"])
        self.assertEqual(replay["facts"][0]["value"], "复核岗")
        self.assertEqual(replay["facts"][-1]["value"], "拒绝")

    def test_stale_button_preserves_versions(self) -> None:
        path = ["apply", "expire"]
        self.assertEqual(scenario(path)["facts"], scenario(path + ["stale"])["facts"])
        self.assertEqual(scenario(path + ["renew", "reject"])["facts"][-1]["value"], "允许")

    def test_impossible_events_and_replay_limit(self) -> None:
        for events in (None, {}, [1], [[]], ["approve"], ["restore"], ["apply", "expire", "approve"],
                       ["revoke", "expire", "restore"], ["check"] * 65):
            with self.subTest(events=events), self.assertRaises(ValueError):
                scenario(events)
        self.assertEqual(scenario(["check"] * 64)["actions"], [])


if __name__ == "__main__":
    unittest.main()
