"""内存文档馆。逐号核验借阅单和附件，演示干跑、事务中断与按批次撤回。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass, field, replace
from threading import RLock
from types import MappingProxyType


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Item:
    reference: str
    source_key: str
    display_name: str
    size: int
    digest: str

    @classmethod
    def describe(cls, reference: str, source_key: str, name: str, data: bytes) -> Item:
        """在取得可信原件时生成清单。搬入时不得用待核文件重新生成预期值。"""
        return cls(reference, source_key, name, len(data), _digest(data))

    def __post_init__(self) -> None:
        for field in (self.reference, self.source_key, self.display_name, self.digest):
            if type(field) is not str or not field.strip():
                raise ValueError("清单字段不能为空")
        if type(self.size) is not int or self.size < 0:
            raise ValueError("清单大小无效")


@dataclass(frozen=True)
class Bundle:
    batch: str
    items: tuple[Item, ...]
    files: Mapping[str, bytes]

    def __post_init__(self) -> None:
        if type(self.batch) is not str or not self.batch.strip():
            raise ValueError("批次号不能为空")
        rows, files = tuple(self.items), dict(self.files)
        if not rows or not all(isinstance(item, Item) for item in rows):
            raise ValueError("须提供清单条目")
        if not all(type(k) is str and type(v) is bytes for k, v in files.items()):
            raise ValueError("附件须使用字符串索引和字节内容")
        object.__setattr__(self, "items", rows)
        object.__setattr__(self, "files", MappingProxyType(files))

    def fingerprint(self) -> str:
        rows = sorted((i.reference, i.source_key, i.display_name, i.size, i.digest) for i in self.items)
        return _digest(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode())


@dataclass(frozen=True)
class Receipt:
    serial: int
    batch: str
    fingerprint: str
    _scope: object = field(default_factory=object, repr=False, kw_only=True)


@dataclass(frozen=True)
class Plan:
    issues: tuple[str, ...]
    existing: Receipt | None = None


@dataclass(frozen=True)
class Totals:
    batches: int
    documents: int
    attachments: int
    size: int


class Archive:
    """单个内存 SQLite 连接，互斥访问。每次迁入或撤回使用独立事务。"""

    def __init__(self) -> None:
        self._lock = RLock()
        self._scope = object()  # 各馆序号独立分配，回执只在签发它的馆内有效。
        self._db = sqlite3.connect(":memory:", check_same_thread=False)
        self._db.executescript("""
            PRAGMA foreign_keys = ON;
            PRAGMA temp_store = MEMORY;
            CREATE TABLE batches (
                serial INTEGER PRIMARY KEY AUTOINCREMENT,
                batch TEXT NOT NULL UNIQUE,
                fingerprint TEXT NOT NULL
            );
            CREATE TABLE documents (
                reference TEXT PRIMARY KEY NOT NULL,
                serial INTEGER NOT NULL REFERENCES batches(serial) ON DELETE CASCADE,
                label TEXT NOT NULL,
                size INTEGER NOT NULL CHECK(size >= 0),
                digest TEXT NOT NULL
            );
            CREATE INDEX documents_by_batch ON documents(serial);
            CREATE TABLE attachments (
                reference TEXT PRIMARY KEY NOT NULL REFERENCES documents(reference) ON DELETE CASCADE,
                content BLOB NOT NULL CHECK(typeof(content) = 'blob')
            );
        """)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def totals(self) -> Totals:
        with self._lock:
            row = self._db.execute("""
                SELECT (SELECT COUNT(*) FROM batches), (SELECT COUNT(*) FROM documents),
                       COUNT(*), COALESCE(SUM(length(content)), 0) FROM attachments
            """).fetchone()
            return Totals(*row)

    def read(self, reference: str) -> bytes:
        """模拟从单据入口打开附件，同时核对大小与摘要。"""
        with self._lock:
            row = self._db.execute("""
                SELECT d.size, d.digest, a.content FROM documents d
                LEFT JOIN attachments a USING(reference) WHERE d.reference = ?
            """, (reference,)).fetchone()
            if row is None:
                raise KeyError(reference)
            size, expected, data = row
            if data is None or len(data) != size or _digest(data) != expected:
                raise ValueError("目标附件缺失或已改变")
            return data

    def _receipt(self, batch: str) -> Receipt | None:
        row = self._db.execute(
            "SELECT serial, batch, fingerprint FROM batches WHERE batch = ?", (batch,)
        ).fetchone()
        return Receipt(*row, _scope=self._scope) if row else None

    def _matches(self, bundle: Bundle, serial: int) -> bool:
        """从目标重新读取每个附件，按原单号对照可信清单。"""
        expected = {i.reference: i for i in bundle.items}
        rows = self._db.execute("""
            SELECT d.reference, d.label, d.size, d.digest, a.content FROM documents d
            LEFT JOIN attachments a USING(reference) WHERE d.serial = ?
        """, (serial,))
        for ref, label, size, digest, data in rows:
            item = expected.pop(ref, None)
            if item is None or data is None:
                return False
            if (item.display_name, item.size, item.digest) != (label, size, digest):
                return False
            if len(data) != item.size or _digest(data) != item.digest:
                return False
        return not expected

    def dry_run(self, bundle: Bundle) -> Plan:
        """只读检查。相同批次再次到达时，同时验证已落库内容。"""
        with self._lock:
            problems = []
            seen = set()
            existing = self._receipt(bundle.batch)
            for item in bundle.items:
                ref = item.reference
                if ref in seen:
                    problems.append(f"单号重复（{ref}）")
                seen.add(ref)
                content = bundle.files.get(item.source_key)
                if content is None:
                    problems.append(f"缺少附件（{ref}）")
                elif len(content) != item.size or _digest(content) != item.digest:
                    problems.append(f"内容不符（{ref}）")
                if existing is None and self._db.execute(
                    "SELECT 1 FROM documents WHERE reference = ?", (ref,)
                ).fetchone():
                    problems.append(f"目标重号（{ref}）")
            extra = set(bundle.files).difference(item.source_key for item in bundle.items)
            if extra:
                problems.append("存在未列入清单的附件")
            if existing is not None:
                if existing.fingerprint != bundle.fingerprint():
                    problems.append("批次号已对应不同清单")
                elif not self._matches(bundle, existing.serial):
                    problems.append("目标单据或附件未通过复核")
            return Plan(tuple(problems), existing if not problems else None)

    def migrate(self, bundle: Bundle, *, interrupt_after: int | None = None) -> Receipt:
        """写入前在事务内重查。可在完成指定数量的写入后模拟中断。"""
        if interrupt_after is not None and (
            type(interrupt_after) is not int or not 1 <= interrupt_after <= len(bundle.items)
        ):
            raise ValueError("中断位置超出清单范围")
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            plan = self.dry_run(bundle)
            if plan.issues:
                raise ValueError("，".join(plan.issues))
            if plan.existing is not None:
                return plan.existing
            fingerprint = bundle.fingerprint()
            cursor = self._db.execute(
                "INSERT INTO batches(batch, fingerprint) VALUES (?, ?)", (bundle.batch, fingerprint)
            )
            serial = cursor.lastrowid
            for index, item in enumerate(bundle.items, 1):
                self._db.execute("INSERT INTO documents VALUES (?, ?, ?, ?, ?)",
                                 (item.reference, serial, item.display_name, item.size, item.digest))
                self._db.execute("INSERT INTO attachments VALUES (?, ?)",
                                 (item.reference, bundle.files[item.source_key]))
                if index == interrupt_after:
                    raise InterruptedError("模拟写入中断")
            if not self._matches(bundle, serial):
                raise ValueError("入库后复核失败")
            return Receipt(serial, bundle.batch, fingerprint, _scope=self._scope)

    def rollback(self, receipt: Receipt) -> None:
        """仅撤回这张回执对应的已提交批次，保留其他批次。"""
        if receipt._scope is not self._scope:
            raise ValueError("回执不属于当前文档馆")
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if type(receipt.serial) is not int or self._receipt(receipt.batch) != receipt:
                raise ValueError("回执不属于当前批次")
            self._db.execute("DELETE FROM batches WHERE serial = ?", (receipt.serial,))


def example() -> Bundle:
    """两张单据使用同名文件，不同的来源键和内容。"""
    files = {"a": "借阅单甲，已归还。".encode(), "b": "借阅单乙，已续借。".encode()}
    items = tuple(Item.describe(ref, key, "说明.txt", files[key]) for ref, key in (("甲", "a"), ("乙", "b")))
    return Bundle("第一批", items, files)


def scenario(events: list[str]) -> dict:
    """重放一个完全隔离的文档馆，无论成功或异常都释放本次数据库。"""
    if type(events) is not list or len(events) > 64:
        raise ValueError("事件必须是至多 64 项的列表")
    with closing(Archive()) as archive:
        return _replay(archive, events)


def _replay(archive: Archive, events: list[str]) -> dict:
    original = bundle = example()
    receipt = None
    issue = ""
    interrupted = False
    status = "等待预检"
    log = ["两张借阅单各带一份同名附件，按单号核对内容。"]

    def buttons() -> dict[str, str]:
        if receipt is not None:
            return {"verify": "逐件回读", "retry": "重试同一批", "rollback": "撤回本批"}
        if issue:
            return {"repair": "按原件修复", "dry_run": "再次预检"}
        if interrupted:
            return {"retry": "重新迁入本批", "dry_run": "只读预检", "interrupt": "再次模拟中断"}
        return {
            "dry_run": "只读预检", "migrate": "迁入本批", "interrupt": "写到一半中断",
            "missing": "模拟缺件", "duplicate": "模拟重号", "corrupt": "模拟内容变化",
        }

    for event in events:
        if type(event) is not str or event not in buttons():
            raise ValueError("当前不可执行该动作")
        if event in ("missing", "duplicate", "corrupt", "repair", "dry_run"):
            if event == "missing":
                bundle = replace(original, files={"a": original.files["a"]})
            elif event == "duplicate":
                first, second = original.items
                bundle = replace(original, items=(first, replace(second, reference=first.reference)))
            elif event == "corrupt":
                bundle = replace(original, files={"a": original.files["b"], "b": original.files["a"]})
            elif event == "repair":
                bundle = original
            plan = archive.dry_run(bundle)
            issue = "，".join(plan.issues)
            status = "预检未通过" if issue else "预检通过"
            log.append(issue or "已核对清单和原件，未写入目标库。")
        elif event == "interrupt":
            try:
                archive.migrate(bundle, interrupt_after=1)
            except InterruptedError:
                interrupted = True
                status = "中断已回滚"
                log.append("写入首件后模拟中断，本批未留下单据或附件。")
            else:
                raise RuntimeError("中断演练未触发")
        elif event == "rollback":
            archive.rollback(receipt)
            receipt = None
            status = "本批已撤回"
            log.append("按回执撤回本批，原件仍可重新迁入。")
        elif event == "verify":
            for item in bundle.items:
                if archive.read(item.reference) != original.files[item.source_key]:
                    raise RuntimeError("单据与附件不相符")
            status = "逐件核对通过"
            log.append("逐号打开两份同名附件，内容分别与原件一致。")
        else:
            previous = receipt
            receipt = archive.migrate(bundle)
            interrupted = False
            if previous is None:
                status = "本批已迁入"
                log.append("两张单据和附件已核对，事务提交完成。")
            else:
                status = "沿用原回执"
                log.append("同批清单与已存内容一致，没有重复写入。")

    counts = archive.totals()
    if issue:
        summary = issue + "。先根据可信原件修复，再重新预检。"
    elif receipt is not None:
        summary = "单号和附件在同一事务中登记。可逐件打开、重试同批，或凭回执撤回。"
    elif interrupted:
        summary = "本批写入已自动回滚。可以重新预检或重试，目标库不会保留半批数据。"
    else:
        summary = "先按单号、长度和内容摘要核对附件。预检只读，迁入时在事务内再检查一次。"
    return {
        "title": "文档馆借阅单迁移", "state": status, "summary": summary,
        "facts": [
            {"name": "清单条目", "value": str(len(bundle.items))},
            {"name": "源附件", "value": str(len(bundle.files))},
            {"name": "目标单据", "value": str(counts.documents)},
            {"name": "目标附件", "value": str(counts.attachments)},
            {"name": "已存内容", "value": f"{counts.size} 字节"},
        ],
        "actions": [{"id": k, "label": v} for k, v in buttons().items()] if len(events) < 64 else [],
        "timeline": log[-6:],
    }


if __name__ == "__main__":
    print(json.dumps(scenario(["corrupt", "repair", "interrupt", "retry", "verify"]),
                     ensure_ascii=False, indent=2))
