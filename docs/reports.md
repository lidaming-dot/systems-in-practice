# 文档馆搬迁，核对借阅单与同名附件

两张借阅单都带着一份“说明.txt”。一张记录已归还，另一张记录已续借。两份附件大小相同，若内容被交换，单据总数与文件总字节数都不会变化。

这个示例把原清单和待迁内容分开保存，再按单号逐份核对。目标端只在内存 SQLite 中建表，使用 BLOB 保存字节内容。原件、批次和附件均为合成数据，退出后不保留。

## 最短运行方式

在仓库根目录使用 Python 3.11 或更高版本运行，依赖标准库中的 SQLite 支持。

```sh
python -B cases/reports.py
python -B -m unittest discover -s tests -p "test_reports.py" -v
```

脚本先交换两份等长附件，再从原件修复。接着模拟写到一半中断，重试后逐件打开复核。最终目标库有两张单据、两份附件，共 54 字节。

## 重现一次失败与恢复

```python
from cases.reports import scenario

steps = ["corrupt", "repair", "interrupt", "retry", "verify", "retry", "rollback"]
for end in range(len(steps) + 1):
    result = scenario(steps[:end])
    print(result["state"], {x["name"]: x["value"] for x in result["facts"]})
```

| 最近一步 | 预期状态 | 目标单据和附件数量 |
| --- | --- | --- |
| corrupt | 长度相同，内容摘要不匹配 | 0 和 0 |
| repair | 换回可信原件，预检通过 | 0 和 0 |
| interrupt | 写完首件后抛出异常，整批回滚 | 0 和 0 |
| retry | 新事务重新核验并迁入 | 2 和 2 |
| verify | 从每张借阅单打开附件，逐件核对 | 2 和 2 |
| retry | 已有批次与清单一致，复用回执 | 2 和 2 |
| rollback | 按回执撤回这一批 | 0 和 0 |

另可从空列表开始使用 `missing` 模拟缺件，或用 `duplicate` 模拟清单重号。`dry_run` 只读检查，`migrate` 直接执行完整事务。每次调用 `scenario(events)` 都重新建一个独立内存库，只接受最多 64 个当前可见按钮编号组成的列表。下一步可用的按钮见返回字典的 `actions`。不合法的输入和顺序引发 `ValueError`。

```mermaid
flowchart TD
    A[原清单和待迁字节] --> B[只读预检]
    B -->|缺件或重号或摘要不符| C[按可信原件修复]
    C --> B
    B -->|通过| D[开启事务并重新核验]
    D -->|同批且目标仍完整| E[复用回执]
    D -->|新批次| F[写入单据和附件]
    F -->|中断或复核失败| G[整批回滚]
    G --> D
    F -->|逐件回读通过| H[提交并返回回执]
    H -->|主动撤回| I[新事务仅删除本批]
```

## 数据和接口

`Item.describe(reference, source_key, name, data)` 在取得可信原件时生成清单条目，记录单号、来源键、显示名、长度和 SHA-256 摘要。迁移时保留这份清单，不能用待检查的数据重新计算预期摘要。单号在目标馆内唯一，显示名称可以重复。

`Bundle(batch, items, files)` 复制并冻结清单及来源键到字节内容的映射。空文件允许存在，缺件、清单外多出的文件和重号须先解决。`example()` 构造两张借阅单。可以直接调用领域接口，手动试一次完整的迁入与撤回。

```python
from contextlib import closing
from cases.reports import Archive, example

source = example()
with closing(Archive()) as db:
    assert not db.dry_run(source).issues
    receipt = db.migrate(source)
    assert db.read("甲") == source.files["a"]
    assert db.migrate(source) == receipt
    db.rollback(receipt)
    assert db.totals().attachments == 0
```

`dry_run` 返回检查问题和可复用的已有回执。预检不会占住单号。在正式迁入的事务里重新检查，可以发现预检后被另一批抢先使用的单号。批次内容按单号等字段排序后生成指纹，因此调换清单行的顺序不影响重试。已有批次还会复查目标内容，若目标字节已损坏就中止。

## 两种回滚分别解决什么

给 `migrate` 传入 `interrupt_after=1` 会在首张单据及其附件写入后抛出 `InterruptedError`。数据库事务恢复到写入前的状态，已完成的其他批次保持原样。可直接重试整批。

`rollback(receipt)` 则是提交后的显式撤回。先检查签发回执的文档馆，再核对自增序号、批次号和清单指纹，最后通过外键级联移除本批。即使两个馆都从第一批开始导入同一份清单，也不能互用对方的回执。旧回执不能撤回在同一馆内重新迁入的新批次。回执仅在创建它的内存馆会话内使用，不能充当用户身份凭据。

## 性能、并发与测试范围

设清单含 n 件、总字节数为 b，目标共有 m 张单据。摘要检查扫描 O(b) 字节，清单指纹排序为 O(n log n)，按索引检查单号约为 O(n log(m + 1))。目标内容与数据库都驻留内存，适合小样本演练。

多个线程共享同一对象时，锁保护连接，事务内的唯一约束和外键约束维护批次关系。测试涵盖并发重试、写入后核验失败、目标损坏、同名文件、空文件、清单重排、跨批重号及旧回执。此处的原子性来自元信息和内容共用一次 SQLite 事务。跨数据库与文件存储的实际搬迁，还需独立处理快照时点、增量变更、分段恢复和跨存储对账。
