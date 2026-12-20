# 两次盘点之间有什么变化

需要脚本自动保存进度时使用 [collect](collection.md)。下文的 `changes` 只读，可以独立检查来源。两者的进度文件分别使用。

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

## 补查 Codex 整合记忆

原有线程清单继续使用。完整核对 Codex 原生记忆时，加一份独立的 `overview` 清单。它跟踪入口文件和 V1 `MEMORY.md` 中的一级标题及其全部子节。只看某一版时，在创建和比较清单时都指定 `--version v1` 或 `--version v2`。省略版本沿用两版。V2 只有入口时按现有文件处理。

```bash
python3 -B "$xm" changes --client codex --kind overview --version v1 > overview-first.json
python3 -B "$xm" changes --client codex --kind overview --version v1 --baseline overview-first.json > overview-next.json
python3 -B "$xm" reuse --client codex --path "$ref" --from-change "$digest"
```

初次按 `snapshot` 逐项选择。以后用 `changes[].id` 在本次 `snapshot` 中取对应行，或用 `--only-changes` 返回的 `sources`。把同一行的 `ref` 和 `digest` 传给 `reuse`。任务组只返回该组，入口和活动摘要各按单文件取回。长文沿用 [分段续读](pipeline.md)，按 `next_part` 和 `source_revision` 继续。来源变化后重新盘点，不用相似标题顶替。重名组先匹配相同正文，再比较剩下的变化。相同标题和正文只取一份。改名可能同时显示旧组消失和新组出现。未闭合的代码围栏会使任务组范围不明，核对后重试。没有一级标题的正文作为一组。清单不保存任务标题或正文。

仅当用户选定已保存的屏幕活动摘要时，另用 `--kind activity` 维护独立清单。它只查 Codex 的活动摘要文件，不录屏、不读取会话。与 `--kind sessions` 报告的会话活动变化分开。两类补充清单只读本机全局文件，不接受工作区、线程排除、数据库或独立输入等不相容的范围。限定项目或涉及不能读入的排除项时只查可限定的原件。

`review_only` 表示线索。先核对更正、遗忘与维护范围。活动和整合记忆可能引用同一回执，查明线程、原任务和发生时间后只计一次。同一组混有多项工作时，分别确认。导航只帮助定位。只有转述时按需保留带日期的报告和待核项，不能据此推定用户批准、已经上线或测试通过。已明确排除、身份不明或仅复述维护结果的部分不写入。

### 多组点读与维护来源

同一个 `MEMORY.md` 的多处变化可以在一条 `reuse --path` 命令里重复给出 `--from-change DIGEST`，每个值取自该文件的同轮清单。按第一次请求的顺序返回，重复项只取一次。每组每页至多 24,000 字符，续读时带齐原选择和修订号。按 `documents[].sources[0].digest` 归并各组，已结束的组不再返回。任一组已改变时整批重新定位。

普通路径和增量点读均把整合记忆、入口和活动摘要标成 `review_only`。两条路径都检查当前 Codex 线程 ID。仅这两类全局清单通过 `maintenance_threads` 列出本次和基线沿用的维护线程 ID，保存在本机私有清单中，汇总视图省略。后续 `changes --baseline` 自动沿用这些标记。用 `--maintenance-thread ID` 补充已知的旧维护线程。点读时对清单里的旧 ID 重复传入该参数，包括直接按路径读取时。需要支持 `--mark-thread` 的配套 Reader。此标记只用于已获准读取的全局文件，不提供按线程隔离的权限边界。旧线程没有可识别 ID 时，仍需依据原始工作和内容识别维护转述。

盘点和点读都识别独立的线程 ID，以及普通、压缩或分段的 Codex `rollout` 文件名中的逻辑线程 UUID。文件名末尾的分段 UUID 不作为线程。混合任务组只返回可独立定位的其他任务和仅引用这些任务的结论。遇到 `maintenance_overlap`、`excluded_session` 或覆盖不完整时，核对允许的原线程和遗漏范围，保留完整基线。

### 只记录已复核的条目

当维护转述反复出现，其他独立主题已经整理、回读成功时，可为 `overview` 或 `activity` 生成部分基线。仅检查或中断时保留原基线。沿用本轮的范围、维护线程和原基线，把本轮清单的 `revision` 和每个已复核的 `changes[].id` 交给命令。首次盘点没有基线时省略 `--baseline`，从 `snapshot` 的键中选择。

```bash
python3 -B "$xm" changes --client codex --kind overview --version v1 --baseline overview-first.json \
  --revision "$revision" --reviewed "$id" > overview-partial.json
python3 -B "$xm" changes --client codex --kind overview --version v1 --baseline overview-partial.json
```

命令重新盘点，只替换明确指定的 `new`、`changed` 项。可重复给出 `--reviewed ID`。未指定、消失、被排除的条目保留原值，新条目未确认时下轮仍会报告。混合任务组及同名组标为 `partial=true`，不能选入。修订变化、选项无效或存在无法定位到单项的缺口时整批退回，保留原清单后重试。

成功输出的 `xmemory/checkpoint-v1` 始终标记 `scan_complete=false`。下轮用它作为 `--baseline`，会看到 `baseline_checkpoint=true`。原先的缺口仍需重查。普通的不完整盘点只能帮助核查，不能用来生成部分基线。待所有变化和缺口都已核清，再改用完整清单。

## 由宿主重复执行

使用[单轮维护模板](../templates/maintenance-cycle.md)安排每次检查。宿主决定何时调用、可用的来源、私有清单位置及是否允许写入。一次只运行一个写入者。相同内容在多个来源中出现，先归并再更新。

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
