"""培训作业的内存收件箱。确认绑定附件版次，回执绑定一次业务决定。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import re
from threading import RLock


class DeadlinePassed(ValueError):
    """已到截止时刻，拒绝产生新的业务效果。"""


@dataclass(frozen=True)
class Attachment:
    learner: str
    revision: int
    name: str
    body: bytes


@dataclass(frozen=True)
class Receipt:
    learner: str
    operation: str
    attachment: Attachment
    accepted_at: datetime


@dataclass(frozen=True)
class Counts:
    enrolled: int
    submitted: int
    confirmed_only: int
    uploaded_only: int
    untouched: int


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("请提供带时区的时刻")
    return value.astimezone(timezone.utc)


def _checked_key(text: str) -> str:
    if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", text):
        raise ValueError("操作号应为 1 至 64 位字母、数字、下划线或短横线")
    return text


class AssignmentBox:
    """一份作业，共用一个受控时钟。服务端按学员和操作号去重。"""

    def __init__(self, learners: frozenset[str], teacher: str, now: datetime,
                 deadline: datetime, max_bytes: int = 16384) -> None:
        if not isinstance(learners, frozenset) or not learners or any(
            not isinstance(name, str) or not name.strip() for name in learners
        ):
            raise ValueError("需要非空学员名单")
        if not isinstance(teacher, str) or not teacher.strip() or teacher in learners:
            raise ValueError("教师应与学员身份分开")
        if type(max_bytes) is not int or max_bytes < 1:
            raise ValueError("附件上限必须是正整数")
        self._lock = RLock()
        self._learners = learners
        self._teacher = teacher
        self._now = _utc(now)
        self._deadline = _utc(deadline)
        self._limit = max_bytes
        self._drafts: dict[str, Attachment] = {}
        self._confirmed: dict[str, Attachment] = {}
        self._receipts: dict[str, Receipt] = {}
        self._operations: dict[tuple[str, str], Attachment | Receipt] = {}

    @property
    def now(self) -> datetime:
        with self._lock:
            return self._now

    @property
    def deadline(self) -> datetime:
        return self._deadline

    def advance(self, when: datetime) -> None:
        """仅由模拟环境推进服务端时钟，学员不传提交时间。"""
        with self._lock:
            later = _utc(when)
            if later < self._now:
                raise ValueError("时钟不能倒退")
            self._now = later

    def _require_member(self, actor: str) -> None:
        if not isinstance(actor, str) or actor not in self._learners:
            raise PermissionError("该身份没有本次作业的学员权限")

    def _require_open(self, actor: str) -> None:
        if self._now >= self._deadline:
            raise DeadlinePassed("已到截止时间")
        if actor in self._receipts:
            raise ValueError("正式提交后不可再更换或重复提交")

    def _validate_file(self, name: str, body: bytes) -> None:
        if not isinstance(name, str) or not re.fullmatch(r"[\w-]{1,48}\.txt", name):
            raise ValueError("附件名仅允许字母、数字、汉字、下划线和短横线，扩展名为 .txt")
        if type(body) is not bytes or not 0 < len(body) <= self._limit:
            raise ValueError("附件为空、类型错误或字节数超过上限")
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("附件需要 UTF-8 文本") from exc
        if not text.strip() or "\x00" in text:
            raise ValueError("附件应有正文且不能带空字符")

    def upload(self, actor: str, operation: str, name: str, body: bytes) -> Attachment:
        """重复上传同一请求只取回旧结果。真正的新上传使此前的确认失效。"""
        with self._lock:
            self._require_member(actor)
            key = (actor, _checked_key(operation))
            self._validate_file(name, body)
            previous = self._operations.get(key)
            if previous is not None:
                if isinstance(previous, Attachment) and (previous.name, previous.body) == (name, body):
                    return previous
                raise ValueError("相同操作号不能改变操作或附件")
            self._require_open(actor)
            old = self._drafts.get(actor)
            item = Attachment(actor, old.revision + 1 if old else 1, name, body)
            self._drafts[actor] = item
            self._confirmed.pop(actor, None)
            self._operations[key] = item
            return item

    def preview(self, actor: str) -> Attachment | None:
        with self._lock:
            self._require_member(actor)
            return self._drafts.get(actor)

    def confirm(self, actor: str, viewed: Attachment) -> None:
        """用不可变的已读快照确认。不能只靠同名文件或一个旧版号。"""
        with self._lock:
            self._require_member(actor)
            self._require_open(actor)
            if not isinstance(viewed, Attachment) or self._drafts.get(actor) != viewed:
                raise ValueError("附件已经变化，请重新核对")
            self._confirmed[actor] = self._drafts[actor]

    def submit(self, actor: str, operation: str, viewed: Attachment) -> Receipt:
        """先取同号已完成结果，再检查首次提交的期限和当前确认。"""
        with self._lock:
            self._require_member(actor)
            key = (actor, _checked_key(operation))
            if not isinstance(viewed, Attachment) or viewed.learner != actor:
                raise ValueError("附件不属于当前学员")
            previous = self._operations.get(key)
            if previous is not None:
                if isinstance(previous, Receipt) and previous.attachment == viewed:
                    return previous
                raise ValueError("已有操作号对应的是另一份内容或动作")
            self._require_open(actor)
            if self._confirmed.get(actor) != viewed or self._drafts.get(actor) != viewed:
                raise ValueError("请先确认当前附件")
            receipt = Receipt(actor, operation, self._drafts[actor], self._now)
            self._operations[key] = receipt
            self._receipts[actor] = receipt
            self._confirmed.pop(actor)
            return receipt

    def lookup(self, actor: str, operation: str) -> Receipt | None:
        """只返回当前学员的正式回执。上传记录不充当提交回执。"""
        with self._lock:
            self._require_member(actor)
            entry = self._operations.get((actor, _checked_key(operation)))
            return entry if isinstance(entry, Receipt) else None

    def counts(self, actor: str) -> Counts:
        """四组互斥。已交按学员数统计，上传次数和重试次数不参与。"""
        with self._lock:
            if actor != self._teacher:
                raise PermissionError("仅教师可查看汇总")
            enrolled = len(self._learners)
            submitted = len(self._receipts)
            confirmed = len(self._confirmed)
            uploaded = len(self._drafts)
            return Counts(enrolled, submitted, confirmed,
                          uploaded - submitted - confirmed, enrolled - uploaded)


class _Exercise:
    """分开模拟学员看到的回执和教师看到的服务端计数。"""

    def __init__(self) -> None:
        start = datetime(2026, 5, 6, 9, 50, tzinfo=timezone.utc)
        self.box = AssignmentBox(frozenset({"青", "橙", "蓝"}), "教师",
                                 start, start + timedelta(minutes=10))
        initial = self.box.upload("橙", "U1", "阅读记录.txt", "完成阅读练习".encode())
        self.box.confirm("橙", initial)
        self.box.submit("橙", "S1", initial)
        self.viewed: Attachment | None = None
        self.confirmed = False
        self.pending = False
        self.receipt: Receipt | None = None
        self.retried = False
        self.timeline = ["09:50 共三位学员，已有一位提交。现在处理另一份作业。"]

    def choices(self) -> dict[str, str]:
        actions: dict[str, str] = {}
        if self.pending:
            actions.update(lookup="按原号核对", retry="按原号重试")
        elif self.receipt:
            if not self.retried:
                actions["retry"] = "重试同一请求"
        elif self.box.now < self.box.deadline:
            if self.viewed is None:
                actions.update(upload="上传文本附件", invalid="试传空附件")
            elif not self.confirmed:
                actions.update(confirm="确认当前附件", replace="换一份附件")
            else:
                actions.update(submit="正式提交", timeout="提交后丢失回执",
                               unsent="模拟请求未送达", replace="换一份附件")
        if self.box.now < self.box.deadline - timedelta(seconds=1):
            actions["near"] = "到截止前一秒"
        if self.box.now < self.box.deadline:
            actions["close"] = "到达截止时间"
        return actions

    def _operation(self) -> str:
        if self.viewed is None:
            raise ValueError("尚未上传附件")
        return f"S{self.viewed.revision}"

    def _dispatch(self, event: str) -> str:
        if event in ("near", "close"):
            delta = timedelta(seconds=1 if event == "near" else 0)
            self.box.advance(self.box.deadline - delta)
            return "已到截止前一秒" if event == "near" else "已截止。此时只能核验已经生效的提交。"
        if event == "invalid":
            try:
                self.box.upload("青", "empty", "观察.txt", b"")
            except ValueError:
                return "附件没有正文，上传被拒绝。请换一份有效文本。"
            raise AssertionError("空附件不应被接收")
        if event in ("upload", "replace"):
            revision = self.viewed.revision + 1 if self.viewed else 1
            text = f"阅读练习第{revision}稿，补充了段落摘要。"
            self.viewed = self.box.upload("青", f"U{revision}", "阅读记录.txt", text.encode())
            self.confirmed = False
            return f"已上传第{revision}版。请查看正文并确认，旧版确认不再适用。"
        if self.viewed is None:
            raise ValueError("缺少已读附件")
        op = self._operation()
        if event == "confirm":
            self.box.confirm("青", self.viewed)
            self.confirmed = True
            return f"已确认第{self.viewed.revision}版，尚未提交。"
        if event == "unsent":
            self.pending = True
            return f"模拟请求 {op} 未送达。学员端暂时没有回执。"
        if event == "lookup":
            self.receipt = self.box.lookup("青", op)
            self.pending = False
            if self.receipt is None:
                return f"原号 {op} 没有回执，本次模拟中尚未生效。"
            return f"查回原号 {op} 的已交记录，没有再次写入。"
        if event not in ("submit", "timeout", "retry"):
            raise ValueError("不支持的提交方式")
        try:
            result = self.box.submit("青", op, self.viewed)
        except DeadlinePassed:
            self.pending = False
            return f"原号 {op} 在截止前未生效，现已禁止补交。"
        if event == "timeout":
            self.pending = True
            return f"模拟提交 {op} 已生效，回程断线，学员端暂时没有回执。"
        self.pending = False
        self.receipt = result
        self.retried = event == "retry"
        return f"已收到回执 {op}，该学员只计一次。"

    def apply(self, event: str) -> None:
        if type(event) is not str or event not in self.choices():
            raise ValueError("当前没有这个操作")
        note = self._dispatch(event)
        self.timeline.append(f"{self.box.now:%H:%M:%S} {note}")

    def describe(self) -> tuple[str, str]:
        if self.pending:
            return "结果待核", "学员端没有回执。看教师端已交人数，再按原号核对或重试，观察是否多出一份提交。"
        if self.receipt:
            return "提交已确认", "回执记录的是首次生效时间。原号重试不会增加教师端的已交人数。"
        if self.box.now >= self.box.deadline:
            return "截止未交", "截止前没有生成正式回执。保留原稿供查阅，教师端不把上传或确认计为已交。"
        if self.confirmed:
            return "已核对附件", "还差正式提交。若此时更换附件，必须重新核对新版本。"
        if self.viewed:
            return "待核对附件", "上传只保存草稿。请核对文件名、版本与内容，确认后再提交。"
        return "待上传", "为阅读练习上传一份合成文本。截止时刻为 10:00:00，教师已收到另一位学员的作业。"

    def screen(self) -> dict:
        counts = self.box.counts("教师")
        state, summary = self.describe()
        draft = self.viewed
        file_info = f"{draft.name} · 第{draft.revision}版 · {len(draft.body)}字节" if draft else "无"
        proof = "待核对" if self.pending else "无"
        if self.receipt is not None:
            proof = f"{self.receipt.operation} · {self.receipt.accepted_at:%H:%M:%S} 生效"
        return {
            "title": "培训作业提交与回执",
            "state": state,
            "summary": summary,
            "facts": [
                {"name": "当前 / 截止", "value": f"{self.box.now:%H:%M:%S} / 10:00:00"},
                {"name": "附件", "value": file_info},
                {"name": "正文", "value": draft.body.decode() if draft else "未上传"},
                {"name": "学员回执", "value": proof},
                {"name": "教师统计", "value": (
                    f"已交{counts.submitted}/{counts.enrolled}，仅确认{counts.confirmed_only}，"
                    f"仅上传{counts.uploaded_only}，未上传{counts.untouched}")},
            ],
            "actions": [{"id": key, "label": label} for key, label in self.choices().items()],
            "timeline": self.timeline[-6:],
        }


def scenario(events: list[str]) -> dict:
    """从同一份名单和时钟重新演算，拒绝未显示的按钮及非法事件。"""
    if type(events) is not list or len(events) > 64:
        raise ValueError("需要最多 64 个事件组成的列表")
    exercise = _Exercise()
    for event in events:
        exercise.apply(event)
    view = exercise.screen()
    if len(events) == 64:
        view["actions"] = []
    return view


if __name__ == "__main__":
    path = ["upload", "confirm", "near", "timeout", "close", "retry"]
    print(json.dumps(scenario(path), ensure_ascii=False, indent=2))
