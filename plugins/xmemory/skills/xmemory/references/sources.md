# 选择和读取来源

按用户指定的来源端、项目或主题与时间窗口选材。执行端可以与来源端不同，维护对话不自动加入本批来源。

## 按资料定位

先核实用户选定的数据根。按来源使用对应的 Client Readers 0.10.0 或更新的兼容版本。脚本位于该读取技能的 `scripts/read.py`。独立安装时可核对该技能的 `references/output-memory.md` 是否包含下述预检和超限处理。

| 客户端和读取技能 | 原生记忆与提取记录 | 会话正文及辅助来源 |
|---|---|---|
| Codex (`read-codex`) | `~/.codex/memories/`、`~/.codex/memories_v2/` 中的 `memory_summary.md`、`rollout_summaries/*.md` 等。V1 另有 `MEMORY.md`、`raw_memories.md`。自动化记忆在 `~/.codex/automations/<id>/memory.md`。两版 SQLite 提取记录分别在 `~/.codex/memories_*.sqlite` 和 `~/.codex/memories_v2_*.sqlite` | `~/.codex/sessions/`、`~/.codex/archived_sessions/` 下的 rollout JSONL 或 `.jsonl.zst`。标题日志为 `~/.codex/session_index.jsonl`，`~/.codex/state_*.sqlite` 的 `threads` 可补充线程元数据和记忆资格。`~/.codex/thread_history_*.sqlite` 保存分页历史条目 |
| Claude Code (`read-claude`) | `~/.claude/projects/<编码项目>/memory/MEMORY.md` 及同目录主题 Markdown | `~/.claude/projects/` 下的会话 JSONL。原生 `sessionId` 和记录中的 `cwd` 可定位会话与工作区 |
| ZCode (`read-zcode`) | `~/.zcode/cli/memories/projects/<项目键>/memory/MEMORY.md` 及同目录主题 Markdown | `~/.zcode/cli/db/db.sqlite` 的 `session` 保存会话元数据，`message` 和 `part` 保存已适配的完整对话。界面的 `.zcode-session` 是引用，`~/.zcode/cli/rollout/model-io-*.jsonl` 是模型调用过程 |
| Qoder CN (`read-qodercn`) | `~/.qoder-cn/projects/<编码项目>/memory/`、`~/.qoder-cn/memory/`、`~/.qoder-cn/memories/<用户ID>/projects/<编码>/<分类>/` 和 `~/.qoder-cn/memories/<用户ID>/global/<分类>/` | CLI 使用 `~/.qoder-cn/projects/` 下的 JSONL。macOS 桌面版在 `~/Library/Application Support/com.qodercn.app.stable/main.sqlite` 保存会话表与消息表 |
| WorkBuddy (`read-workbuddy`) | `<工作区>/.workbuddy/memory/`、`~/.workbuddy/MEMORY.md`、`~/.workbuddy/memory/` 和 `~/.workbuddy/user-*/` 下的记忆文件 | `~/.workbuddy/projects/` 下的 JSONL 保存会话消息及工具事件。`~/.workbuddy/workbuddy.db` 的 `sessions` 提供索引 |
| Antigravity CLI (`read-antigravity`) | 当前适配布局中未发现原生记忆目录 | `~/.gemini/antigravity-cli/conversations/<ID>.db` 按步骤取可见问答，`conversation_summaries.db` 保存标题、工作区和部分索引分块。`brain/<ID>/.system_generated/logs/transcript_full.jsonl` 保留文件正文与过程。仅有 `transcript.jsonl` 时报告截断 |

## 文件和 SQLite 怎么选

- 已有清晰路径就点读。只查文件用 `--source file`，只查库用 `--source sqlite`。完整建库先按客户端运行 `memory check --source both --summary`。只查文件清单仍用 `memory files --format jsonl`。检查来源时不修改原件，没有原生记忆的端不自动改查会话。
- Codex 用 `memory check --source both --format jsonl` 按线程核对两版，限定版本加 `--version v1` 或 `--version v2`。只允许原生记忆时不加 `--with-state`。允许核对线程索引时加该参数，检查项目和 `memory_mode`。`enabled` 只说明允许生成，还要逐版核对当前提取、任务状态和整合选中标记。自动建库排除已知 `disabled`、`polluted` 及维护线程。身份或归属不能核实时保留缺口。资格未知时不扩大到原会话。
- SQL 正文用 `memory read --ref REF --format jsonl`，REF 取清单的 `source_ref`。查两版的主题用 `memory search --source both --query TEXT`。核进度用 `memory jobs --version v2 --thread ID`。处理成功、进入上次整合、实际被模型使用分别核对。保留版本、线程、字段、时间及必要位置，同一份提取只计一次。
- 已有独立材料可在这两类命令上指定 `--input PATH`，只接受对应 Reader 契约的 JSONL 或 SQLite。依次读取用户指定的材料。不要为满足格式另建库或导出正文。没有原生 SQL 表的客户端直接读取已适配的原件。
- 允许核实会话时，用 `sessions list --source both --session ID` 区分来源，再按完整 `session_ref` 读取。Codex 以物理段定位数据库消息，以逻辑线程合并。WorkBuddy 索引和 Qoder 迁移账本只作线索。Antigravity CLI 的文件和步骤库都可能留有独有问答。按作者、步骤、时间和正文对照，注意分支会话里沿用的历史。独立库只解已核对的问答字段，全文索引只供补查。

