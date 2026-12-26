"""一个实验室成员的岗位交接。区分审批记录版本与真正决定访问权的任岗版本。"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from threading import RLock


class Conflict(ValueError):
    """调用者看到的业务版本已经过期。"""


@dataclass(frozen=True)
class Permit:
    role: str
    generation: int


@dataclass(frozen=True)
class Assignment:
    version: int
    generation: int
    role: str | None
    pending: str | None
    withdrawn: str | None
    qualified: frozenset[str]

    def permit(self) -> Permit | None:
        if self.role is None:
            return None
        return Permit(self.role, self.generation)


class Handover:
    """只维护一名成员，任一时刻至多持有一个有效岗位。"""

    def __init__(self, initial: str, roles: frozenset[str]) -> None:
        self._roles = frozenset(roles)
        if initial not in self._roles or any(type(r) is not str or not r.strip() for r in self._roles):
            raise ValueError("岗位目录或初始岗位无效")
        self._lock = RLock()
        self._current = Assignment(0, 1, initial, None, None, self._roles)

    def snapshot(self) -> Assignment:
        with self._lock:
            return self._current

    def _base(self, expected: int) -> Assignment:
        current = self._current
        if type(expected) is not int or current.version != expected:
            raise Conflict("记录有更新，请重新核对")
        return current

    def _save(self, after: Assignment) -> Assignment:
        """在调用方锁内替换快照。只有真正换岗、撤销或恢复才轮换访问版本。"""
        before = self._current
        if (after.role is None) == (after.withdrawn is None):
            raise ValueError("须有且仅有一个当前岗位或已撤销岗位")
        if after.role is not None and after.role not in after.qualified:
            raise ValueError("当前岗位必须具备资格")
        if after.pending is not None and (after.role is None or after.pending == after.role):
            raise ValueError("申请目标与当前任岗不兼容")
        self._current = replace(
            after, version=before.version + 1,
            generation=before.generation + int(before.role != after.role),
        )
        return self._current

    def apply(self, expected: int, target: str) -> Assignment:
        with self._lock:
            state = self._base(expected)
            if state.role is None or state.pending is not None:
                raise ValueError("当前不能发起交接")
            if target == state.role or target not in state.qualified:
                raise ValueError("目标岗位相同或资格不符")
            return self._save(replace(state, pending=target))

    def approve(self, expected: int) -> Assignment:
        with self._lock:
            state = self._base(expected)
            if state.pending is None:
                raise ValueError("没有待审批的交接")
            if state.pending not in state.qualified:
                raise ValueError("目标岗位资格已失效")
            return self._save(replace(state, role=state.pending, pending=None))

    def reject(self, expected: int) -> Assignment:
        with self._lock:
            state = self._base(expected)
            if state.pending is None:
                raise ValueError("没有可退回的申请")
            return self._save(replace(state, pending=None))

    def revoke(self, expected: int) -> Assignment:
        """回收当前岗位并作废未办结申请，保留可重新核发的岗位名称。"""
        with self._lock:
            state = self._base(expected)
            if state.role is None:
                raise ValueError("已无有效岗位")
            return self._save(replace(state, role=None, pending=None, withdrawn=state.role))

    def restore(self, expected: int) -> Assignment:
        with self._lock:
            state = self._base(expected)
            if state.withdrawn is None or state.withdrawn not in state.qualified:
                raise ValueError("没有可重新核发的岗位或资格不足")
            return self._save(replace(state, role=state.withdrawn, withdrawn=None))

    def qualify(self, expected: int, role: str, enabled: bool) -> Assignment:
        with self._lock:
            state = self._base(expected)
            if role not in self._roles or type(enabled) is not bool:
                raise ValueError("资格变更参数无效")
            if (role in state.qualified) == enabled:
                raise ValueError("资格状态没有改变")
            updated = state.qualified | {role} if enabled else state.qualified - {role}
            after = replace(state, qualified=updated)
            if role == state.role and not enabled:
                after = replace(after, role=None, pending=None, withdrawn=role)
            return self._save(after)

    def allows(self, permit: Permit | None, required_role: str) -> bool:
        """旧页面每次发请求，都要与此刻的有效任岗比较。"""
        with self._lock:
            current = self._current
            return (
                permit is not None and type(permit.generation) is int
                and required_role == current.role and permit == current.permit()
            )


def scenario(events: list[str]) -> dict:
    if type(events) is not list or len(events) > 64:
        raise ValueError("事件必须是至多 64 项的列表")
    first, second = "登记岗", "复核岗"
    desk = Handover(first, frozenset({first, second}))
    old_page = desk.snapshot().permit()
    log = ["登记岗已生效，保留一个旧页面用于验证。"]

    def focus(state: Assignment) -> str:
        return state.pending or state.withdrawn or (second if state.role == first else first)

    def buttons(state: Assignment) -> dict[str, str]:
        target = focus(state)
        eligible = target in state.qualified
        actions = {}
        if state.pending:
            if eligible:
                actions["approve"] = "审批通过"
            actions["reject"] = "退回申请"
        elif state.withdrawn:
            if eligible:
                actions["restore"] = "复核并恢复"
        elif eligible:
            actions["apply"] = f"申请转到{target}"
        if state.role is not None:
            actions["revoke"] = "撤销当前授权"
        if state.pending or state.withdrawn or not eligible:
            if eligible:
                actions["expire"] = "模拟资格到期"
            else:
                actions["renew"] = "补齐资格"
        if state.version:
            actions["stale"] = "重放旧版审批"
        actions["check"] = "用旧页面验证"
        return actions

    for event in events:
        before = desk.snapshot()
        if type(event) is not str or event not in buttons(before):
            raise ValueError("当前不可执行该动作")
        version, target = before.version, focus(before)
        if event == "apply":
            desk.apply(version, target)
            log.append(f"申请转到{target}，原岗继续生效。")
        elif event == "approve":
            desk.approve(version)
            log.append(f"资格复核通过，原岗失效，{target}生效。")
        elif event == "reject":
            desk.reject(version)
            log.append("交接退回，原授权不变。")
        elif event == "revoke":
            desk.revoke(version)
            log.append("已撤销当前授权，一并清除未完成的交接。")
        elif event == "restore":
            desk.restore(version)
            log.append(f"复核资格后重新核发{target}，以前的授权仍然失效。")
        elif event in ("expire", "renew"):
            desk.qualify(version, target, event == "renew")
            log.append(f"{target}资格" + ("已补齐，仍需单独批准。" if event == "renew" else "已到期。"))
        elif event == "stale":
            try:
                desk.approve(version - 1)
            except Conflict:
                log.append(f"拒绝旧版审批，记录仍为第 {version} 版。")
            else:
                raise RuntimeError("过期的审批不应改变任岗")
        else:
            allowed = desk.allows(old_page, first)
            log.append("旧页面仍可办理登记。" if allowed else "旧页面不能再办理登记。")

    state = desk.snapshot()
    target = focus(state)
    eligible = target in state.qualified
    if state.pending:
        status = "等待审批" if eligible else "资格到期"
        summary = (f"申请转到{target}，获批前仍由原岗位决定权限。" if eligible
                   else f"{target}资格到期，不能批准交接。补齐资格后还要重新审批。")
    elif state.withdrawn:
        status = "授权已撤销"
        summary = (f"复核后可以重新核发{target}，旧页面不会恢复权限。" if eligible
                   else f"{target}资格已过期，必须先补齐资格，再单独申请恢复。")
    else:
        status = "岗位生效"
        summary = (f"当前仅持有{state.role}。申请、退回只更新记录，真正换岗才会使原授权失效。" if eligible
                   else f"当前仅持有{state.role}，转到{target}前要先补齐资格。")
    return {
        "title": "实验室岗位交接", "state": status, "summary": summary,
        "facts": [
            {"name": "有效岗位", "value": state.role or "无"},
            {"name": "申请交接", "value": state.pending or "无"},
            {"name": "记录版本", "value": str(state.version)},
            {"name": "授权版本", "value": str(state.generation)},
            {"name": "旧页面登记", "value": "允许" if desk.allows(old_page, first) else "拒绝"},
        ],
        "actions": [{"id": k, "label": v} for k, v in buttons(state).items()] if len(events) < 64 else [],
        "timeline": log[-6:],
    }


if __name__ == "__main__":
    print(json.dumps(scenario(["apply", "approve", "revoke", "restore", "stale", "check"]),
                     ensure_ascii=False, indent=2))
