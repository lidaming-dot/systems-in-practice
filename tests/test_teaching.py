"""验证缺页、漏答、证据错配和界面重放的差别。"""

from dataclasses import replace
import json
import unittest

from cases.teaching import Answer, Rubric, adjudicate, collect, evaluate, scenario


class EvaluationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = Rubric(20, 16, (("缩短开放时间", "可借阅时间更少"),
                                     ("减少展位", "读者难以发现新书")))
        self.answer = Answer("工作纸", 3, ("变化 减少4册", "解释 可能因为减少展位，所以读者难以发现新书"))

    def test_recompute_for_different_measured_values(self) -> None:
        self.assertEqual(evaluate(self.answer, self.rules).total, 2)
        for before, after in ((16, 20), (20, 17), (20, 20)):
            changed = replace(self.rules, before=before, after=after)
            self.assertEqual(evaluate(self.answer, changed).total, 1)

    def test_zero_and_maximum_magnitude(self) -> None:
        for before, after, value in ((0, 0, "持平"), (0, 9999, "增加9999册"),
                                     (9999, 0, "减少9999册")):
            sample = Answer("边界", 1, (f"变化 {value}",))
            self.assertEqual(evaluate(sample, replace(self.rules, before=before, after=after)).total, 1)

    def test_missing_page_preserves_verified_item_without_total(self) -> None:
        broken = replace(self.answer, pages=(self.answer.pages[0], None))
        report = evaluate(broken, self.rules)
        self.assertIsNone(report.total)
        self.assertEqual([f.points for f in report.findings], [1, None])
        self.assertEqual(evaluate(self.answer, self.rules).total, 2)

    def test_received_blank_and_missing_are_different(self) -> None:
        self.assertEqual(evaluate(Answer("空", 1, ("  ", "\n")), self.rules).total, 0)
        self.assertIsNone(evaluate(Answer("失", 1, (None, None)), self.rules).total)
        blank = replace(self.answer, pages=(self.answer.pages[0], ""))
        self.assertEqual(evaluate(blank, self.rules).total, 1)

    def test_missing_rubric_cannot_assign_points(self) -> None:
        result = evaluate(self.answer, None)
        self.assertIsNone(result.total)
        self.assertFalse(result.findings)

    def test_known_but_mismatched_explanation_and_unknown_text(self) -> None:
        pair = ("变化 减少4册", "解释 可能因为减少展位，所以可借阅时间更少")
        self.assertEqual(evaluate(replace(self.answer, pages=pair), self.rules).total, 1)
        for extra in ("解释 天气很好", "变化 可能减少4册", "备注 继续阅读", "变化 增加0册"):
            self.assertIsNone(evaluate(Answer("自由", 1, (extra,)), self.rules).total)

    def test_unrecognized_line_never_silently_disappears(self) -> None:
        added = replace(self.answer, pages=self.answer.pages + ("我更正前面的回答",))
        report = evaluate(added, self.rules)
        self.assertIsNone(report.total)
        self.assertIn("未识别", report.holds[0])

    def test_distinct_answers_are_not_resolved_by_majority(self) -> None:
        repeated = replace(self.answer, pages=self.answer.pages + ("变化 减少4册",))
        self.assertEqual(evaluate(repeated, self.rules).total, 2)
        conflict = replace(repeated, pages=repeated.pages + ("变化 增加4册",))
        self.assertIsNone(evaluate(conflict, self.rules).total)

    def test_page_offsets_are_reversible_with_unicode_and_crlf(self) -> None:
        page = " \r\n  变化 减少4册  \r\n\t解释 自由作答📚\r\n"
        quotes = collect(Answer("位置", 2, (None, page)))
        self.assertEqual(len(quotes), 2)
        self.assertEqual(quotes[0].start, 5)
        for q in quotes:
            self.assertEqual(q.page, 2)
            self.assertEqual(page[q.start:q.stop], q.text)

    def test_wrong_name_revision_range_or_text_is_refused(self) -> None:
        first, last = collect(self.answer)
        for change in ({"name": "别人的答卷"}, {"revision": 4}, {"start": 1},
                       {"stop": 9}, {"page": 2}, {"text": "变化 增加4册"}):
            report = adjudicate(self.answer, self.rules, (replace(first, **change), last))
            self.assertIsNone(report.total)
            self.assertFalse(report.findings)

    def test_quotes_may_arrive_out_of_order_but_not_twice(self) -> None:
        a, b = collect(self.answer)
        self.assertEqual(adjudicate(self.answer, self.rules, (b, a)), evaluate(self.answer, self.rules))
        for quotes in ((a,), (b,), (a, b, a), ()):
            self.assertIsNone(adjudicate(self.answer, self.rules, quotes).total)

    def test_removing_a_counterexample_does_not_create_a_pass(self) -> None:
        conflict = replace(self.answer, pages=self.answer.pages + ("变化 减少1册",))
        report = adjudicate(conflict, self.rules, collect(self.answer))
        self.assertIsNone(report.total)
        self.assertIn("引文", report.holds[0])

    def test_invalid_source_metadata_and_reference_pairs(self) -> None:
        for pages in ((), (2,), "答卷"):
            with self.assertRaises(ValueError):
                Answer("坏清单", 1, pages)
        for kwargs in ({"revision": 0}, {"revision": True}, {"name": " "}):
            with self.assertRaises(ValueError):
                replace(self.answer, **kwargs)
        for kwargs in ({"before": -1}, {"after": 10000}, {"before": False},
                       {"pairs": ()}, {"pairs": (("减少展位", ""),)}):
            with self.assertRaises(ValueError):
                replace(self.rules, **kwargs)


class ReplayTests(unittest.TestCase):
    def test_page_and_rule_recovery_are_independent(self) -> None:
        seq = ["missing", "hide_rules", "complete"]
        self.assertEqual(scenario(seq)["state"], "待教师复核")
        self.assertIn("2 / 2", scenario(seq + ["restore_rules"])["summary"])
        self.assertIn("1 / 2", scenario([])["summary"])

    def test_all_visible_transitions_from_both_rule_modes(self) -> None:
        for mode in ([], ["complete"], ["missing"], ["free"], ["conflict"]):
            for rules in ([], ["hide_rules"]):
                events = mode + rules
                screen = scenario(events)
                self.assertEqual(len(screen["actions"]), 5)
                for action in screen["actions"]:
                    events2 = events + [action["id"]]
                    next_screen = scenario(events2)
                    self.assertEqual(next_screen, json.loads(json.dumps(next_screen)))
                    self.assertEqual(next_screen, scenario(events2))
                    self.assertEqual(set(next_screen), {"title", "state", "summary", "actions",
                                                         "facts", "timeline"})
                    self.assertLessEqual(len(next_screen["summary"]), 92)
                    self.assertTrue(all(len(line) <= 60 for line in next_screen["timeline"]))

    def test_illegal_invisible_or_overlong_events(self) -> None:
        for events in ("missing", None, [1], [[]], ["partial"], ["complete", "complete"],
                       ["restore_rules"], ["unknown"], ["complete", "partial"] * 33):
            with self.assertRaises(ValueError):
                scenario(events)
        last = scenario(["complete", "partial"] * 32)
        self.assertEqual(len(last["timeline"]), 6)
        self.assertEqual(last["actions"], [])


if __name__ == "__main__":
    unittest.main()
