# 两次盘点之间有什么变化

只在跨批次维护或核对变化时使用。普通接续直接[查阅记忆](../../xmemory-recall/SKILL.md)。没有旧清单时，按已有笔记的来源、项目和时间范围核读即可。不能从文件时间推断已经处理到哪一轮。

每台设备单独盘点。换机时只带走 Markdown 库，即使用户名和路径相同也要重新建立本机清单。已有知识仍按来源归并。对比两份 XMemory 用[跨库合并规则](maintenance.md#对比与合并另一份-xmemory)。

## 只读盘点

`$xm` 指向[共享脚本](../scripts/xmemory.py)。命令只输出 JSON，不调用模型，不写文件。默认只读原生记忆。第一次返回范围、校验值和来源定位，不含正文、会话标题或模型候选。需要保留跨次对照依据时，将标准输出放在本机私有工作目录，和共享 Markdown 库、公开仓库分开，路径和 ID 也按私有资料处理。每轮用新文件，不能把输出重定向到正在读取的基线。

```bash
python3 -B "$xm" changes --client codex --source both > first.json
python3 -B "$xm" changes --client codex --source both --baseline first.json > next.json
python3 -B "$xm" changes --client claude --project "$project"
python3 -B "$xm" changes --client antigravity --kind sessions --source both
```

- 先按[来源选择](sources.md)确认权限。Codex 默认核对两版线程摘要、V1 原始提取和手动笔记。只有允许核对线程索引时才加 `--with-state`。已知禁用、污染、当前维护或明确排除的线程跳过。未核资格不能推定已允许，无法确认身份的来源保留缺口。已知排除可重复指定 `--exclude-session ID`。
- 其他客户端默认只查原生记忆文件。WorkBuddy 全局和工作区分开，已知工作区用 `--project`。明确允许查会话归属时，非 Codex 客户端可用 `--resolve-project`，不与文件限定或独立输入混用。
- 只有授权查会话时才选 `--kind sessions`。agy 无独立记忆时可用此方式。按 `--source` 选择来源，必要时用 `--session-root` 定位原件。仅允许文件时遵循对应端的子会话限制。明确允许子会话时才加 `--include-subagents`，按父链去重。独立输入用 `--input`，不与本机混查。
- 比较使用同一客户端、资料类型、来源、工作区、排除范围和输入位置。变更范围时另起清单。只看数量加 `--summary`，只把变化和定位交给 Agent 加 `--only-changes`。这两种输出不能作为下次基线。脚本不自动保存或推进基线。

## 如何使用差异

先查本次的 `scan_complete` 和上次的 `baseline_scan_complete`，首次没有基线时后者为空。检查 `warnings`、`excluded`。原生记忆另报 `privacy` 预检计数和 `conflicts` 同版冲突或歧义的来源组数，按各副本的 `comparison` 回查。缺页或校验失败必须重取。部分清单只说明当时能看到什么。保留上次可信清单，单列未读范围，不能因一次缺失就消除已知来源。新基线只在相应范围已经核对、整理并回读后由维护者选用。清单本身不记录处理进度。

| 变化 | 后续处理 |
|---|---|
| `new`、`changed`、`version_added` | 用 [reuse](pipeline.md) 按线程、路径或记录引用核读。比较新增条件、范围与明确更正，相同工作只计一次。新出现可能是旧材料重新可见 |
| `project_changed` | 先确认项目归属，不能只看同名工作区或简称 |
| `activity`、会话的 `new` | 只是会话活动线索。查父链、时间、步骤和可用问答，再按需做 P1。只有索引或零步记录不作已完成任务 |
| `locations_only` | 正文集合相同，只有副本位置或表示变化。无需重复提炼。若有同版分歧或歧义，先核两侧 |
| `less_evidence`、`not_observed` | 部分材料或整个来源不再可见。保留既有记忆。需原话且在允许范围内时，用原线程 ID 定向核对文件、归档、压缩会话或数据库 |
| `unverified` | 身份或校验值不全，缩小范围再查。不得按“内容相同”跳过 |
| `unchanged`、`no_activity_signal` | 前者表示已核对的正文与定位相同，后者只说明会话元数据未显示活动。无法排除时间和条数都不变的正文修订 |

`snapshot` 按逻辑线程、会话、原生路径或独立记录分组，每个来源保留各版、后端及定位。未变项不进入 `changes`。同一条证据在文件和 SQL 之间移动，不增加独立来源。文件和 SQL 同版冲突时，保留双方，不能按较新、较短或排在前面的版本覆盖。重新出现的旧话也须服从入口更正和遗忘约束。

## 回读

由一个 Agent 只更新有实际变化的主题。先看用户最后的更正，再看当时的提问、回复与必要回执，保留适用条件和未验证项。新材料没有增加可靠知识时不改文件。暂时不看原件，仅通过共享库确认接下来怎么做、为什么、有什么例外。原生来源减少不构成用户要求遗忘。
