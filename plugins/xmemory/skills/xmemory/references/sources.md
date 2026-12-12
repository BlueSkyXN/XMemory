# 选择和读取来源

按用户指定的来源端、项目或主题与时间窗口选材。执行端可以与来源端不同，维护对话不自动加入本批来源。

## 按资料定位

以下是已适配的默认布局。先核实用户选定的数据根。原生记忆和已导出的 Markdown 可直接读文件。用对应 Client Readers 0.4+ 的 `memory files` 查看已知文件和用途，需要目录归属时再加 `--resolve-project`。查询会话内容时，使用该客户端的会话入口。

| 客户端和读取技能 | 原生记忆 Markdown | 会话正文及辅助来源 |
|---|---|---|
| Codex (`read-codex`) | `~/.codex/memories/`、`~/.codex/memories_v2/` 中的 `memory_summary.md`、`rollout_summaries/*.md` 等。V1 另有 `MEMORY.md`、`raw_memories.md`。自动化记忆在 `~/.codex/automations/<id>/memory.md` | `~/.codex/sessions/`、`~/.codex/archived_sessions/` 下的 rollout JSONL 或 `.jsonl.zst`。标题日志为 `~/.codex/session_index.jsonl`，`~/.codex/state_*.sqlite` 的 `threads` 可补充线程元数据 |
| Claude Code (`read-claude`) | `~/.claude/projects/<编码项目>/memory/MEMORY.md` 及同目录主题 Markdown | `~/.claude/projects/` 下的会话 JSONL。原生 `sessionId` 和记录中的 `cwd` 可定位会话与工作区 |
| ZCode (`read-zcode`) | `~/.zcode/cli/memories/projects/<项目键>/memory/MEMORY.md` 及同目录主题 Markdown | `~/.zcode/cli/db/db.sqlite` 的 `session` 保存会话元数据，`message` 和 `part` 保存已适配的完整对话。界面的 `.zcode-session` 是引用，`~/.zcode/cli/rollout/model-io-*.jsonl` 是模型调用过程 |
| Qoder CN (`read-qodercn`) | `~/.qoder-cn/projects/<编码项目>/memory/`、`~/.qoder-cn/memory/`、`~/.qoder-cn/memories/<用户ID>/projects/<编码>/<分类>/` 和 `~/.qoder-cn/memories/<用户ID>/global/<分类>/` | CLI 使用 `~/.qoder-cn/projects/` 下的 JSONL。macOS 桌面版在 `~/Library/Application Support/com.qodercn.app.stable/main.sqlite` 保存会话表与消息表 |
| WorkBuddy (`read-workbuddy`) | `<工作区>/.workbuddy/memory/`、`~/.workbuddy/MEMORY.md`、`~/.workbuddy/memory/` 和 `~/.workbuddy/user-*/` 下的记忆文件 | `~/.workbuddy/projects/` 下的 JSONL 保存会话消息及工具事件 |
| Antigravity CLI (`read-antigravity`) | 当前适配布局中未发现原生记忆目录 | `~/.gemini/antigravity-cli/conversation_summaries.db` 保存标题与工作区，`~/.gemini/antigravity-cli/brain/<ID>/.system_generated/logs/transcript_full.jsonl` 保存正文。仅有 `transcript.jsonl` 时报告截断。walkthrough 和截图按过程产物取用 |

## 选择会话内容

用户指定原生记忆时，处理 `memory` 的文件或直接读 Markdown。摘要是摘要作者的转述。按请求区分两种时间范围。

- “最近一次聊到什么时候”用 `sessions list --time-basis dialogue` 核对最后一次问答。
- “整理上周的对话”先用 `sessions list --time-basis activity --since 起点 --until 终点` 查找会话，再对相关候选用 `sessions read --session 引用 --view dialogue` 带相同起止时间逐条核对。沿用用户指定的时区。活动跨度相交只表示可能有对话。后续又聊过的会话仍需核对窗口内的发言。已知原件可直接读，分段会话逐段核对。

保留时间未知的候选，未核实的消息不计入指定日期。检查每页的 `warnings` 和 `coverage`。出现 `session_scan_limit` 时缩小来源或提高 `--max-sessions` 后重查，翻页只能继续看已检查的结果。索引与原件冲突时按需用 `--catalog-metadata` 核对。遇到 `sqlite_wal_incomplete` 时记录归档缺口，不能据空结果判定没有历史。

会话抽取优先使用跨端一致的 `--view`：确认用户真实要求与手动命令用 `--view user`；查看 AI 面向用户的回复用 `--view assistant`；连贯阅读双方问答用 `--view dialogue`；核对工具请求、实际返回和有原生标记的进度用 `--view process`；展开含压缩摘要和上下文注入的全部可见事件用 `--view full`。需要更细组合时再用 `--role` 与 `--kind`。同一步调用工具的无阶段助手正文留在 `assistant` 和 `dialogue`，可通过 `with_tool_call` 与工具记录关联。工具调用只证明发起过请求，实际结果结合状态和返回内容判断。保留角色、类型和来源引用，再决定哪些内容可进入主记忆。

## 初始化和补证

1. 初始化时，每个指定客户端用一次 `memory files --format jsonl` 逐行取清单，检查各页告警，读到 `next_offset=null`。仅支持单页时按返回的 `next_offset` 续页。已知 WorkBuddy 工作区可传 `--project`。需要从历史确认或发现工作区时再加 `--resolve-project`，在同一次调用中复用归属。按清单切分互不重叠的文件批次，直读 Markdown 或用单进程 `memory read --path FILE [FILE ...]` 脱敏读取。连续读一篇长文用 `memory read --path FILE --format jsonl`，保留首行元数据，按 `next_text_offset` 核对连续性。并行提炼仅使用已取回的文本，由一个写入者整合到 XMemory。
2. 从入口和相关主题读起，按用户范围继续。把同一会话的索引、摘要、正文和过程产物关联起来。仅在结论需要追溯时，按原生 ID 或正文路径补读。未安装读取器且只拿到项目哈希或有损编码名时保留原键，不反猜工作区路径。
3. 已知 JSONL 或压缩会话用对应技能的 `sessions read --root FILE`，纯数据库会话按 ID 原地只读查询。遇到 `ambiguous_session` 时用 `sessions list --session ID` 列出候选，再按范围用 `--root FILE` 核对各段。同一线程的分段按同一来源计证。检索结果带 `snapshot_key` 时按该原件路径和对应快照续读。遇到 `ambiguous_project` 先核对项目归属。出现 `source_changed_during_read` 时丢弃受影响的片段，重新定位。缺少安全读事务所需的日志或读取能力时记录具体缺口。禁止为读取而复制客户端数据库、WAL、SHM 或整份来源文件。
4. 按实际安装的 `read-codex`、`read-claude`、`read-zcode`、`read-qodercn`、`read-workbuddy` 或 `read-antigravity` 技能查看命令。旧版本或缺少读取器时，普通文件仍可用宿主直接处理，专有格式按支持情况报告。

原生摘要可以作为输入，保留适用条件；与原始会话同源时合并使用，不为每个载体再写一份摘要。摘要不足以支持关键结论时才补读原件。

先用来源元信息与用户范围缩小候选，再读取一小批；不要先通读全部历史才声称有界选材。来源时间只帮助发现，事件顺序依据内容。未读完保留具体缺口，读取失败不算无价值。

开始采集前遵守入口中的整理约束。输入已有 XMemory 或原生记忆转述时，不把重复注入当作新的用户决定。内容没有新增价值允许无产出。