已确定会话或记忆身份后，可用[提取流程](pipeline.md)中的 `reuse` 和 `extract`。两种命令均通过 Reader 取材。前者直接交给整合 Agent，后者优先保留问答正文。Reader 只读，不负责写入或调用外部模型。

## 选取原生记忆

- 已知文件用 `memory read --path FILE [FILE ...]` 取经本地预检的片段。已知章节时单文件加 `--section N`。连续取长文可用 `memory read --path FILE --format jsonl`，按 `next_text_offset` 取所需范围，避免把全篇送入模型。不要用文件工具直接打开原生 Markdown，或将其复制、导出后绕过预检。
- 盘点用 `memory files --format jsonl`，一次枚举至 `next_offset=null`。默认不加 `--resolve-project`、`--project` 或 `--catalog-metadata`。已知 WorkBuddy 工作区可用 `--project` 指定。只读原生记忆时使用记忆文件和允许的提取库，不运行 `projects`、`memory locate/list` 或历史查询。缺少独立记忆时列缺口。
- 归属优先使用已知工作区、用户明确映射和记忆自身线索。不从哈希或有损目录名反推路径。Claude Code、Qoder CN、WorkBuddy 的归属解析可能打开会话，ZCode 可能查库。只有范围允许且确实需要时才在同一次清单里解析归属。候选不明确就留待核实。
- 检查 `warnings`、`coverage` 与续页信息。旧版、缺少读取器或遇到 `memory_file_too_large` 时报告该来源缺口，其他可读材料仍可用。`privacy_isolated` 和 `privacy_skipped` 只影响所标位置。按 `coverage.privacy` 记录隔离和跳过数量，继续查独立内容。依赖缺口的决定或更正保留待核。遇到 `privacy_precheck_failed` 时停止后续读取，报告原因，不复述可疑值。规则无法识别所有秘密。用户提供的已脱敏资料及本库 Markdown 仍可直接使用。

## 定向核实会话

“只读原生记忆”时，即使有摘要链接也不得展开会话。用户点名会话、核对原话，或关键条件缺失和冲突且允许补证时，可直达已知消息。对话证据够用就停止，避免先翻完多份摘要。按请求区分两种时间范围。

- “最近一次聊到什么时候”用 `sessions list --time-basis dialogue` 核对最后一次问答。
- “整理上周的对话”先用 `sessions list --time-basis activity --since 起点 --until 终点` 查找会话，再对相关候选用 `sessions read --session 引用 --view dialogue` 带相同起止时间逐条核对。沿用用户指定的时区。活动跨度相交只表示可能有对话。后续又聊过的会话仍需核对窗口内的发言。已定位原件时按下文点读相关段。

保留时间未知的候选，未核实的消息不计入指定日期。检查每页的 `warnings` 和 `coverage`。出现 `session_scan_limit` 时缩小来源或提高 `--max-sessions` 后重查，翻页只能继续看已检查的结果。索引与原件冲突时按需用 `--catalog-metadata` 核对。遇到 `sqlite_wal_incomplete` 时记录归档缺口，不能据空结果判定没有历史。

会话抽取优先使用跨端一致的 `--view`：确认用户真实要求与手动命令用 `--view user`；查看 AI 面向用户的回复用 `--view assistant`；连贯阅读双方问答用 `--view dialogue`；核对工具请求、实际返回和有原生标记的进度用 `--view process`；展开含压缩摘要和上下文注入的全部可见事件用 `--view full`。需要更细组合时再用 `--role` 与 `--kind`。同一步调用工具的无阶段助手正文留在 `assistant` 和 `dialogue`，可通过 `with_tool_call` 与工具记录关联。工具调用只证明发起过请求，实际结果结合状态和返回内容判断。保留角色、类型和来源引用，再决定哪些内容可进入主记忆。

使用对应 Reader 或能在交付前完成同等预检的宿主只读工具。已知 JSONL 或压缩原件用 `sessions read --root FILE`。遇到 `ambiguous_session` 时用 `sessions list --session ID` 核对候选，按选定路径和 `snapshot_key` 续读。同一线程的分段合为一个来源。单项另看 `truncated` 与 `next_text_offset`，必要时用 `--record` 和 `--text-offset` 展开。

数据库原位只读，串行按指定 ID 查询。禁止为读取而复制数据库、WAL、SHM、journal 或整份来源。忙锁或缺少安全读取条件时记录缺口。`source_changed_during_read` 时丢弃受影响的片段并重新定位。会话同样核对隔离位置和覆盖范围。预检失败立即停止，禁止退回原文。
