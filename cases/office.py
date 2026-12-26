"""按在用身份路由查询。新增合成费用前逐笔确认，回执丢失时只查原记录。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from threading import RLock


class Role(Enum):
    MEMBER = "团队成员"
    FINANCE = "财务"
    GUEST = "访客"


class Tool(Enum):
    GROUP = "本组明细"
    DEPARTMENT = "部门汇总"
    REGISTER = "登记费用"


def _validate_amount(amount: int) -> None:
    if type(amount) is not int or amount <= 0:
        raise ValueError("费用须为正整数元")


@dataclass(frozen=True)
class Account:
    subject: str
    role: Role
    department: str
    group: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.role, Role) or not self.subject or not self.department:
            raise ValueError("缺少身份或部门")
        if self.role is Role.MEMBER and not self.group:
            raise ValueError("团队成员须关联小组")


@dataclass(frozen=True)
class Entry:
    department: str
    group: str
    amount: int
    note: str

    def __post_init__(self) -> None:
        _validate_amount(self.amount)
        if not self.department or not self.group or not self.note.strip():
            raise ValueError("须明确归属和用途")


@dataclass(frozen=True)
class Report:
    route: Tool
    total: int
    count: int
    details: tuple[Entry, ...] = ()


@dataclass(frozen=True)
class Approval:
    number: int
    session: int
    subject: str
    entry: Entry
    _scope: object = field(default_factory=object, repr=False, kw_only=True)

    def __post_init__(self) -> None:
        if type(self.number) is not int or type(self.session) is not int:
            raise ValueError("确认编号无效")


@dataclass(frozen=True)
class Receipt:
    number: int
    amount: int
    _scope: object = field(default_factory=object, repr=False, kw_only=True)


class ExpenseDesk:
    """单个工作台。切换身份、校验待办与记账共用一把进程内锁。"""

    def __init__(self, account: Account, entries: tuple[Entry, ...] = ()) -> None:
        self._lock = RLock()
        self._scope = object()  # 同一账号也可打开多个独立账本。
        self._actor = account
        self._session = 1
        self._sequence = 0
        self._entries = list(entries)
        self._pending: Approval | None = None
        self._done: dict[int, tuple[Approval, Receipt]] = {}

    def switch(self, account: Account) -> None:
        """演示里由可信调用方提供新身份，旧会话的批准随之作废。"""
        with self._lock:
            self._actor = account
            self._session += 1
            self._pending = None

    def tools(self) -> tuple[Tool, ...]:
        with self._lock:
            if self._actor.role is Role.MEMBER:
                return Tool.GROUP, Tool.REGISTER
            if self._actor.role is Role.FINANCE:
                return (Tool.DEPARTMENT,)
            return ()

    def query(self, requested: Tool | None = None) -> Report:
        """调用时核对可用工具，并在服务端决定返回明细还是汇总。"""
        with self._lock:
            available = self.tools()
            if not available or (requested is not None and requested is not available[0]):
                raise PermissionError("当前身份无法调用该查询")
            route, actor = available[0], self._actor
            total = count = 0
            rows = []
            for entry in self._entries:
                if entry.department != actor.department:
                    continue
                if route is Tool.GROUP:
                    if entry.group != actor.group:
                        continue
                    rows.append(entry)
                total += entry.amount
                count += 1
            return Report(route, total, count, tuple(rows))

    def prepare(self, note: str, amount: int) -> Approval:
        with self._lock:
            if Tool.REGISTER not in self.tools():
                raise PermissionError("当前身份不能登记")
            if self._pending is not None:
                raise ValueError("请先处理已有待确认项")
            actor = self._actor
            entry = Entry(actor.department, actor.group, amount, note)
            self._sequence += 1
            self._pending = Approval(self._sequence, self._session, actor.subject, entry, _scope=self._scope)
            return self._pending

    def _check_actor(self, ticket: Approval) -> None:
        if ticket._scope is not self._scope:
            raise PermissionError("这份确认单属于另一个工作台")
        if (Tool.REGISTER not in self.tools() or ticket.subject != self._actor.subject
                or ticket.session != self._session):
            raise PermissionError("原会话的确认已失效")

    def cancel(self, ticket: Approval) -> None:
        with self._lock:
            self._check_actor(ticket)
            if self._pending != ticket:
                raise ValueError("待确认内容已改变")
            self._pending = None

    def receipt(self, ticket: Approval) -> Receipt | None:
        with self._lock:
            self._check_actor(ticket)
            saved = self._done.get(ticket.number)
            if saved is None:
                return None
            if saved[0] != ticket:
                raise ValueError("该编号已对应另一份内容")
            return saved[1]

    def confirm(self, ticket: Approval, *, lose_reply: bool = False) -> Receipt:
        """同一确认只追加一次。故障注入发生在落账之后、返回之前。"""
        with self._lock:
            previous = self.receipt(ticket)
            if previous is not None:
                return previous
            if self._pending != ticket:
                raise ValueError("请重新核对待确认内容")
            result = Receipt(ticket.number, ticket.entry.amount, _scope=self._scope)
            self._entries.append(ticket.entry)
            self._done[ticket.number] = (ticket, result)
            self._pending = None
            if lose_reply:
                raise TimeoutError("未收到办理回执")
            return result


def scenario(events: list[str]) -> dict:
    """按按钮重放一个独立工作台。身份切换清空界面的上次查询及时间线。"""
    if type(events) is not list or len(events) > 64:
        raise ValueError("事件必须是至多 64 项的列表")
    accounts = {
        "member": Account("a", Role.MEMBER, "教学部", "甲组"),
        "finance": Account("b", Role.FINANCE, "教学部"),
        "guest": Account("c", Role.GUEST, "教学部"),
    }
    active = "member"
    desk = ExpenseDesk(accounts[active], (
        Entry("教学部", "甲组", 30, "印制讲义"),
        Entry("教学部", "甲组", 20, "练习纸"),
        Entry("教学部", "乙组", 75, "阅读卡"),
        Entry("活动部", "甲组", 90, "展示板"),
    ))
    ticket = None
    phase = "ready"
    log = ["以团队成员进入，自动查询本组费用。"]
    report = desk.query()

    def buttons() -> dict[str, str]:
        result = {key: "切换为" + user.role.value for key, user in accounts.items() if key != active}
        if phase == "pending":
            result.update(confirm="确认登记", cancel="取消登记", lose="确认后丢失回执")
        elif phase == "unknown":
            result["retry"] = "只查原回执"
        else:
            if desk.tools():
                result["query"] = "查询" + desk.tools()[0].value
            if Tool.REGISTER in desk.tools():
                result["prepare"] = "拟登记印制费 15 元"
                if phase == "done":
                    result["retry"] = "重复同一确认"
        return result

    for event in events:
        if type(event) is not str or event not in buttons():
            raise ValueError("当前不可执行该动作")
        if event in accounts:
            active = event
            desk.switch(accounts[active])
            ticket, phase = None, "ready"
            report = desk.query() if desk.tools() else None
            log = [f"切换为{accounts[active].role.value}，按新身份重新加载可用工具。"]
        elif event == "query":
            report = desk.query()
            log.append(f"调用{report.route.value}，返回 {report.count} 笔的查询结果。")
        elif event == "prepare":
            ticket = desk.prepare("印制练习页", 15)
            phase = "pending"
            log.append(f"第 {ticket.number} 笔申请待确认，费用尚未增加。")
        elif event == "cancel":
            desk.cancel(ticket)
            ticket, phase = None, "ready"
            log.append("已取消，未记账。")
        elif event == "retry":
            if phase == "unknown":
                if desk.receipt(ticket) is None:
                    raise RuntimeError("模拟回执缺失")
                log.append("查到原回执，未再次提交。")
            else:
                desk.confirm(ticket)
                log.append("沿用已有回执，金额保持不变。")
            phase, report = "done", desk.query()
        else:
            try:
                desk.confirm(ticket, lose_reply=event == "lose")
            except TimeoutError:
                phase, report = "unknown", None
                log.append("确认后连接中断，先核对原操作。")
            else:
                phase, report = "done", desk.query()
                log.append("确认内容一致，登记一次。")

    state, summary = {
        "pending": ("等待确认", "请核对甲组印制练习页费用 15 元。取消或切换身份会作废这次申请。"),
        "unknown": ("回执中断", "请求已经发出，暂不推断结果。按原编号查询回执，避免重复提交。"),
        "done": ("登记完成", "已核对回执。重复同一确认会复用已有结果，新申请则拥有独立编号。"),
        "ready": {
            "member": ("本组可见", "当前只能查本组明细。登记新费用前，须核对用途和金额。"),
            "finance": ("部门汇总", "只返回本部门的笔数和合计，不返回小组明细，也不能新增费用。"),
            "guest": ("无查询权限", "访客没有可用的费用工具，切换前的查询结果和待确认项已清空。"),
        }[active],
    }[phase]
    facts = [
        {"name": "当前身份", "value": accounts[active].role.value},
        {"name": "可用工具", "value": "、".join(t.value for t in desk.tools()) or "无"},
        {"name": "可见结果", "value": f"{report.count} 笔，共 {report.total} 元" if report else "暂无"},
    ]
    if report and report.details:
        label = "本组明细" if report.count <= 3 else "本组最近三笔"
        facts.append({"name": label, "value": "、".join(str(item.amount) + " 元" for item in report.details[-3:])})
    if ticket:
        facts.append({"name": "申请编号", "value": str(ticket.number)})
    return {
        "title": "办公查询与费用确认", "state": state, "summary": summary, "facts": facts,
        "actions": [{"id": k, "label": v} for k, v in buttons().items()] if len(events) < 64 else [],
        "timeline": log[-6:],
    }


if __name__ == "__main__":
    print(json.dumps(scenario(["prepare", "lose", "retry", "retry"]), ensure_ascii=False, indent=2))
