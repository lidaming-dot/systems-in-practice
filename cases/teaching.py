"""用原句、反证和独立核验评阅两道结构化短答。所有角色均为本地规则。"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
import re


@dataclass(frozen=True)
class Rubric:
    """两次借阅册数决定变化值，给定的原因与结果配对决定解释项。"""

    before: int
    after: int
    pairs: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        if any(type(v) is not int or not 0 <= v <= 9999 for v in (self.before, self.after)):
            raise ValueError("册数必须是 0 到 9999 的整数")
        if not isinstance(self.pairs, tuple) or not self.pairs:
            raise ValueError("量规必须包含解释配对")
        for pair in self.pairs:
            if not isinstance(pair, tuple) or len(pair) != 2 or any(
                not isinstance(t, str) or not t.strip() or t != t.strip()
                or "，所以" in t or len(t.splitlines()) != 1 for t in pair
            ):
                raise ValueError("每组配对需要两条单行短语")


@dataclass(frozen=True)
class Answer:
    """页数来自提交清单，None 表示缺页，空字符串表示确认收到了空白页。"""

    name: str
    revision: int
    pages: tuple[str | None, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("缺少作答标识")
        if type(self.revision) is not int or self.revision < 1:
            raise ValueError("版次必须是正整数")
        if not isinstance(self.pages, tuple) or not self.pages:
            raise ValueError("需要非空页清单")
        if any(page is not None and not isinstance(page, str) for page in self.pages):
            raise ValueError("作答页应为文本，缺页请用 None 标记")


@dataclass(frozen=True)
class Quote:
    """页码从 1 开始，字符偏移从 0 开始，stop 指向引文后一个位置。"""

    name: str
    revision: int
    page: int
    start: int
    stop: int
    text: str


@dataclass(frozen=True)
class Finding:
    criterion: str
    points: int | None
    reason: str
    evidence: tuple[Quote, ...]


@dataclass(frozen=True)
class Decision:
    findings: tuple[Finding, ...]
    holds: tuple[str, ...]

    @property
    def total(self) -> int | None:
        """只要有待核项，整份作答就没有候选总分。"""
        if self.holds or len(self.findings) != 2 or any(f.points is None for f in self.findings):
            return None
        return sum(f.points for f in self.findings if f.points is not None)


def collect(answer: Answer) -> tuple[Quote, ...]:
    """举证角色逐行定位。保留不认识的行，不能把它们当作学生没答。"""
    rows: list[Quote] = []
    for page_no, page in enumerate(answer.pages, 1):
        if page is None:
            continue
        offset = 0
        for line in page.splitlines(keepends=True):
            text = line.strip()
            start = offset + len(line) - len(line.lstrip())
            if text:
                rows.append(Quote(answer.name, answer.revision, page_no,
                                  start, start + len(text), text))
            offset += len(line)
    return tuple(rows)


def _assess_change(text: str, rules: Rubric) -> int | None:
    if text == "持平":
        change = 0
    else:
        match = re.fullmatch(r"(增加|减少)([1-9][0-9]{0,3})册", text)
        if not match:
            return None
        change = int(match[2]) * (1 if match[1] == "增加" else -1)
    return int(change == rules.after - rules.before)


def _assess_explanation(text: str, rules: Rubric) -> int | None:
    if not text.startswith("可能因为"):
        return None
    cause, sep, effect = text.removeprefix("可能因为").partition("，所以")
    if not sep or not any(c == cause for c, _ in rules.pairs):
        return None
    if not any(e == effect for _, e in rules.pairs):
        return None
    return int((cause, effect) in rules.pairs)


def _challenge(label: str, candidates: tuple[Quote, ...], rules: Rubric,
               complete: bool) -> Finding:
    """质疑角色寻找抵触、越出量规的表达和缺页，重复同一句不会多得分。"""
    if not candidates:
        if complete:
            return Finding(label, 0, "完整作答未填写此项", ())
        return Finding(label, None, "材料待核，无法认定漏答", ())
    if len({q.text for q in candidates}) > 1:
        return Finding(label, None, "同一项出现不同答案", candidates)
    text = candidates[0].text[len(label):].strip()
    score = (_assess_change(text, rules) if label == "变化"
             else _assess_explanation(text, rules))
    if score is None:
        return Finding(label, None, "表达超出可判范围", candidates)
    if label == "变化":
        message = "方向与差值吻合" if score else "方向或差值不符"
    else:
        message = "原因与结果配对成立" if score else "选项存在但配对不符"
    return Finding(label, score, message, candidates)


def adjudicate(answer: Answer, rules: Rubric | None, proposed: tuple[Quote, ...]) -> Decision:
    """裁决角色重新从原件核对引用及覆盖面，再按量规收取各维意见。"""
    if rules is None:
        return Decision((), ("缺少评分细则",))
    expected = collect(answer)
    if Counter(proposed) != Counter(expected):
        return Decision((), ("引文有缺漏、重复或版本不符",))
    holds = [f"第{i}页缺失" for i, raw in enumerate(answer.pages, 1) if raw is None]
    grouped: dict[str, list[Quote]] = {"变化": [], "解释": []}
    for item in expected:
        label, sep, _ = item.text.partition(" ")
        if not sep or label not in grouped:
            holds.append(f"第{item.page}页有未识别的作答行")
        else:
            grouped[label].append(item)
    findings = tuple(_challenge(label, tuple(items), rules, not holds)
                     for label, items in grouped.items())
    holds.extend(f"{f.criterion}项{f.reason}" for f in findings if f.points is None)
    return Decision(findings, tuple(dict.fromkeys(holds)))


def evaluate(answer: Answer, rules: Rubric | None) -> Decision:
    """仅对当前版本评阅，不复用别人的证据或旧轮评分。"""
    return adjudicate(answer, rules, collect(answer))


def _example(mode: str) -> Answer:
    change = "变化 增加5册"
    why = "解释 可能因为新书摆在入口，所以更多人看见新书"
    pages = {
        "complete": (change, why),
        "partial": (change, ""),
        "missing": (change, None),
        "conflict": (change + "\n变化 减少5册", why),
        "free": (change, "解释 午休时有人在推荐这本书"),
    }
    return Answer("complete" if mode == "missing" else mode, 1, pages[mode])


def _actions(mode: str, has_rules: bool) -> dict[str, str]:
    choices = {"complete": "看完整回答", "partial": "看只答变化",
               "missing": "模拟第二页遗失", "conflict": "看矛盾回答", "free": "看自由表述"}
    del choices[mode]
    if mode == "missing":
        choices["complete"] = "补回第二页"
    if has_rules:
        choices["hide_rules"] = "暂时移走量规"
    else:
        choices["restore_rules"] = "恢复评分量规"
    return choices


def scenario(events: list[str]) -> dict:
    """从只答第一项开始重放，所有按钮只影响本次演示。"""
    if type(events) is not list or len(events) > 64:
        raise ValueError("需要最多 64 个事件组成的列表")
    rubric = Rubric(12, 17, (("新书摆在入口", "更多人看见新书"),
                            ("延长开放时间", "更多人有时间选书")))
    mode, has_rules = "partial", True
    timeline = ["收到两页作答，第二页为空白，按两项各一分评阅"]
    for event in events:
        actions = _actions(mode, has_rules)
        if type(event) is not str or event not in actions:
            raise ValueError("当前没有这个操作")
        if event in ("hide_rules", "restore_rules"):
            has_rules = event == "restore_rules"
        else:
            mode = event
        result = evaluate(_example(mode), rubric if has_rules else None)
        outcome = "待复核" if result.total is None else f"候选 {result.total} 分"
        timeline.append(f"{actions[event]}，{outcome}")

    sheet = _example(mode)
    report = evaluate(sheet, rubric if has_rules else None)
    points = report.total
    original = " / ".join("第2页缺失" if page is None else (page or "空白页")
                          for page in sheet.pages).replace("\n", "、")
    quotes = "、".join(f"第{q.page}页「{q.text}」" for q in collect(sheet))
    verdicts = "，".join(f"{f.criterion}项" + ("待判" if f.points is None else f"{f.points}分")
                         for f in report.findings)
    issues = "，".join(report.holds) or "，".join(f.reason for f in report.findings)
    if points is None:
        status = "待教师复核"
        summary = f"{report.holds[0]}。保留已能核验的原句，不给总分，不按零分统计。"
    else:
        status = "两项成立" if points == 2 else "已按项评阅"
        summary = f"候选 {points} / 2 分。{issues}。三个评阅角色均按本地规则运行。"
    return {
        "title": "借阅变化与评分依据",
        "state": status,
        "summary": summary,
        "facts": [
            {"name": "题目", "value": "周一借12册，周二借17册。计算变化，再配对一个可能的解释。"},
            {"name": "作答", "value": original},
            {"name": "举证", "value": quotes},
            {"name": "质疑", "value": issues},
            {"name": "裁决", "value": verdicts or "缺量规，无法确定分值"},
        ],
        "actions": ([{"id": key, "label": label} for key, label in _actions(mode, has_rules).items()]
                    if len(events) < 64 else []),
        "timeline": timeline[-6:],
    }


if __name__ == "__main__":
    print(json.dumps(scenario(["missing", "complete"]), ensure_ascii=False, indent=2))
