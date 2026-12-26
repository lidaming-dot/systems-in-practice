"""合成文档馆的清单核验、事务恢复与按批次撤回。"""

import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch

from cases.reports import Archive, Bundle, Item, Totals, example, scenario


class ArchiveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = Archive()
        self.addCleanup(self.db.close)
        self.source = example()
        self.other = Bundle("第二批", (Item.describe("丙", "c", "说明.txt", b""),), {"c": b""})

    def test_dry_run_never_writes(self) -> None:
        check = self.db.dry_run(self.source)
        self.assertEqual(check.issues, ())
        self.assertIsNone(check.existing)
        self.assertEqual(self.db.totals(), Totals(0, 0, 0, 0))
        self.assertEqual(self.db._db.total_changes, 0)

    def test_missing_source_is_not_confused_with_empty_file(self) -> None:
        incomplete = replace(self.source, files={"a": self.source.files["a"]})
        self.assertIn("缺少附件", self.db.dry_run(incomplete).issues[0])
        with self.assertRaises(ValueError):
            self.db.migrate(incomplete)
        self.db.migrate(self.other)
        self.assertEqual(self.db.read("丙"), b"")

    def test_duplicate_reference_is_rejected_even_if_bytes_differ(self) -> None:
        first, second = self.source.items
        bundle = replace(self.source, items=(first, replace(second, reference=first.reference)))
        with self.assertRaisesRegex(ValueError, "单号重复"):
            self.db.migrate(bundle)
        self.assertEqual(self.db.totals().documents, 0)

    def test_equal_length_swapped_files_do_not_pass_digest_check(self) -> None:
        a, b = self.source.files["a"], self.source.files["b"]
        self.assertEqual(len(a), len(b))
        swapped = replace(self.source, files={"a": b, "b": a})
        self.assertEqual(len(self.db.dry_run(swapped).issues), 2)
        with self.assertRaisesRegex(ValueError, "内容不符"):
            self.db.migrate(swapped)

    def test_unlisted_file_and_truncated_file(self) -> None:
        extra = replace(self.source, files={**self.source.files, "x": b"extra"})
        short = replace(self.source, files={**self.source.files, "a": b"short"})
        for bundle in (extra, short):
            with self.assertRaises(ValueError):
                self.db.migrate(bundle)
        self.assertEqual(self.db.totals().batches, 0)

    def test_source_is_frozen_at_bundle_creation(self) -> None:
        data = dict(self.source.files)
        bundle = replace(self.source, files=data)
        data.clear()
        self.db.migrate(bundle)
        self.assertEqual(self.db.read("甲"), self.source.files["a"])

    def test_same_filename_different_contents_survive(self) -> None:
        self.db.migrate(self.source)
        self.assertNotEqual(self.db.read("甲"), self.db.read("乙"))
        for item in self.source.items:
            self.assertEqual(self.db.read(item.reference), self.source.files[item.source_key])

    def test_other_writer_claimed_number_after_preview(self) -> None:
        contender = replace(self.source, batch="第三批")
        self.assertFalse(self.db.dry_run(self.source).issues)
        self.db.migrate(contender)
        before = self.db.totals()
        with self.assertRaisesRegex(ValueError, "目标重号"):
            self.db.migrate(self.source)
        self.assertEqual(self.db.totals(), before)

    def test_retry_after_interruption_preserves_existing_batch(self) -> None:
        self.db.migrate(self.other)
        baseline = self.db.totals()
        for index in (1, 2):
            with self.assertRaises(InterruptedError):
                self.db.migrate(self.source, interrupt_after=index)
            self.assertEqual(self.db.totals(), baseline)
            with self.assertRaises(KeyError):
                self.db.read("甲")
        self.db.migrate(self.source)
        self.assertEqual(self.db.totals().documents, 3)
        self.assertEqual(self.db.read("丙"), b"")

    def test_failed_post_write_verification_reverts_every_table(self) -> None:
        with patch.object(self.db, "_matches", return_value=False):
            with self.assertRaisesRegex(ValueError, "入库后复核失败"):
                self.db.migrate(self.source)
        self.assertEqual(self.db.totals(), Totals(0, 0, 0, 0))

    def test_reordered_retry_returns_receipt_without_writes(self) -> None:
        receipt = self.db.migrate(self.source)
        changes = self.db._db.total_changes
        reordered = replace(self.source, items=self.source.items[::-1])
        self.assertEqual(self.db.migrate(reordered), receipt)
        self.assertEqual(self.db._db.total_changes, changes)

    def test_reusing_batch_name_for_new_manifest_fails(self) -> None:
        self.db.migrate(self.source)
        changed = replace(self.other, batch=self.source.batch)
        with self.assertRaisesRegex(ValueError, "批次号"):
            self.db.migrate(changed)
        self.assertEqual(self.db.totals().batches, 1)

    def test_corruption_in_target_blocks_false_success_on_retry(self) -> None:
        self.db.migrate(self.source)
        with self.db._db:
            self.db._db.execute("UPDATE attachments SET content = ? WHERE reference = ?",
                                (self.source.files["b"], "甲"))
        with self.assertRaises(ValueError):
            self.db.read("甲")
        with self.assertRaisesRegex(ValueError, "未通过复核"):
            self.db.migrate(self.source)

    def test_rollback_only_removes_its_own_documents_and_files(self) -> None:
        first = self.db.migrate(self.source)
        self.db.migrate(self.other)
        self.db.rollback(first)
        self.assertEqual(self.db.totals(), Totals(1, 1, 1, 0))
        self.assertEqual(self.db.read("丙"), b"")
        with self.assertRaises(KeyError):
            self.db.read("乙")

    def test_identical_batches_cannot_use_receipts_from_another_archive(self) -> None:
        second = Archive()
        self.addCleanup(second.close)
        first_receipt = self.db.migrate(self.source)
        other_receipt = second.migrate(self.source)
        self.assertEqual((first_receipt.serial, first_receipt.batch, first_receipt.fingerprint),
                         (other_receipt.serial, other_receipt.batch, other_receipt.fingerprint))
        expected = self.db.totals()
        for target, foreign in ((second, first_receipt), (self.db, other_receipt)):
            with self.assertRaises(ValueError):
                target.rollback(foreign)
            self.assertEqual(target.totals(), expected)
            for item in self.source.items:
                self.assertEqual(target.read(item.reference), self.source.files[item.source_key])
        self.assertNotEqual(first_receipt, other_receipt)
        self.assertEqual(second.dry_run(self.source).existing, other_receipt)
        second.rollback(second.migrate(self.source))
        self.assertEqual(second.totals(), Totals(0, 0, 0, 0))
        self.assertEqual(self.db.totals(), expected)
        self.db.rollback(first_receipt)
        self.assertEqual(self.db.totals(), Totals(0, 0, 0, 0))

    def test_old_receipt_cannot_remove_a_new_import(self) -> None:
        old = self.db.migrate(self.source)
        self.db.rollback(old)
        new = self.db.migrate(self.source)
        self.assertNotEqual(old.serial, new.serial)
        for receipt in (old, replace(new, fingerprint="different")):
            with self.assertRaises(ValueError):
                self.db.rollback(receipt)
        self.assertEqual(self.db.totals().documents, 2)

    def test_concurrent_duplicate_imports_have_one_receipt(self) -> None:
        with ThreadPoolExecutor(max_workers=4) as pool:
            receipts = list(pool.map(self.db.migrate, [self.source] * 16))
        self.assertEqual(len(set(receipts)), 1)
        self.assertEqual(self.db.totals().attachments, 2)

    def test_reject_invalid_input_and_boundaries(self) -> None:
        for index in (False, 0, 3):
            with self.assertRaises(ValueError):
                self.db.migrate(self.source, interrupt_after=index)
        for invalid in ({"batch": " "}, {"items": ()}, {"files": {"x": "bytes"}}):
            with self.assertRaises(ValueError):
                replace(self.source, **invalid)


class ReportReplayTests(unittest.TestCase):
    def test_failed_check_repair_interrupt_recover_and_undo(self) -> None:
        for cause in ("missing", "duplicate", "corrupt"):
            path = [cause, "repair", "interrupt"]
            self.assertEqual(scenario(path)["facts"][2]["value"], "0")
            path += ["retry", "verify", "retry"]
            self.assertEqual(scenario(path)["facts"][2]["value"], "2")
            self.assertEqual(scenario(path + ["rollback"])["facts"][3]["value"], "0")

    def test_invalid_actions_and_limit(self) -> None:
        for events in ([], ["dry_run"] * 64):
            self.assertEqual(scenario(events)["facts"][2]["value"], "0")
        for events in ("dry_run", [1], [{}], ["rollback"], ["missing", "migrate"],
                       ["interrupt", "rollback"], ["dry_run"] * 65):
            with self.assertRaises(ValueError):
                scenario(events)


if __name__ == "__main__":
    unittest.main()
