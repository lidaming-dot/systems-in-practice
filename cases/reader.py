"""手工课的分步播放控制器。只处理事件和进度，不加载真实音视频。"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from threading import Event, RLock


class ProgressConflict(ValueError):
    """本地进度落后于已保存版本，应先由读者决定保留哪一份。"""


@dataclass(frozen=True)
class Step:
    key: str
    text: str
    duration_ms: int

    def __post_init__(self) -> None:
        if not all(isinstance(s, str) and s.strip() for s in (self.key, self.text)):
            raise ValueError("每步都需要标识与说明")
        if type(self.duration_ms) is not int or self.duration_ms < 1:
            raise ValueError("时长应为正整数毫秒")


@dataclass(frozen=True)
class Lesson:
    key: str
    revision: int
    steps: tuple[Step, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key.strip():
            raise ValueError("缺少课程编号")
        if type(self.revision) is not int or self.revision < 1:
            raise ValueError("课程版本应为正整数")
        if not isinstance(self.steps, tuple) or not self.steps or not all(
            isinstance(step, Step) for step in self.steps
        ):
            raise ValueError("需要非空步骤元组")
        if len({step.key for step in self.steps}) != len(self.steps):
            raise ValueError("课程中的步骤标识不能重复")


@dataclass(frozen=True)
class Bookmark:
    step: int
    position_ms: int
    version: int


class ProgressStore:
    """一个实例对应一个读者的一版课程，多个阅读窗口可以共用。"""

    def __init__(self, lesson: Lesson) -> None:
        self._lesson = lesson
        self._mark = Bookmark(0, 0, 0)
        self._lock = RLock()

    def load(self, lesson: Lesson) -> Bookmark:
        if lesson != self._lesson:
            raise ValueError("课程或版本不一致，请另选进度或显式迁移")
        with self._lock:
            return self._mark

    def save(self, lesson: Lesson, expected: int, step: int, position_ms: int) -> Bookmark:
        with self._lock:
            old = self.load(lesson)
            if type(expected) is not int or expected != old.version:
                raise ProgressConflict("另一个窗口已经保存过进度")
            if type(step) is not int or not 0 <= step < len(lesson.steps):
                raise ValueError("步骤超出课程范围")
            if type(position_ms) is not int or not 0 <= position_ms <= lesson.steps[step].duration_ms:
                raise ValueError("进度超出本步时长")
            self._mark = Bookmark(step, position_ms, old.version + 1)
            return self._mark


@dataclass(frozen=True, eq=False)
class Ticket:
    """仅本进程内的回调票据。以对象身份判断，不同窗口的同号票据互不通用。"""

    lane: str
    generation: int
    _stop: Event = field(default_factory=Event, repr=False)

    @property
    def cancelled(self) -> bool:
        return self._stop.is_set()


@dataclass(frozen=True)
class Snapshot:
    step: int
    position_ms: int
    phase: str
    ready: frozenset[str]
    generation: int
    base_version: int
    error: str


class Reader:
    """两路资源可以乱序就绪。播放位置由单独的时钟票据推进。"""

    def __init__(self, lesson: Lesson, store: ProgressStore) -> None:
        self.lesson = lesson
        self._store = store
        self._lock = RLock()
        self._tickets: dict[str, Ticket] = {}
        self._ready: set[str] = set()
        self._generation = 0
        self.restore()

    def snapshot(self) -> Snapshot:
        with self._lock:
            return Snapshot(self._step, self._position, self._phase, frozenset(self._ready),
                            self._generation, self._base, self._error)

    def ticket(self, lane: str) -> Ticket:
        with self._lock:
            if lane not in self._tickets:
                raise ValueError("当前没有这条通道的有效票据")
            return self._tickets[lane]

    def _drop(self, lane: str) -> None:
        ticket = self._tickets.pop(lane, None)
        if ticket is not None:
            ticket._stop.set()

    def _stop_all(self) -> None:
        for lane in tuple(self._tickets):
            self._drop(lane)
        self._ready.clear()

    def _accepts(self, ticket: Ticket) -> bool:
        return isinstance(ticket, Ticket) and self._tickets.get(ticket.lane) is ticket

    def _begin(self, step: int, position: int, paused: bool) -> None:
        self._stop_all()
        self._generation += 1
        self._step, self._position, self._error = step, position, ""
        if position == self.lesson.steps[step].duration_ms:
            self._phase = "done"
            return
        self._phase = "paused" if paused else "loading"
        for lane in ("voice", "motion"):
            self._tickets[lane] = Ticket(lane, self._generation)

    def move(self, step: int) -> None:
        """跳转或重播，先验证目标再取消旧步骤。"""
        with self._lock:
            if type(step) is not int or not 0 <= step < len(self.lesson.steps):
                raise ValueError("步骤不存在")
            self._begin(step, 0, False)

    def _play_if_ready(self) -> None:
        if self._phase == "loading" and self._ready == {"voice", "motion"}:
            self._phase = "playing"
            self._tickets["clock"] = Ticket("clock", self._generation)

    def ready(self, ticket: Ticket) -> bool:
        """返回 False 表示过期、重复或类型不符的回调，原状态保持不变。"""
        with self._lock:
            if not self._accepts(ticket) or ticket.lane == "clock" or ticket.lane in self._ready:
                return False
            self._ready.add(ticket.lane)
            self._play_if_ready()
            return True

    def advance(self, clock: Ticket, position_ms: int) -> bool:
        """接收本步的绝对播放位置。重复和较早的进度不应再次累加。"""
        with self._lock:
            if not self._accepts(clock) or clock.lane != "clock" or self._phase != "playing":
                return False
            end = self.lesson.steps[self._step].duration_ms
            if type(position_ms) is not int or not 0 <= position_ms <= end:
                raise ValueError("播放位置越界")
            if position_ms <= self._position:
                return False
            self._position = position_ms
            if self._position == end:
                self._stop_all()
                self._phase = "done"
            return True

    def pause(self) -> None:
        with self._lock:
            if self._phase not in ("loading", "playing"):
                raise ValueError("当前不能暂停")
            self._drop("clock")
            self._phase = "paused"

    def resume(self) -> None:
        with self._lock:
            if self._phase != "paused":
                raise ValueError("当前没有暂停")
            self._phase = "loading"
            self._play_if_ready()

    def fail(self, ticket: Ticket, reason: str) -> bool:
        with self._lock:
            if not self._accepts(ticket):
                return False
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("请记录失败原因")
            self._stop_all()
            self._phase, self._error = "error", reason
            return True

    def cancel(self) -> None:
        with self._lock:
            if self._phase not in ("loading", "playing", "paused"):
                raise ValueError("当前没有运行中的步骤")
            self._stop_all()
            self._phase = "cancelled"

    def retry(self) -> None:
        with self._lock:
            if self._phase not in ("error", "cancelled"):
                raise ValueError("当前没有需要重试的步骤")
            self._begin(self._step, self._position, False)

    def save(self) -> Bookmark:
        with self._lock:
            if self._phase not in ("paused", "done"):
                raise ValueError("请先暂停或完成本步")
            mark = self._store.save(self.lesson, self._base, self._step, self._position)
            self._base = mark.version
            return mark

    def restore(self) -> None:
        with self._lock:
            mark = self._store.load(self.lesson)
            self._base = mark.version
            self._begin(mark.step, mark.position_ms, mark.version > 0)


def example_lesson() -> Lesson:
    """新的合成手工课，时长仅用来驱动演示时钟。"""
    return Lesson("paper-corner", 1, (
        Step("triangle", "正方形纸沿对角线对折，长边朝向自己。", 6000),
        Step("pocket", "把上层顶角向下折到长边中点，压平折痕。", 8000),
        Step("corners", "把左右底角折向顶角，再把两个角尖塞进口袋。", 10000),
    ))


class _Demo:
    def __init__(self) -> None:
        self.lesson = example_lesson()
        self.store = ProgressStore(self.lesson)
        self.reader = Reader(self.lesson, self.store)
        self.late: list[Ticket] = []
        self.conflict = False
        self.log = ["打开折纸角书签课，第一步正等候语音和动画。"]

    def choices(self) -> dict[str, str]:
        state = self.reader.snapshot()
        actions: dict[str, str] = {}
        if state.phase == "loading":
            if "voice" not in state.ready:
                actions["voice"] = "语音准备好"
            if "motion" not in state.ready:
                actions["motion"] = "动画准备好"
            actions.update(pause="先暂停", fail="模拟加载失败")
        elif state.phase == "playing":
            actions.update(tick="播放两秒", finish="播完本步", pause="暂停", cancel="取消播放")
        elif state.phase == "paused":
            actions.update(resume="继续", cancel="取消本步")
        elif state.phase == "done":
            actions["repeat"] = "重播本步"
        else:
            actions["retry"] = "从中断处重试"
        if state.phase in ("paused", "done"):
            if not self.conflict:
                actions.update(save="保存进度", other="另一窗口先保存")
            if self.store.load(self.lesson).version:
                actions["restore"] = "读取已存进度"
        if self.late and state.phase in ("loading", "cancelled", "error"):
            actions["late"] = "旧语音迟到" if self.late[-1].lane == "voice" else "旧动画迟到"
        if state.phase != "paused":
            if state.step + 1 < len(self.lesson.steps):
                actions["next"] = "下一步"
            if state.step > 0 and len(actions) < 6:
                actions["back"] = "上一步"
        return actions

    def _remember_callbacks(self) -> None:
        if self.reader.snapshot().phase in ("loading", "playing", "paused"):
            self.late = [self.reader.ticket(lane) for lane in ("motion", "voice")]

    def apply(self, event: str) -> None:
        actions = self.choices()
        if type(event) is not str or event not in actions:
            raise ValueError("当前没有这个操作")
        state = self.reader.snapshot()
        note = actions[event]
        if event in ("next", "back", "repeat", "cancel", "fail", "restore"):
            self._remember_callbacks()
        if event in ("next", "back", "repeat"):
            target = state.step + {"next": 1, "back": -1, "repeat": 0}[event]
            self.reader.move(target)
            note = f"切到第{target + 1}步，仅接受这次发出的新请求。"
        elif event in ("voice", "motion"):
            self.reader.ready(self.reader.ticket(event))
            if self.reader.snapshot().phase == "playing":
                note += "，两路齐备，同步播放。"
        elif event in ("tick", "finish"):
            end = self.lesson.steps[state.step].duration_ms
            position = min(end, state.position_ms + 2000) if event == "tick" else end
            self.reader.advance(self.reader.ticket("clock"), position)
            note = f"本步进度到 {position // 1000} 秒。"
        elif event == "late":
            delayed = self.late.pop()
            if self.reader.ready(delayed):
                raise AssertionError("已取消的回调不能生效")
            note += "，已忽略，当前步骤和进度不变。"
        elif event == "pause":
            self.reader.pause()
        elif event == "resume":
            self.reader.resume()
        elif event == "cancel":
            self.reader.cancel()
            note = "已取消两路任务，保留当前播放位置。"
        elif event == "fail":
            lane = "motion" if "motion" not in state.ready else "voice"
            label = "动画" if lane == "motion" else "语音"
            note = label + "加载失败，已取消同一步的其他请求。"
            self.reader.fail(self.reader.ticket(lane), note)
        elif event == "retry":
            self.reader.retry()
        elif event == "save":
            try:
                mark = self.reader.save()
                note = f"已保存第{mark.step + 1}步，进度版本 {mark.version}。"
            except ProgressConflict:
                self.conflict = True
                note = "旧版保存被拒绝。保留本地位置，可读取另一窗口的新进度。"
        elif event == "other":
            other = Reader(self.lesson, self.store)
            other.move((state.step + 1) % len(self.lesson.steps))
            other.pause()
            mark = other.save()
            other.cancel()
            note = f"另一窗口把第{mark.step + 1}步存为版本 {mark.version}，本窗口还没刷新。"
        elif event == "restore":
            self.reader.restore()
            self.conflict = False
            mark = self.store.load(self.lesson)
            note = f"已读取版本 {mark.version}，回到第{mark.step + 1}步。"
        self.log.append(note)

    def screen(self) -> dict:
        state = self.reader.snapshot()
        step = self.lesson.steps[state.step]
        mark = self.store.load(self.lesson)
        status, summary = {
            "loading": ("等待资源", "让语音和动画以任意顺序就绪。也可先换到别的步骤，再接收旧回调。"),
            "playing": ("同步播放", "两路共用一个播放位置。试着暂停、取消或快速换步。"),
            "paused": ("已暂停", "计时停止。可以保存进度，或让另一个窗口先保存，再试本窗口能否覆盖它。"),
            "error": ("加载失败", state.error),
            "cancelled": ("已取消", "两路请求均已失效。重试会保留中断位置，旧回调不能启动播放。"),
            "done": ("本步完成", "可以保存进度、重播，或切换到其他步骤。"),
        }[state.phase]
        if self.conflict and state.phase in ("paused", "done"):
            status, summary = "进度冲突", "本窗口的进度较旧，保存未生效。可保留本地位置继续阅读，或读取已保存的版本。"
        inactive = state.phase in ("error", "cancelled", "done")

        def describe(lane: str) -> str:
            if inactive:
                return "已结束" if state.phase == "done" else "已取消"
            return "就绪" if lane in state.ready else "等待"

        return {
            "title": "折纸角书签分步阅读",
            "state": status,
            "summary": summary,
            "facts": [
                {"name": f"第{state.step + 1}步", "value": step.text},
                {"name": "本步进度", "value": f"{state.position_ms // 1000} / {step.duration_ms // 1000} 秒"},
                {"name": "资源", "value": f"语音{describe('voice')}，动画{describe('motion')}"},
                {"name": "进度版本", "value": f"本地 {state.base_version}，已存 {mark.version}"},
                {"name": "已存位置", "value": (f"第{mark.step + 1}步，第{mark.position_ms // 1000}秒"
                                               if mark.version else "尚未保存")},
            ],
            "actions": [{"id": key, "label": title} for key, title in self.choices().items()],
            "timeline": self.log[-6:],
        }


def scenario(events: list[str]) -> dict:
    """重放手工课控制事件。音视频就绪、失败与播放时钟均为手动注入。"""
    if type(events) is not list or len(events) > 64:
        raise ValueError("需要最多 64 个事件组成的列表")
    demo = _Demo()
    for event in events:
        demo.apply(event)
    view = demo.screen()
    if len(events) == 64:
        view["actions"] = []
    return view


if __name__ == "__main__":
    path = ["next", "late", "late", "motion", "voice", "tick", "pause", "save"]
    print(json.dumps(scenario(path), ensure_ascii=False, indent=2))
