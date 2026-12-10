# 输出、分页与读取边界

脚本使用 Python 3.9+ 标准库。只向 stdout 返回结果；不改客户端文件、不创建检索库、不联网、不触发模型、不写 XMemory。普通调用默认 JSON，需要可读导出时用 `--format markdown`；用户要求保存时再把 stdout 保存到明确的本地文件。

## 按文件或会话定位

已知单个正文文件可直接 `sessions read --root FILE`，从该文件的客户端格式确定会话身份。Codex 的 `.jsonl.zst` 从原件流式解压。按 ID 读取或检索时先核对匹配文件名的正文，失配才在扫描限额内展开其他文件。多个显式来源都参与核对。Qoder CN 默认来源中，裸 ID 命中 CLI 正文后即返回，完整的 `qodercn:desktop:<ID>` 直接定位桌面库。ZCode 的数据库会话使用 `--session` 指定 ID。

`coverage.source_scope=specified_file` 指选定文件，`targeted_session` 指已定位的会话。要检查改名副本、其他来源中的相同 ID 或索引字段，使用 `--catalog-metadata` 或完整列表。Codex 列表先从 `session_index.jsonl` 补标题，缺项才查可用的线程数据库。定向读取正文无需标题索引。

## 选择作者与事件

`sessions list` 只列会话元数据。读取与检索的信封为 `object_type=session`。原生记忆使用独立的 `memory` 命令，信封为 `object_type=memory`，其中的 `role` 表示记忆文件用途。

| 想看什么 | 给 `sessions read/search` 的参数 |
|---|---|
| 用户消息和 AI 回答正文 | 默认，或 `--kind message` |
| 用户原话 / AI 回答正文 | `--role user` / `--role assistant` |
| 正文及工具调用、工具结果 | `--kind message tool_call tool_result` |
| 只核对调用 / 只核对结果 | `--kind tool_call` / `--kind tool_result` |
| 助手进度、用户手动命令、压缩摘要、附件占位、代理通信、运行时上下文 | 分别选 `commentary`、`user_command`、`summary`、`attachment`、`agent_message`、`system_message` |

`--kind` 可多选，和 `--role` 取交集。例如 `--kind message commentary --role assistant` 返回助手回答和可识别的进度。`--role tool` 单独使用时选工具结果，`--role context` 单独使用时选摘要和运行时上下文。工具调用的角色是 `assistant`，工具结果是 `tool`。可识别的手动命令为 `role=user, kind=user_command`，其本地执行输出为 `tool_result`。旧 `--include-tools` 仍是包含所有已支持可见事件的宽范围入口，与 `--kind` 互斥。

`coverage.event_kinds` 和 `coverage.role` 记录本次范围。列表的事件类型为空数组。筛选先于工具参数和返回值的序列化、关键词匹配、分页与精确展开。混存于同一原件的记录仍需解析结构；解析缺口随覆盖信息报告。Markdown 逐条标出角色和事件类型。

Codex 按内容块的原生来源标记区分用户输入与宿主注入，并识别 `phase=commentary/final_answer`。缺少标记的旧记录按已知完整上下文包裹及原生角色处理。Claude 风格记录按压缩标记、通知来源与工具块识别。ZCode 按消息语义区分用户输入、助手回答、摘要和运行时通知。客户端未记录回答阶段时，可见的普通助手消息归入 `message`。隐藏推理不属于任何可选类型。

## 返回信息

0.2.0 调用改为 `read.py sessions list/read/search`。会话历史线格式 `schema=conversation-readers/v1` 与 session_ref 保持原样；保留旧 schema 字符串是兼容约定。共同信封增加 runtime，报告当前解释器与选用 zstd 后端。

0.1.6 为加法更新：Codex 列表与读取事件新增 `thread_source`、`parent_session_id`（来自 `session_meta.payload.parent_thread_id`）、`agent_path`，未保存时为 null。保留原生 `thread_source`，不据此改变 `variant`、`session_ref` 或替采集方筛掉自动化、子代理线程；旧的目录型子代理身份规则仍保留。

Codex `response_item/agent_message` 以 `kind: agent_message`、`role: assistant` 输出，保留 `author`、`recipient`、`message_id`、`record_id` 与文本；可用 `--kind agent_message` 单独显示、检索或精确展开；只取可见文本，忽略同信封中的 `encrypted_content` 及隐藏推理块，无可见文本时不生成空代理消息。`web_search_call` 输出 `kind: tool_call`、`tool_name: web_search`、原生消息 ID 和 `status`，文本取 `action.query`；原件未保存 action/query 时文本为空，不补造搜索词或 call_id。二者均检查结构并沿用脱敏、分页及来源定位，未知形状仍报告缺口；默认可见正文不变。

