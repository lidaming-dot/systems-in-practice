"""办公费用的身份边界、补查回执及并发确认。"""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from cases.office import Account, Entry, ExpenseDesk, Role, Tool, scenario


class DeskTests(unittest.TestCase):
    def setUp(self) -> None:
        self.member = Account("a", Role.MEMBER, "教学部", "甲组")
        self.finance = Account("b", Role.FINANCE, "教学部")
        self.desk = ExpenseDesk(self.member, (
            Entry("教学部", "甲组", 4, "书签"),
            Entry("教学部", "乙组", 9, "信封"),
            Entry("活动部", "甲组", 20, "色纸"),
        ))

    def test_group_filter_requires_matching_department_too(self) -> None:
        report = self.desk.query()
        self.assertEqual((report.total, report.count), (4, 1))
        self.assertEqual(report.details[0].note, "书签")
        with self.assertRaises(PermissionError):
            self.desk.query(Tool.DEPARTMENT)

    def test_finance_gets_aggregate_without_rows(self) -> None:
        self.desk.switch(self.finance)
        report = self.desk.query()
        self.assertEqual((report.route, report.total, report.details), (Tool.DEPARTMENT, 13, ()))
        with self.assertRaises(PermissionError):
            self.desk.query(Tool.GROUP)
        with self.assertRaises(PermissionError):
            self.desk.prepare("书签", 5)

    def test_guest_has_no_query_even_if_tool_name_is_known(self) -> None:
        self.desk.switch(Account("c", Role.GUEST, "教学部"))
        self.assertEqual(self.desk.tools(), ())
        for tool in (None, *Tool):
            with self.subTest(tool=tool), self.assertRaises(PermissionError):
                self.desk.query(tool)

    def test_switch_back_does_not_revive_approval_or_receipt(self) -> None:
        old = self.desk.prepare("练习册", 8)
        self.desk.confirm(old)
        pending = self.desk.prepare("练习册", 8)
        self.desk.switch(self.finance)
        self.desk.switch(self.member)
        with self.assertRaises(PermissionError):
            self.desk.confirm(pending)
        with self.assertRaises(PermissionError):
            self.desk.receipt(old)
        self.assertEqual(self.desk.query().total, 12)

    def test_changed_amount_rejected_before_and_after_posting(self) -> None:
        ticket = self.desk.prepare("书签", 8)
        altered = replace(ticket, entry=replace(ticket.entry, amount=9))
        for already_done in (False, True):
            if already_done:
                self.desk.confirm(ticket)
            with self.assertRaises(ValueError):
                self.desk.confirm(altered)
        self.assertEqual(self.desk.query().total, 12)

    def test_identical_applications_never_cross_desks(self) -> None:
        left = ExpenseDesk(self.member)
        right = ExpenseDesk(self.member)
        first = left.prepare("同一批书签", 8)
        second = right.prepare("同一批书签", 8)
        self.assertEqual((first.subject, first.session, first.number, first.entry),
                         (second.subject, second.session, second.number, second.entry))
        for action in (right.cancel, right.confirm, right.receipt):
            with self.subTest(method=action.__name__), self.assertRaises(PermissionError):
                action(first)
        self.assertEqual((left.query().count, right.query().count), (0, 0))
        receipt = right.confirm(second)
        with self.assertRaises(PermissionError):
            right.receipt(first)
        self.assertEqual(right.confirm(second), receipt)
        self.assertIsNone(left.receipt(first))
        self.assertNotEqual(first, second)
        self.assertNotEqual(left.confirm(first), receipt)
        self.assertEqual((left.query().total, right.query().total), (8, 8))

    def test_cancel_then_resubmit_same_content(self) -> None:
        first = self.desk.prepare("练习册", 8)
        with self.assertRaises(ValueError):
            self.desk.prepare("练习册", 8)
        self.desk.cancel(first)
        second = self.desk.prepare("练习册", 8)
        self.assertNotEqual(first.number, second.number)
        with self.assertRaises(ValueError):
            self.desk.confirm(first)
        self.desk.confirm(second)
        self.assertEqual(self.desk.query().total, 12)

    def test_committed_but_reply_lost(self) -> None:
        ticket = self.desk.prepare("练习册", 8)
        self.assertIsNone(self.desk.receipt(ticket))
        with self.assertRaises(TimeoutError):
            self.desk.confirm(ticket, lose_reply=True)
        saved = self.desk.receipt(ticket)
        self.assertIsNotNone(saved)
        self.assertEqual(self.desk.confirm(ticket), saved)
        self.assertEqual(self.desk.query().total, 12)

    def test_concurrent_duplicate_approvals_only_add_one_row(self) -> None:
        ticket = self.desk.prepare("练习册", 8)
        with ThreadPoolExecutor(max_workers=6) as pool:
            receipts = list(pool.map(self.desk.confirm, [ticket] * 40))
        self.assertEqual(len(set(receipts)), 1)
        self.assertEqual(self.desk.query().count, 2)

    def test_new_approval_for_identical_content_is_distinct(self) -> None:
        for _ in range(2):
            self.desk.confirm(self.desk.prepare("练习册", 8))
        self.assertEqual(self.desk.query().total, 20)

    def test_invalid_amount_and_purpose_never_create_pending_approval(self) -> None:
        for amount in (True, 0, -1, 1.5):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                self.desk.prepare("材料", amount)
        with self.assertRaises(ValueError):
            self.desk.prepare("  ", 5)
        self.assertEqual(self.desk.prepare("纸张", 1).number, 1)


class OfficeReplayTests(unittest.TestCase):
    def test_switch_clears_old_view_and_invalidates_pending(self) -> None:
        guest = scenario(["query", "prepare", "guest"])
        text = json.dumps(guest, ensure_ascii=False)
        for previous in ("50 元", "15 元", "本组明细", "申请编号"):
            self.assertNotIn(previous, text)
        with self.assertRaises(ValueError):
            scenario(["prepare", "guest", "member", "confirm"])

    def test_normal_and_lost_ack_have_same_result(self) -> None:
        done = scenario(["prepare", "confirm"])
        self.assertEqual(done["facts"], scenario(["prepare", "lose", "retry", "retry"])["facts"])
        self.assertEqual(scenario(["finance"])["facts"][2]["value"], "3 笔，共 125 元")
        self.assertEqual(scenario([])["facts"][2]["value"], "2 笔，共 50 元")

    def test_input_and_order(self) -> None:
        for events in (None, "query", [None], [[]], ["guest", "query"], ["confirm"],
                       ["finance", "prepare"], ["query"] * 65):
            with self.subTest(events=events), self.assertRaises(ValueError):
                scenario(events)
        self.assertEqual(scenario(["query"] * 64)["actions"], [])


if __name__ == "__main__":
    unittest.main()
