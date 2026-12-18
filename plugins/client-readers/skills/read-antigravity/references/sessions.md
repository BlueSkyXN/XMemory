# Antigravity CLI 来源格式

本适配器基于 Antigravity CLI 1.5.16 的实际记录结构实现，官方没有公开这些文件的格式；版本升级后先验证字段，不能把未知格式视为空历史。

数据根 `~/.gemini/antigravity-cli/`：

| 位置 | 用途 |
|---|---|
| `conversation_summaries.db` | 会话索引：标题、工作区、父会话、agent 名称与最近修改时间。另有部分已索引的问答 |
| `conversations/<会话ID>.db` | 独立会话库。按步骤提取已识别的用户输入和助手可见回答，核对会话 ID、序号、时间、类型和原始字节边界 |
| `brain/<会话ID>/.system_generated/logs/transcript_full.jsonl` | 会话正文，每行一个步骤 |
| 同目录 `transcript.jsonl` | 字段截断版；只有它时降级读取，报告 `truncated_transcript` 与逐条 `truncated_record` |

独立库的步骤以未公开结构的 protobuf 保存。只读已核对的问答字段，跳过工具参数、调用元数据和隐藏推理。`implicit/`、`annotations/` 和根目录的 `.pb`/`.pbtxt` 文件不解析。`brain/<会话ID>/` 下的 walkthrough 等产物和截图不纳入会话正文。Antigravity 2.0 桌面端与 IDE 的数据根本版未适配。

## 记录映射

每个步骤有 `step_index`、`source`、`type`、`status` 与 `created_at`，`record_id` 取 `step_index`；原件没有逐条会话 ID 与工作目录，`native_session_id` 和事件 `project` 为 null。

| source / type | 输出 |
|---|---|
| `USER_EXPLICIT` / `USER_INPUT` | 完整 `USER_REQUEST` 只取请求正文，附加设置和技能作为上下文。无封装时保留原消息。单独的 `/compact` 归到 `user_command`。`media` 为附件占位 |
| `MODEL` / `PLANNER_RESPONSE` | `content` 为助手消息；`tool_calls` 可按 `--kind tool_call` 选取；`thinking` 为隐藏推理，不输出 |
| `MODEL` / `GENERIC` | 工具结果，按 `--kind tool_result` 选取，附原生 `status`（`DONE`、`RUNNING`、`ERROR` 等）；截图等媒体只记 `attachments` 数量 |
| `SYSTEM` / `CHECKPOINT` | 压缩后的续接摘要，`kind: summary`、`role: context` |
| `SYSTEM` 或 `SYSTEM_SDK` / `SYSTEM_MESSAGE` | 系统注入的提醒、看板与成员消息，按 `--kind system_message` 选取，角色为 `context` |
| `SYSTEM` / `ERROR_MESSAGE` | API 重试与失败通知，按元数据跳过 |

工具调用和结果按步骤顺序排列，原件不保存调用 ID，`call_id` 为 null，不补造配对。其他 source/type 组合或字段类型不符时报告 `unsupported_body`。

## 会话、子会话与项目

会话 ID 取 `brain/` 下的目录名，`id_origin: brain_directory`。标题来自索引库，`title_origin: native_index`；索引缺失或没有该会话时报告缺口，标题、项目与父会话为 null。`transcript` 字段标明读取的是 `full` 还是 `truncated` 正文。

按正文文件或裸 ID 读取时可跳过索引，返回 `antigravity:file:<ID>`。需要标题、父会话或工作区时，加 `--catalog-metadata` 并用裸 ID 或正文路径查询。

索引中 `parent_conversation_id` 非空的会话是 swarm 成员或子代理，`variant: subagent`，`session_ref` 为 `antigravity:subagent:<ID>`，列表另给 `parent_session_id` 与 `agent_name`。默认只列顶层会话，加 `--include-subagents` 纳入；`--session` 点名子会话，或 `--root` 直接指定会话目录、正文文件时照常读取。`projects` 的会话计数同样只计顶层会话。

`projects` 与 `--project` 使用索引库的 `workspace_uris`：只识别本机 `file://` URI，百分号编码的中文等路径先解码。扫描数据根或 `brain/` 时，同时核对索引和会话目录。索引记有步骤的会话缺少正文或整个目录时，`transcript_missing` 会指出缺口。索引明确记为零步的空会话可跳过。指定单个会话或正文时，只核对所选来源。

`--session` 接受原生 ID、`session_ref` 和 Antigravity 回答里的 `conversation://<ID>` 链接。`--root` 可指定数据根、`brain/` 目录、单个会话目录或正文文件；不在数据根内的来源报告 `index_unavailable`。正文文件可能仍在写入，后续分页传首次返回的 `--snapshot`。

## 按会话核对 SQLite

- 在默认目录使用 `--source sqlite --session ID`，优先选择 `antigravity:steps:ID`。也可用 `--root` 指定单个会话库。后者只读该库，不能补查工作区。常规列表用总索引，点名会话或指定原件可读取索引尚未收录的库。
- 当前只支持 `step_format=0` 的问答。用户输入按原顺序拼接文本和命令名，两份表示都在时必须一致。助手只取可见正文，旧步骤的工具关联可能不全。解析不明、序号缺口、索引与步骤数量不符或单条问答载荷超过 8 MiB 时报告缺口。不能从未知字段推断作者或补齐正文。
- 独立库缺失时可用 `conversations_fts` 的问答索引。指定 `--session antigravity:fts:ID` 或直接指定总索引库时仅查分块，按 UTF-8 字节偏移还原，缺少逐步时间，标为部分结果。
- 文件与独立库各自可能多出早期片段、回退前的回答或上下文。按会话、步骤、时间、角色和正文交叉确认。步骤号相同仍可能对应不同消息，不能据此覆盖其中一条。查过程用文件，核对完再决定采纳哪些事实。
