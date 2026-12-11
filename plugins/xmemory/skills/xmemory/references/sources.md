# 选择和读取来源

按用户指定的来源端、项目或主题与时间窗口选材。执行端可以与来源端不同，维护对话不自动加入本批来源。

## 按资料定位

以下是已适配的默认布局。先核实用户选定的数据根。原生记忆与已导出的 Markdown 可以用宿主文件工具直接读。需要识别文件角色、脱敏或分段时，可用对应 Client Readers 0.4+ 的 `memory files`、`memory read --path FILE`。查询会话内容时，使用该客户端的会话入口。

| 来源端 | 原生记忆文件 | 会话正文与辅助来源 |
|---|---|---|
| Codex | `~/.codex/memories/`、`~/.codex/memories_v2/` 中的 `memory_summary.md`、`rollout_summaries/*.md` 等。V1 还有 `MEMORY.md`、`raw_memories.md`。自动化自身记忆在 `~/.codex/automations/<id>/memory.md` | `~/.codex/sessions/`、`archived_sessions/` 下的 rollout JSONL 或 `.jsonl.zst`。按序解压冷会话。会话标题可来自 `session_index.jsonl`，线程 SQLite 索引可补元数据 |
| Claude Code | `~/.claude/projects/<编码项目>/memory/MEMORY.md` 与同目录主题 Markdown | `~/.claude/projects/` 下的会话 JSONL，项目路径以记录中的 cwd 为据 |
| ZCode | `~/.zcode/cli/memories/projects/<项目键>/memory/MEMORY.md` 与同目录主题 Markdown | 当前适配的完整对话在 `~/.zcode/cli/db/db.sqlite` 的 `session`、`message`、`part`。界面的 `.zcode-session` 是会话引用，`rollout/model-io-*.jsonl` 保存模型调用过程 |
| Qoder CN | `~/.qoder-cn/projects/<编码项目>/memory/`、`~/.qoder-cn/memory/` 和旧版 `~/.qoder-cn/memories/` 分类目录 | CLI 读取项目 JSONL，macOS 桌面版从应用支持目录的 `com.qodercn.app.stable/main.sqlite` 读取会话 |
| WorkBuddy | `<项目>/.workbuddy/memory/`、`~/.workbuddy/MEMORY.md`、`~/.workbuddy/memory/` 与 `~/.workbuddy/user-*/` 下的记忆文件 | `~/.workbuddy/projects/` 下的会话 JSONL |
| Antigravity CLI | 当前适配的布局中未发现原生记忆目录 | `~/.gemini/antigravity-cli/brain/<ID>/.system_generated/logs/transcript_full.jsonl`。索引保存标题与归属，walkthrough、截图等过程产物按用户点名取用 |

## 选择会话内容

用户指定原生记忆时，处理 `memory` 的文件或直接读 Markdown。摘要是摘要作者的转述。需要确认用户原话时，按来源指向的会话读 `sessions read/search --role user`。问 AI 怎样回答时用 `--role assistant`。只读双方正文用默认范围。

核对执行时用 `--kind tool_call tool_result`；需要连同问答还原经过时用 `--kind message tool_call tool_result`。工具调用证明发起过请求，结果结合状态和返回内容判断。进度、摘要、代理消息或运行时上下文按具体需要另选。保留角色、类型和来源引用，再决定哪些内容可进入主记忆。

## 初始化和补证

1. 全量初始化时，对每个选定客户端列一次文件清单，续完分页。用这个清单分配互不重叠的文件批次，保留已读、待读与失败路径。各批共用清单，仅打开分到的文件。由同一个写入者整合到 XMemory。
2. 从入口和相关主题读起，按用户范围继续。把同一会话的索引、摘要、正文和过程产物关联起来。仅在结论需要追溯时，按原生 ID 或正文路径补读。只给项目哈希或编码名时保留原名，需要确认归属再查客户端元数据。
3. 已知 JSONL 或压缩会话用对应技能的 `sessions read --root FILE`，纯数据库会话按 ID 原地只读查询。缺少安全读事务所需的日志或读取能力时记录具体缺口。禁止为读取而复制客户端数据库、WAL、SHM 或整份来源文件。
4. 按实际安装的 read-codex、read-claude、read-zcode、read-qodercn、read-workbuddy 或 read-antigravity 技能查看命令。旧版本或缺少读取器时，普通文件仍可用宿主直接处理，专有格式按支持情况报告。

原生摘要可以作为输入，保留适用条件；与原始会话同源时合并使用，不为每个载体再写一份摘要。摘要不足以支持关键结论时才补读原件。

先用来源元信息与用户范围缩小候选，再读取一小批；不要先通读全部历史才声称有界选材。来源时间只帮助发现，事件顺序依据内容。未读完保留具体缺口，读取失败不算无价值。

开始采集前遵守入口中的整理约束。输入已有 XMemory 或原生记忆转述时，不把重复注入当作新的用户决定。内容没有新增价值允许无产出。
