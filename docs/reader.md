# 换到第二步，第一步的语音才到

一堂折纸角书签课有三步。读者刚从对折跳到折口袋，上一页的语音和动画才加载好。如果播放器只看“语音已到、动画已到”两个布尔值，就可能在新页上启动旧页的内容。

这里用一个分步播放控制器验证两个约束。每条资源回调只能作用于发出请求时的那次播放。用户暂停、继续、取消或打开另一个窗口，都不能让已经失效的回调恢复效力。示例只模拟资源、时间与进度事件，不下载或播放音视频。

## 运行

在仓库根目录使用 Python 3.11 或更新版本。

```bash
python -B cases/reader.py
python -B -m unittest discover -s tests -p "test_reader.py" -v
```

脚本输出第二步暂停在第 2 秒的 JSON 画面。事件轨迹包含一次旧语音返回和一次旧动画返回。两者均被忽略，存下的书签属于第二步。

## 用一次切页检验过期回调

```python
from cases.reader import Reader, ProgressStore, example_lesson

lesson = example_lesson()
reader = Reader(lesson, ProgressStore(lesson))
first_voice = reader.ticket("voice")
reader.move(1)
assert first_voice.cancelled
assert not reader.ready(first_voice)

reader.ready(reader.ticket("motion"))
assert reader.snapshot().phase == "loading"
reader.ready(reader.ticket("voice"))
clock = reader.ticket("clock")
reader.advance(clock, 2000)
reader.pause()
print(reader.save())
reader.resume()
assert not reader.advance(clock, 7000)
assert reader.snapshot().position_ms == 2000
```

输出 `Bookmark(step=1, position_ms=2000, version=1)`。代码按从 0 开始的步骤下标调用，界面从第 1 步起展示。最后一条来自旧时钟的进度即使更大，也没有资格推进恢复后的播放。

## 状态与票据

```mermaid
stateDiagram-v2
    [*] --> Loading
    Loading --> Playing: 两路有效回调均就绪
    Loading --> Paused: 暂停
    Playing --> Paused: 暂停并作废时钟
    Paused --> Loading: 继续时仍缺资源
    Paused --> Playing: 继续且资源齐全
    Loading --> Error: 加载失败
    Playing --> Error: 播放故障
    Playing --> Cancelled: 取消
    Error --> Loading: 保留位置并重新请求
    Cancelled --> Loading: 重试
    Playing --> Done: 到达本步末尾
    Done --> Loading: 重播或跳转
```

图中列出常用路径。跳转可以从任何状态开始，先确认目标存在，再作废当前所有票据并申请新一代资源。同一步重新打开也会换票据。取消通知通过线程事件传出，工作线程可以检查 `ticket.cancelled` 提前退出。就算它没有及时退出，控制器也会在锁内核对票据身份，迟到的数据不会生效。

准备语音和动画可以并发。两者齐备以前不产生播放时钟。暂停只撤销时钟，资源在暂停时加载完成也不会自动播放。恢复会按需创建新时钟。计时器传本步已经播放到的绝对毫秒数，较早或重复的位置不会累加。故障和主动取消都会撤销所有通道，重试保留原播放位置，要求加载方把媒体定位到该位置再报告就绪。

## 接口速查

| 操作 | 行为 |
| --- | --- |
| `Lesson(key, revision, steps)` | 一版不可变课程。每个 `Step` 具有唯一标识、手工说明和正整数时长 |
| `ProgressStore(lesson)` | 单个读者的一版课共用进度，初始版本为 0 |
| `Reader(lesson, store)` | 从存储位置打开。已存的未完成步骤保持暂停，已完成步骤保持完成 |
| `move(index)`、`ticket(lane)` | 跳转并取当前票据。资源通道为 `voice`、`motion`，播放时另有 `clock` |
| `ready(ticket)`、`advance(clock, position_ms)` | 接收加载成功或播放进度，返回是否接受。过期票据返回 `False` |
| `pause()`、`resume()`、`cancel()` | 暂停、恢复、撤销当前任务。重复或不允许的控制动作抛出 `ValueError` |
| `fail(ticket, reason)`、`retry()` | 接受当前票据的故障，记录原因。中断后可以重新申请两路资源 |
| `snapshot()`、`save()`、`restore()` | 读取一致的快照，在暂停或完成时保存，或明确以存储记录替换本地位置 |
| `scenario(events)` | 从头重放最多 64 个当前可见事件。非法输入和隐藏按钮抛出 `ValueError` |

## 三种不同的版本

课程版次决定一步对应的内容。换了课程、修订版或步骤顺序，原存储拒绝直接套用旧位置。播放代次跟随窗口里的跳转和重试变化。数字只用于观察，回调真正核验的是票据对象身份，所以两个窗口都在第一代也不能互相接管。书签版本用于检测同时写入。每次保存都要带上读到的基准版本，过时则抛出 `ProgressConflict`，已存书签和本地位置都不会被覆盖。

可以重放 `["motion", "voice", "tick", "pause", "other", "save"]`。另一窗口先存了第二步，本窗口保留第一步第 2 秒，并显示进度冲突。再追加 `"restore"`，明确采用已经保存的第二步。故障路径可用 `["voice", "fail", "retry", "late", "late", "voice", "motion"]`，预期重新进入播放，旧的两个通知不起作用。

## 并发、开销与限制

一个阅读窗口用一把锁串行改变状态，进度存储使用另一把锁，在同一临界区比较版本和写入。调用顺序固定为窗口再到存储，存储不会反过来调用窗口。单次回调与转页只处理固定数量的票据，时间、额外空间均为 O(1)。课程初始化检查步骤标识需要 O(n) 时间及空间，校验一份独立构造的同版课程时可能还需逐步比较内容。

测试覆盖不同完成顺序、同页重入、故障后恢复、暂停期间加载、旧计时器、播放时间边界、双线程同时保存以及两路回调与取消同时发生。三路事件的先后次序可以不同，取消返回且三路都结束后必须留在已取消状态。

书签存在内存中，关闭进程后不会保留。票据靠当前进程的对象身份匹配，不能直接序列化后跨设备使用。跨进程实现需要独立的会话和请求标识、可靠存储及带版本条件的原子写入。真实音画同步还涉及解码器、设备时钟和缓冲策略，超出这个控制器的验证范围。
