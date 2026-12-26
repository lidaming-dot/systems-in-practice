# 工程手记 · 出错的那一步

![一本书、一道门、一次交接、一本教材、一组台阶、一座观测站和两份同名文档](docs/seven.svg)

费用已经记入，回执却在半路丢了。此时页面上只有一个「重试」，再按一次会发生什么？

这里收录了七个从项目中提炼的工程问题。每个问题都可以亲手制造一次故障，再检查系统凭什么恢复。网页、命令行与可选的智能体工具调用同一份 Python 规则，所有数据均为合成样本。这里展示的是独立重写的实验，未包含原单位代码、生产数据、模型权重或真实服务。

*Seven reproducible engineering cases with an offline web UI, a JSON CLI and an optional read-only MCP server.*

## 先试一个

使用完整安装的 **Python 3.12 或更新版本**，包含标准库 SQLite。下载仓库 ZIP 解压，或克隆后进入含有 `run.py` 的目录。网页和命令行无需安装其他包。

```sh
python run.py --open
```

选「办公助手」，拟登记印制费 15 元，选择「确认后丢失回执」。先查原回执，再重复同一确认。原先两笔共 50 元，最后应为三笔共 65 元。切到财务身份，明细会消失。切到访客，连汇总也不应保留。

如果浏览器没有自动打开，可复制终端中的本机地址。按 `Ctrl+C` 停止。使用 macOS 或 Linux 时，命令中的 `python` 也可以换成 `python3`。

## 七个入口

| 场景与图解 | 最值得观察的一步 | 源码 · 测试 |
| --- | --- | --- |
| [教学评阅](docs/teaching.md) | 空白可以按项计分，缺页必须先补齐证据 | [举证与复核](cases/teaching.py) · [测试](tests/test_teaching.py) |
| [办公助手](docs/office.md) | 切换身份会使先前的查询和待确认操作失效 | [授权与幂等](cases/office.py) · [测试](tests/test_office.py) |
| [实验室岗位交接](docs/lab.md) | 换回原岗位后，第一次任岗的页面仍要失效 | [双版本](cases/lab.py) · [测试](tests/test_lab.py) |
| [交互教材](docs/reader.md) | 翻页后到达的旧语音不能启动新页的动画 | [异步回调](cases/reader.py) · [测试](tests/test_reader.py) |
| [培训作业](docs/training.md) | 截止后可以重取旧回执，不能补出从未收到的提交 | [时间边界](cases/training.py) · [测试](tests/test_training.py) |
| [观测采集](docs/weather.md) | 恢复连接、补传历史和收到新观测是三件事 | [事件时间](cases/weather.py) · [测试](tests/test_weather.py) |
| [文档迁移](docs/reports.md) | 两份等长同名附件互换，总字节数仍可能正确 | [整批事务](cases/reports.py) · [测试](tests/test_reports.py) |

## 在终端重放

```sh
python run.py list
python run.py demo teaching missing
python run.py demo teaching missing complete
python run.py demo office prepare lose retry retry
python run.py check
```

`demo` 返回 JSON。先读 `state` 和 `summary`，再检查 `facts` 中的可见事实。下一步只能从 `actions` 里面选一个 `id`，追加到原命令末尾。网页下方的「参考路径与命令」也能显示当前操作序列。

一个实验只有一条路径。服务每次从空状态重放整个序列，最长 64 步，页面地址中的片段保留操作编号。于是两个标签可以走两条不同的路，不需要共享会话。回退一步相当于重放较短的序列，业务上的撤销则是另一条有前提的事件。

```mermaid
flowchart LR
    UI[浏览器] --> Local[本机 HTTP]
    Local --> Replay[检查案例与路径]
    CLI[命令行] --> Replay
    Agent[可选 MCP 客户端] --> Pipe[本机标准输入输出]
    Pipe --> Replay
    Replay --> Case[创建独立样本并逐步重放]
    Case --> Result[可见事实、合法动作、最近事件]
```

## 给智能体的对照实验

[experiment.py](experiment.py) 可选。安装了 [uv](https://docs.astral.sh/uv/) 时，在仓库根目录运行下列命令即可启动一对真实的本机 MCP 客户端和服务进程，逐一比较七个案例与命令行结果。首次运行需要获取脚本中锁定版本的 [MCP Python SDK](https://py.sdk.modelcontextprotocol.io/v2/) 及其依赖。无需模型或 API 密钥。

```sh
uv run experiment.py --check
```

要连接支持 stdio 的客户端，将启动程序设置为 `uv`，参数依次为 `run` 和本机 `experiment.py` 的绝对路径，不加 `--check`。普通网页无需运行此服务。

- `list_cases` 返回七个案例及其起点动作。
- `replay_case` 接收 `case` 和 `steps`，返回当前画面。空数组代表起点。
- `compare_paths` 对同一案例的两条独立路径做对照。例如用以下参数检查重复确认。

```json
{
  "case": "office",
  "first": ["prepare", "lose", "retry"],
  "second": ["prepare", "lose", "retry", "retry"]
}
```

检查 `changedFacts` 是否为空，再比较两侧的最后一条事件。前者回答「可见金额变化了吗」，后者结合两条路径回答「是否又试了一次」。相同画面不能证明所有内部状态相同。

## 复核和边界

[统一入口](run.py) 只监听本机回环地址，启动时读取 [四个静态文件](web/)，不提供任意文件访问。[入口测试](tests/test_entry.py) 核对同源要求、并发隔离、网页路径和命令行返回。每个案例另有独立测试，也可以只运行一组。

```sh
python -B -m unittest discover -s tests -p "test_office.py" -v
```

教学评阅使用确定性规则，播放器模拟的是事件先后，采集站使用虚拟时钟，迁移仅写入内存 SQLite。这里可以观察业务不变量与失效条件。若要测量真实模型质量、分布式一致性或设备吞吐量，需要另建相应环境。请勿把演示服务暴露到公网。

如需增加案例，可参照现有 `cases`、`docs` 和 `tests`，在 `run.py` 注册新的 `scenario`，在 `web/app.js` 补充题目和一条可复现路径，同时更新插图和可选工具的案例清单。仓库用 [文件清单](.gitignore) 控制默认收录范围，新增文件需显式加入。