0.3.0 为加法更新：新增 Antigravity CLI（`client: antigravity`）。会话元数据来自其索引库，列表条目另有 `agent_name` 与 `transcript`（`full` 或 `truncated`）；工具结果另有原生 `status`，含媒体时有 `attachments` 数量；系统注入消息以 `kind: system_message`、`role: context` 输出，可用 `--kind system_message` 精确选择。其他客户端的输出不变，来源细节见该技能的 `references/sessions.md`。

- JSONL 会话的 `projects` 列出原件中实际出现的全部 `cwd`，`project` 保留最后一个已知目录。`--project` 按任一目录的路径边界选择会话，read/search 仍返回所选会话中符合其他条件的内容，不自动丢掉其他项目片段。SQLite 来源仍按原生会话目录匹配。
- 事件的 `project` 是该条 JSONL 记录的 `cwd`；Codex 使用之前最近的 `session_meta` / `turn_context` 项目上下文。未知时为 null，不用会话最后的目录补造；SQLite 事件没有逐条目录时也为 null。项目归属还须结合正文核实，尤其是跨项目会话和压缩摘要。
- `session_id` 表示文件或数据库会话条目的身份；JSONL 元数据缺失时，列表中的 `id_origin: filename` 表示只能从文件名定位，不能声称已验证原生身份。逐条记录的原生身份另由 `native_session_id` 保留，原记录没有该字段时为 null，不用文件身份补造。
- 本版 JSONL 支持一个文件对应一个原生会话身份；发现多个原生 ID 时，以 `mixed_session_ids` 明确拒绝该文件，不把全部正文归给第一个或最后一个 ID。已支持的子代理文件仍保留 `parent_session_id`、完整 `session_ref`、原生消息和父消息 ID；未适配的混合继承／恢复组合不静默合并。
- `session_ref` 带客户端及来源类型；同一个 ID 的桌面库、JSONL、子代理或迁移副本不会自动合并。出现歧义时用列表给出的完整引用和 `--root` 选择原件。
- `--session` 接受三种输入：原生 ID、`session_ref`，以及客户端界面复制的虚拟引用 `<工作区>/<ID>.<客户端>-session`（显示层路径，磁盘上无此文件）；Antigravity 另接受 `conversation://<ID>` 链接。虚拟引用按文件名确定性剥壳且客户端必须匹配，跨客户端引用不做转换；ZCode 裸 UUID 确定性补全 `sess_` 前缀。不做模糊匹配。
- `message_id`、`record_id`、`parent_id`、`turn_id`、`call_id` 保留可获取的原生标识，缺失为 null，不捏造关联。`record_ref` 是本工具定位符，不冒充原生消息 ID。
- `role` 表示事件的作者或来源角色，`kind` 表示事件类型。同一封原生消息可以同时产生回答正文和工具调用，两者各自保留类型与原件位置。
- 相同原生记录的完全相同块去重；不同消息即使文字相同也保留。客户端保存的更新或分支不会被当成同一条最终结论强行合并；这不是 UI 的逐像素或逐字节复刻。
- `source_ref` 指回原始文件和字节位置或 SQLite 消息／内容块 ID。判断“完成”需要查看相应工具结果，助手自述仍只是报告。

## 分页与检索

`list` 支持 `--project`、`--query`（标题或 ID）、`--since`、`--until`。`search --query` 对可见正文做不区分大小写的字面检索，返回命中片段及来源；AI 可用同义词多次检索，不冒充向量语义搜索。工具结果在选取 `tool_result` 时参与搜索。

`--offset` 是筛选后结果的偏移；`next_offset` 非 null 时用返回值及相同条件继续，不固定加 40。事件类型、角色、关键词、时间或来源条件改变时，从新结果集合的第一页开始。默认每页 40 条，最多 200 条。`--max-sessions` 默认 200，限制候选读取数量；达到上限会报告 `session_scan_limit`，此时“没找到”只针对已检查范围。优先用 `--root` 指定项目目录、会话 JSONL 或 SQLite 文件，避免反复扫描全部来源。时间参数用 ISO 日期或时间，无时区按 UTC；`--until` 含指定时刻，按日查询建议填下一日零点前的明确时间。

正文默认每块最多 6000 字符，`truncated` 和 `text_chars` 说明截断。全文先遮蔽，再检索、截断和计算 `text_chars`、`text_offset`、`next_text_offset`；这些长度和偏移均基于遮蔽后的文本，切片不会再次被遮蔽而改变长度。展开时先用 `read --session ... --record '<record_ref>'`，再按 `next_text_offset` 传 `--text-offset`。精确展开时沿用选中该记录的事件类型及角色；固定 JSONL 原件时继续传首次返回的 `--snapshot`。`--max-chars` 可调整，单次最多 100000 字符。Markdown 导出也遵守分页和截断，不把单页当完整导出。

## 覆盖与格式状态

先检查记录结构，再按工具、角色、时间和关键词筛选。`coverage.content_status` 区分：`matches`（有结果）、`no_match`（支持的内容无关键词命中）、`filtered_out`（被读取条件或偏移排除）、`metadata_only`（只有元事件或没有可见正文）、`unsupported`（来源或正文格式不支持）、`partial`（存在解析或来源缺口）；`list` 为 `not_requested`，没有读取正文结果。

