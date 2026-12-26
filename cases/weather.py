"""一座虚构观测站。采样时刻、接收时刻、历史补报与实时读数分别管理。"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from enum import Enum
from threading import RLock


class BatchConflict(ValueError):
    """同一个批次编号出现不同观测，必须由上游核实。"""


class Outcome(Enum):
    LIVE = "更新实时读数"
    HISTORY = "只记入历史"
    DUPLICATE = "重复批次"


def _minute(value: int) -> None:
    if type(value) is not int or value < 0:
        raise ValueError("时间须为非负整数分钟")


@dataclass(frozen=True)
class Sample:
    batch: str
    observed_at: int
    degrees: float

    def __post_init__(self) -> None:
        _minute(self.observed_at)
        if type(self.batch) is not str or not self.batch.strip():
            raise ValueError("批次编号不能为空")
        if type(self.degrees) not in (int, float) or not -math.inf < self.degrees < math.inf:
            raise ValueError("只能接收有限数值")


@dataclass(frozen=True)
class Record:
    sample: Sample
    received_at: int
    outcome: Outcome


@dataclass(frozen=True)
class View:
    now: int
    online: bool
    live: Sample | None
    batches: int
    duplicates: int


class Station:
    """单站内存接收器，时间由调用方推进。断线期间可经独立渠道补录历史。"""

    def __init__(self, now: int, max_age: int = 10) -> None:
        _minute(now)
        _minute(max_age)
        self._lock = RLock()
        self._now = now
        self._max_age = max_age
        self._online = True
        self._live_from = 0
        self._last: Sample | None = None
        self._records: dict[str, Record] = {}
        self._duplicates = 0

    def tick(self, minutes: int) -> None:
        _minute(minutes)
        with self._lock:
            self._now += minutes

    def disconnect(self) -> None:
        with self._lock:
            if not self._online:
                raise ValueError("实时通道已经中断")
            self._online = False

    def connect(self) -> None:
        with self._lock:
            if self._online:
                raise ValueError("实时通道已连接")
            self._online = True
            floor = self._last.observed_at + 1 if self._last else self._live_from
            self._live_from = max(self._now, floor)
            self._last = None

    def record(self, batch: str) -> Record | None:
        with self._lock:
            return self._records.get(batch)

    def receive(self, sample: Sample, *, backfill: bool = False) -> Outcome:
        """幂等键为站内批次号。只有新的、仍新鲜的实时采样可改变当前读数。"""
        if type(backfill) is not bool or not isinstance(sample, Sample):
            raise ValueError("消息格式错误")
        with self._lock:
            previous = self._records.get(sample.batch)
            if previous is not None:
                if previous.sample != sample:
                    raise BatchConflict("批次编号已对应不同的采样内容")
                self._duplicates += 1
                return Outcome.DUPLICATE
            if sample.observed_at > self._now:
                raise ValueError("采样时间不能晚于接收时刻")
            if not self._online and not backfill:
                raise ValueError("实时通道已中断，请走历史补报")
            current = (
                not backfill
                and sample.observed_at >= self._live_from
                and self._now - sample.observed_at <= self._max_age
                and (self._last is None or sample.observed_at > self._last.observed_at)
            )
            result = Outcome.LIVE if current else Outcome.HISTORY
            self._records[sample.batch] = Record(sample, self._now, result)
            if current:
                self._last = sample
            return result

    def snapshot(self) -> View:
        with self._lock:
            live = self._last
            if not self._online or (live and self._now - live.observed_at > self._max_age):
                live = None
            return View(self._now, self._online, live, len(self._records), self._duplicates)


def _clock(minutes: int) -> str:
    day, minute = divmod(minutes, 1440)
    hour, minute = divmod(minute, 60)
    return (f"第 {day + 1} 天 " if day else "") + f"{hour:02d}:{minute:02d}"


def scenario(events: list[str]) -> dict:
    """独立重放合成采样。界面使用虚拟分钟，不读系统时钟。"""
    if type(events) is not list or len(events) > 64:
        raise ValueError("事件必须是至多 64 项的列表")
    station = Station(now=8 * 60, max_age=10)
    recent = Sample("1", 8 * 60, 19.5)
    station.receive(recent)
    log = ["08:00 收到首份观测，温度 19.5 ℃。"]

    def buttons(view: View) -> dict[str, str]:
        if view.online:
            result = {"pause": "模拟中断", "recover": "接收新观测", "late": "送达较早读数"}
            if view.live is not None:
                result["wait"] = "等待至读数过期"
        else:
            result = {"link": "只恢复连接", "recover": "恢复并接收新观测"}
        result.update(backfill="补传历史批次", duplicate="重送同一批次")
        return result

    for event in events:
        before = station.snapshot()
        if type(event) is not str or event not in buttons(before):
            raise ValueError("当前不可执行该动作")
        if event == "pause":
            station.tick(5)
            station.disconnect()
            message = "实时通道中断，隐藏旧读数。"
        elif event == "link":
            station.tick(1)
            station.connect()
            message = "连接恢复，等待新的采样。"
        elif event == "wait":
            station.tick(11)
            message = "距上次采样超过 10 分钟，实时栏暂时清空。"
        elif event == "duplicate":
            station.receive(recent, backfill=True)
            message = f"第 {recent.batch} 批重复到达，忽略这份副本。"
        else:
            number = before.batches + 1
            if event == "recover":
                station.tick(5)
                if not before.online:
                    station.connect()
                measured = station.snapshot().now
                value = 20 + (measured // 5 % 7) / 10
            elif event == "late":
                measured = before.live.observed_at - 1 if before.live else before.now - 15
                value = 18.6
            else:
                measured = before.now - 20
                value = 18.0
            recent = Sample(str(number), measured, value)
            outcome = station.receive(recent, backfill=event == "backfill")
            kind = {"recover": "新观测", "backfill": "补报", "late": "迟到观测"}[event]
            message = f"收到 {_clock(measured)} 的{kind}，{outcome.value}。"
        log.append(f"{_clock(station.snapshot().now)} {message}")

    view = station.snapshot()
    if not view.online:
        status = "实时中断"
        summary = "暂无实时读数。独立补录通道可以接收历史批次，补传不会让当前观测恢复。"
    elif view.live is None:
        status = "等待新观测"
        summary = "通道已连接，仍缺有效的新采样。旧批次和历史补传不能刷新实时读数。"
    else:
        status = "监测中"
        summary = "实时栏只显示有效期内的最新实时采样。迟到数据保留在历史中，重复批次不重复计数。"
    return {
        "title": "观测站断线与补传", "state": status, "summary": summary,
        "facts": [
            {"name": "实时读数", "value": f"{view.live.degrees:.1f} ℃" if view.live else "暂无"},
            {"name": "采样时刻", "value": _clock(view.live.observed_at) if view.live else "暂无"},
            {"name": "接收端时刻", "value": _clock(view.now)},
            {"name": "历史批次", "value": str(view.batches)},
            {"name": "重复到达", "value": str(view.duplicates)},
        ],
        "actions": [{"id": k, "label": v} for k, v in buttons(view).items()] if len(events) < 64 else [],
        "timeline": log[-6:],
    }


if __name__ == "__main__":
    print(json.dumps(scenario(["pause", "backfill", "duplicate", "recover", "late"]),
                     ensure_ascii=False, indent=2))