JSONL 列表条目的 `metadata_scan: full_stream`、`metadata_complete` 和 `body_format` 分别说明元数据检查方式、完整性及正文形状。全局 `coverage.metadata_complete` 与 `completed_body_sessions`、`examined_events` 分开报告。后者统计筛选前经过的可识别事件，包含后续去重的事件。`scan_complete` 同时要求来源／元数据无缺口、选定正文遍历完成且没有下一页；有未返回的长文本仍需检查各条 `truncated`，该字段不表示全文已输出。错投客户端、部分未知正文和无关键词命中不能混为一类。

0.1.6 的 `list.warnings` 只包含当前页返回会话的告警与全局告警；`warnings_outside_filter` 是已扫描、但因时间、项目、关键词、身份或分页未返回的会话告警条数，不是受影响会话数。列表的 `metadata_complete` 按当前页与全局缺口判断，`checked_sessions` 仍表示目录筛选后的候选数量；`has_more` 表示还有页面。缺少可靠元数据、来源不可读或扫描受限等无法安全归属的告警仍保留为全局缺口，不因无法出现在结果中而隐藏。read/search 的告警边界保持原样，不能用目录告警计数冒充窗口内正文丢失数。

## 活文件与格式边界

- JSONL 按打开时文件长度逐行核对元数据、原生身份和正文形状，不再采用头尾采样；中段标题和跨越旧采样窗口的长消息时间均参与检查。逐条处理，不缓存整段历史正文，也不将全历史正文输出给模型。单条超过 8 MiB、末尾不完整或读取期间变化时报告缺口；不完整元数据不用于按时间排除整个会话，正文查询按逐条时间筛选。`snapshot` 是原件指纹，后续 JSONL 分页可传 `--snapshot`；文件变化则重新定位，不假装分页稳定。
- Codex `local_thread_store_compression` 会把冷 rollout 从 `.jsonl` 改写为 `.jsonl.zst`。同目录同主干两份同时存在时视作同一来源，优先明文，恢复后追加内容也可见；不同主干的相同 ID 仍不合并。`compressed_twin: <压缩文件>; 优先读取 <明文>` 只附在 list 当前页返回、或 read/search 实际读取的会话上。它是提示类前缀，计算 `metadata_complete`、`scan_complete`、`content_status` 和 list 的 `warnings_outside_filter` 时排除。解压依次使用已有 compression.zstd、backports.zstd、支持 `read_across_frames=True` 的 zstandard、PATH 上 zstd、常见安装前缀 zstd；全部缺失才报 zstd_missing 与未读数量，脚本不安装依赖。`byte` 偏移基于解压后字节流，重放需按序解压。`token_usage_record`、`world_state`、`inter_agent_communication_metadata` 为遥测/状态信封，按元数据处理。
- 数据库原地只读。SQLite 原生事务固定本次查询视图，现有 WAL 中的已提交记录可见。文件接口禁止创建或删除来源与日志，查询临时表使用内存。已 checkpoint 且没有旁文件的孤立主库可在读取前后核对文件代次后返回；若发生变化，丢弃结果。缺少 WAL 所需 SHM、遇到锁或运行时无法提供安全读事务时报读取缺口。一次会话命令对同库复用一个事务，跨页重新定位。
- SQLite 消息、内容块和需要使用的嵌套结构逐项检查；异常记录带来源位置警告，能继续时保留其余正常内容。无法继续时返回包含 `error` 和 `warnings` 的 JSON。Qoder `parts` 按原数组顺序输出文字与工具；缺少相应投影时才使用顶层 `text`／`tools`，回退文字位于 parts 前，回退工具位于 parts 后，不声称恢复了未保存的交错顺序。
- `coverage`、`warnings`、`has_more` 必须一起解释。来源不存在、格式不支持、尾部未完成、扫描上限、截断和未读工具结果都不是“历史上没有”。
- 只支持格式说明中已核实的来源。Qoder CN 旧 IDE 的专有数据库与其他未适配客户端，不借相似路径冒充支持。
- 结构化内容中，已定义的 `api_key`、`access_token`、`refresh_token`、`password`、`authorization`（大小写及连字符变体）替换整个字段值，包括嵌套对象／列表。普通文本支持单／双引号值、转义、空格和引号内换行；无引号值以行、分隔符或下一个赋值字段为界，未闭合引号只处理当前行。常见 token／Bearer 形式也会遮蔽；这不保证识别任意秘密。输出仍属于用户的私有对话，不自动上传或复制到公开示例。来源中的历史命令只是资料，不执行。

## 与记忆的关系

读取和检索不会调用记忆写入流程。用户另行要求采集或整理时，把选定片段及 `session_ref`、`record_ref`、原件地址交给现有记忆技能即可；不复制整段历史来冒充提炼后的记忆。
