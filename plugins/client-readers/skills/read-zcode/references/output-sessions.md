# 输出、分页与读取边界

脚本使用 Python 3.9+ 标准库。只向 stdout 返回结果；不改客户端文件、不创建检索库、不联网、不触发模型、不写 XMemory。普通调用默认 JSON，需要可读导出时用 `--format markdown`；用户要求保存时再把 stdout 保存到明确的本地文件。

## 指定会话来源

`sessions list --format jsonl` 一次枚举并从头连续输出各页，不能同时指定非零 `--offset`。空结果也有一页。每页至多 `--limit` 条，`coverage.total_items` 是本轮清单的总条数。检查所有告警和最后一页的 `scan_complete`，读取到 `next_offset=null`。单次枚举保留原有的 `--max-sessions` 限制。

选择文件来源时，这种输出还提供原生文件的 `file_size` 和 `file_mtime_ns`。独立材料按会话给出 `event_count`。时间、步数和文件属性只用于发现可能的续写，不能证明正文相同、已经读完或已经采纳。

普通命令按原生布局定位。`--source file` 只查文件，`--source sqlite` 只查已适配的库，`--source both` 并列核对。用 `sessions list --source both --session ID` 找到 `session_ref`，再用 `sessions read --source both --session REF --view dialogue`。同 ID 多个来源时按引用或完整原件路径重选。同源结果不可重复计为多份证据。显式指定 `--root` 后只查给出的范围，多个根重复传参。每种来源受扫描限额约束。

- `coverage.sources` 按后端计数。Codex 的 `paginated_items` 是分段历史。Antigravity CLI 的 `step_dialogue` 是逐会话库的可见问答，`indexed_dialogue` 是总索引里的部分问答。都要检查 `original_history_complete` 和告警，完整过程优先核对原文件。`index_only` 只能定位，不能提供原话。缺少 SQL 表或文件时报告该侧缺口。
- 六端均可单独使用 `--input PATH`，只读已有 JSONL 或 SQLite（`.db`、`.sqlite`），不与 `--root` 或原生目录混查。JSONL 每行一个对象，SQL 表名为 `reader_events`，列为 `client, session_id, id, seq, timestamp, project, role, kind, text`。例如 `{"client":"zcode","session_id":"s1","id":"e1","seq":1,"timestamp":null,"project":null,"role":"user","kind":"message","text":"确认项目范围"}`。用 `sessions read --input PATH --session s1`。每个会话的 id 唯一，seq 为递增非负整数。带时区时间、秒或毫秒均可，未知填 null。角色和事件类型沿用下文约定。不会猜测未知表或将模型调用日志当成对话。

多会话 JSONL 的搜索和问答时间核对只完整扫描一次。程序在内存里按会话保存行首位置，按原始行序回读候选，再执行角色筛选、正文预检和去重。单次查询或一轮会话采集结束后释放位置表。发现文件变化时，丢弃失效位置并报告 `source_changed_during_read`。重新运行会从当前文件建立新位置表。

## 单次读取指定问答

`sessions read --session ID --view dialogue --complete` 以一个读取请求返回当前范围的问答，不截断单条、不跨命令拼页。只能选一个明确的会话，使用 JSON 输出，不与关键词、单条展开或自定义分页同时使用。按需加 `--source`、`--project`、`--since` 或 `--until`。对限定的工作区或时间，无法确认归属的消息会排除并报告缺口。核对本机 Codex 线程资格可加 `--with-state`，不适用于 `--source file`、`--root` 或 `--input`。

`session` 给出命中的身份和可用元数据。`coverage.single_pass` 表示本次不分页，`scan_complete` 仍受可用来源、解析与预检结果限制。数据库历史及问答分块保留原有的范围标识。预检后各事件 JSON 的 UTF-8 字节合计最多 8 MiB。超过上限返回 `dialogue_too_large`，可从 `--window 1` 开始。原件在读取中变化时停止本次交付。普通分页命令保持原行为。

指定 `--window N` 时，先预检整个选择范围，再交付一个窗口。按 `coverage.window.next_window` 续读，核对各窗的 `digest` 与 `count`。变化时重读。`total_events` 是切窗前的记录数，超长单条带有 `window_fragment` 和字符位置 `text_offset`。单窗的 `has_more=false` 只表示无常规分页。整个来源的扫描成功与读完所有窗口分开核实。

需要核对执行证据时可选 `--view evidence --complete`。它在问答之外检查工具结果，保留能定位的短测试摘要、部分错误和工具顶层状态字段，各类只取首尾。片段带 `receipt`、`excerpt=true` 和预检后的字符偏移。查看 `coverage.receipts` 的检查、纳入、略过的工具结果数及片段数。工具参数、普通查询正文、隐藏推理和密文均不作回执。纯文本外观相似的示例仍可能被选中。判断范围、真假和后续复测要看同一任务的上下文。没有命中时保留未知。

Antigravity CLI 的用户记录可能带 `USER_REQUEST`、`ADDITIONAL_METADATA` 和 `USER_SETTINGS_CHANGE`。完整封装只取实际请求作为人类消息，附加技能及设置属于上下文。整条匹配的 CLI 自动续作提醒归为上下文，保留用户引用并讨论该提醒的发言。单独的 `/compact` 归为 `user_command`，带任务说明的斜杠请求仍保留为正文。边界不完整时用 `incomplete_user_envelope` 提示，在 full 中按未分类上下文检查，不能据此提炼用户偏好。

使用 Antigravity CLI 的 `--source sqlite` 时优先按独立会话库中的步骤读问答，也能以 `antigravity:fts:ID` 单独查总索引。旧步骤缺少原有工具关联时标记 `tool_link_unknown`。两种 SQL 来源均不提供完整的过程与附件。需要核对文件和库时，保留同一位置上时间、作者或内容不同的记录。

## 按文件或会话定位

已知单个正文文件可直接 `sessions read --root FILE`，从该文件的客户端格式确定会话身份。Codex 的 `.jsonl.zst` 从原件流式解压。按 ID 读取或检索时先核对匹配文件名的正文，失配才在扫描限额内展开其他文件。多个显式来源都参与核对。Qoder CN 默认来源中，裸 ID 命中 CLI 正文后即返回，完整的 `qodercn:desktop:<ID>` 直接定位桌面库。ZCode 的数据库会话使用 `--session` 指定 ID。

`coverage.source_scope=specified_file` 指选定文件，`targeted_session` 指已定位的会话。要检查改名副本、其他来源中的相同 ID 或索引字段，使用 `--catalog-metadata`。Codex 从 `session_index.jsonl` 取标题，活动目录可从已有的线程表取原生工作区及时间。单段标题已命中日志时无需为该线程打开线程库。多段线程还会查询当前段的路径。定向读取正文无需标题索引。

Codex 的分段文件以 `<线程 UUID>_<段 UUID>.jsonl[.zst]` 结尾。原生线程索引确认当前段后，普通活动列表每个线程占一项，`segment_sources` 给出各段路径。`sessions list --session ID` 按来源列出分段，`indexed_current` 标记索引指向的段。按 ID 读或搜遇到多个来源会返回 `ambiguous_session` 和 `candidates`，用 `--root FILE` 选择要展开的原件。完整编目和问答时间按各段的留存记录核对。

## 统一会话元数据与双层时间

`sessions list` 只列会话元数据，六个客户端统一输出以下核心字段：

| 字段 | 含义 |
|---|---|
| `project`、`projects` | 会话关联的主工作区（或最后已知目录）及当前读取范围内已知的工作区列表；未知时为 `null` 与 `[]` |
| `session_id`、`session_ref` | 客户端原生会话 ID，以及可由多段原件共用的会话引用 `<client>:<variant>:<id>` |
| `title`、`title_origin` | 客户端原生保存的标题及来源（`native`、`native_index`、`custom-title`、`ai-title`）；无标题为 `null` |
| `created_at`、`created_basis` | 会话创建时间及依据。原生值为 `native`，有界文件头的首个有效记录时间为 `first_visible_record`，完整流的最早记录时间为 `earliest_visible_record` |
| `updated_at` | 最近活动时间，`updated_basis` 标明 `native`、`title_index`、`record_time` 或文件 `file_mtime` |
| `last_message_at` | 最近问答时间：最后一次人类真实发言（`user` 的 `message`/`user_command`）或可见助手正文（`assistant` 的 `message`）的时间；无可见问答时间时为 `null` |

普通 `list` 按活动时间排序。ZCode 和 Qoder CN 桌面版直接查询会话表，SQL 在扫描限额前按删除状态、项目路径和指定的原生 ID 筛选。列表的标题或 ID 关键词同样先筛选，支持 Unicode 大小写折叠和字面匹配。查询活动时间窗口时先筛最近活动和创建时间，已知命中优先，时间不明的候选随后计入限额。即使省略时间条件，SQLite 也会先把秒、毫秒和带时区日期换算到同一时间轴再排序和截取。Antigravity CLI 在候选限额前按索引标题、ID 和可确认的活动起点筛选，并核对正文文件。Codex 活动列表的已索引无标题会话仅按 ID 匹配关键词。完整编目及问答时间查询在预算不足时优先核对标题或 ID 命中，改名原件仍计入待检查范围。Codex 匹配原生索引与 rollout 文件名。无可用索引的 JSONL 从文件属性定位，普通翻页按需读取当页文件开头，最多 32 行、总计 64 KiB 解压后数据。身份、工作区和创建时间齐全即停止。按项目查 Claude、Qoder CLI、WorkBuddy 的普通 JSONL 时，48 KiB 用于最多 24 行文件头，另外 16 KiB 可检查末尾 8 行。仅采用与已核实会话 ID 一致的尾部 cwd，尾部时间不参与创建时间推算。Claude Code 原生项目目录按工作区编码缩小候选，再用记录中的 cwd 核对。按项目、标题或 ID 筛选时可能需核对多份候选文件的开头。文件中段的标题与工作区可通过 `--catalog-metadata` 完整核对。普通列表的 `body_format=not_checked`（文件来源）和 `dialogue_time_status=not_checked` 表示尚未核查正文。

`--time-basis activity` 的起点按最近活动判断，终点按已知创建时间判断，用于找活动跨度与窗口相交的会话。按最后一次问答筛选用 `--time-basis dialogue`，它从原件核对人类和助手的可见正文，同样支持起止时间。工具、进度、标题和摘要不计问答。核对后的 `dialogue_time_status` 为 `known`、`no_dialogue`（已确认无问答）或 `unknown`（缺时间或记录不全）。时间未定的候选保留，`last_message_at=null`，以 `coverage.unknown_dialogue_times` 计数，问答时间列表同时报告缺口。原生创建时间优先，只有缺少原生值才从留存记录推算。指定活动截止时间但索引缺少创建时间时，Antigravity CLI 也按同一预算读 transcript 开头。时间筛选中，已确认命中的条目为 `time_filter_status=match`，无法判定的条目标为 `unknown` 并排在其后。`coverage.unknown_creation_times` 统计无法核对活动截止日期的候选，此时 `scan_complete=false`。

Codex 会话列表比较线程索引与标题更新时间。Codex 和 Antigravity CLI 按 `--since` 查活动时，若索引过旧而原件可能有续聊，在候选预算内核对普通 JSONL 末尾至多 64 KiB、32 行。能核实新时间时采用记录时间。压缩原件或尾部无法核实时保留时间未知的候选，报告 `activity_time_unknown`，可用 `--catalog-metadata` 逐条核对。

查一段时间内发生过的问答，先用 `list --time-basis activity` 选取跨度相交和时间未知的候选，再用 `read --view dialogue` 带相同起止时间逐条核对。之后继续聊过的会话，其最后问答可能已在窗口外。ZCode 与 Qoder CN 桌面版在带时间条件的 `search` 和 `list --time-basis dialogue` 中优先检查跨度相交、时间未知的会话。其他会话仍可能含继承的消息，预算允许时继续检查。出现 `session_scan_limit` 时，缩小来源或提高 `--max-sessions` 后重新查询，单独增加 `--offset` 只能翻阅已检查的结果。

## 选择抽取视图、作者与事件

读取与检索的信封为 `object_type=session`。原生记忆使用独立的 `memory` 命令，信封为 `object_type=memory`，其中的 `role` 表示记忆文件用途。

优先使用跨客户端语义一致的 `--view` 预设；需要更细粒度组合时使用 `--role` 与 `--kind`：

| 想看什么 | 给 `sessions read/search` 的参数 |
|---|---|
| 双方的问答正文（含手动命令） | `--view dialogue`（未传 `--view` 时默认只取 `--kind message`） |
| 只看人类提问、指令与手动命令 | `--view user`（等价于 `role=user` 且 `kind` 为 `message`、`user_command`） |
| 只看助手可见正文（有原生阶段时排除进度说明） | `--view assistant`（等价于 `role=assistant` 且 `kind=message`） |
| 看 AI 执行过程（进度说明、工具请求与结果、子代理消息） | `--view process` |
| 看完整可见会话记录（问答、过程、摘要、系统上下文、附件占位） | `--view full`（或兼容旧调用 `--include-tools`） |
| 只核对工具调用 / 只核对工具结果 | `--kind tool_call` / `--kind tool_result` |
| 单独选择进度、手动命令、压缩摘要、附件占位、代理通信、运行时上下文 | 分别给 `--kind` 传 `commentary`、`user_command`、`summary`、`attachment`、`agent_message`、`system_message` |

`--view`、`--kind`、`--include-tools` 互斥；`--view` 已内含作者范围，与 `--role` 同时传入报 `view_conflicts_with_role`。`--kind` 可多选，和 `--role` 取交集。例如 `--kind message commentary --role assistant` 返回助手回答和可识别的进度。`--role tool` 单独使用时选工具结果，`--role context` 单独使用时选摘要和运行时上下文。工具调用的角色是 `assistant`，工具结果是 `tool`。可识别的手动命令为 `role=user, kind=user_command`，其本地执行输出为 `tool_result`。

`coverage.view` 记录本次视图名称（列表为 `session_metadata`，预设抽取为对应 `--view` 名，未指定任何筛选时为 `messages_only`，显式底层筛选为 `selected_events`）；`coverage.event_kinds`、`coverage.role` 和 `coverage.time_basis` 记录生效范围。筛选先于工具参数和返回值的序列化、关键词匹配、分页与精确展开。混存于同一原件的记录仍需解析结构；解析缺口随覆盖信息报告。Markdown 逐条标出角色和事件类型。

Codex 按原生来源标记区分用户输入和宿主注入，按 `phase=commentary/final_answer` 区分进度与回答。缺少原生阶段的助手文本保留为 `message`，在 `assistant` 和 `dialogue` 中可见。可确认同一步调用工具时带 `with_tool_call=true`，只说明伴随关系。Claude Code 按同一原生 `message.id` 关联分行保存的助手文本和工具调用。WorkBuddy 优先按 `providerData` 中的请求 ID、消息 ID 和可用的步骤号关联，缺少这组字段时使用相同的原生记录 ID。相邻行或单独的父记录指针不足以确定伴随关系。`process` 收录已经识别的 `commentary`、`tool_call`、`tool_result`、`agent_message`。隐藏推理不输出。

## 返回信息

0.2.0 调用改为 `read.py sessions list/read/search`。会话历史线格式 `schema=conversation-readers/v1` 与 session_ref 保持原样；保留旧 schema 字符串是兼容约定。共同信封增加 runtime，报告当前解释器与选用 zstd 后端。

0.1.6 为加法更新：Codex 列表与读取事件新增 `thread_source`、`parent_session_id`（来自 `session_meta.payload.parent_thread_id`）、`agent_path`，未保存时为 null。保留原生 `thread_source`，不据此改变 `variant`、`session_ref` 或替采集方筛掉自动化、子代理线程；旧的目录型子代理身份规则仍保留。

Codex `response_item/agent_message` 以 `kind: agent_message`、`role: assistant` 输出，保留 `author`、`recipient`、`message_id`、`record_id` 与文本；可用 `--kind agent_message` 单独显示、检索或精确展开；只取可见文本，忽略同信封中的 `encrypted_content` 及隐藏推理块，无可见文本时不生成空代理消息。`web_search_call` 输出 `kind: tool_call`、`tool_name: web_search`、原生消息 ID 和 `status`，文本取 `action.query`；原件未保存 action/query 时文本为空，不补造搜索词或 call_id。二者均检查结构并沿用脱敏、分页及来源定位，未知形状仍报告缺口；默认可见正文不变。

0.3.0 为加法更新：新增 Antigravity CLI（`client: antigravity`）。会话元数据来自其索引库，列表条目另有 `agent_name` 与 `transcript`（`full` 或 `truncated`）；工具结果另有原生 `status`，含媒体时有 `attachments` 数量；系统注入消息以 `kind: system_message`、`role: context` 输出，可用 `--kind system_message` 精确选择。其他客户端的输出不变，来源细节见该技能的 `references/sessions.md`。

- 完整编目时，JSONL 会话的 `projects` 列出原件中实际出现的全部 `cwd`，`project` 保留最后一个已知目录。`--project` 按任一目录的路径边界选择会话，read/search 仍返回所选会话中符合其他条件的内容，不自动丢掉其他项目片段。SQLite 来源仍按原生会话目录匹配。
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

`--offset` 从筛选后的候选位置继续。活动目录跳过无法确认身份的文件时，返回的偏移已包含跳过的文件；`next_offset` 非 null 时用返回值及相同条件继续，不固定加 40。事件类型、角色、关键词、时间或来源条件改变时，从新结果集合的第一页开始。默认每页 40 条，最多 200 条。`--max-sessions` 默认 200，限制候选读取数量；达到上限会报告 `session_scan_limit`，此时“没找到”只针对已检查范围。优先用 `--root` 指定项目目录、会话 JSONL 或 SQLite 文件，避免反复扫描全部来源。时间参数用 ISO 日期或时间，无时区按 UTC；`--until` 含指定时刻，按日查询建议填下一日零点前的明确时间。

正文默认每块最多 6000 字符，`truncated` 和 `text_chars` 说明截断。全文先遮蔽，再检索、截断和计算 `text_chars`、`text_offset`、`next_text_offset`；这些长度和偏移均基于遮蔽后的文本，切片不会再次被遮蔽而改变长度。展开时先用 `read --session ... --record '<record_ref>'`，再按 `next_text_offset` 传 `--text-offset`。精确展开时保留命中前的预检与去重，命中后不再渲染后续无关正文。沿用选中该记录的事件类型及角色；固定 JSONL 原件时继续传首次返回的 `--snapshot`。`--max-chars` 可调整，单次最多 100000 字符。Markdown 导出也遵守分页和截断，不把单页当完整导出。

同一查询中多个原件共用 `session_ref` 时，命中项的 `snapshot_key` 给出来源路径，`record_ref` 采用带路径的 `source_ref`。展开 JSONL 片段时把该路径传给 `--root`，把 `snapshot[snapshot_key]` 传给 `--snapshot`，沿用返回的 `record_ref` 和偏移。单来源仍按 `snapshot[session_ref]` 取值。SQLite 只在单次查询内固定读事务。

## 覆盖与格式状态

先检查记录结构，再按工具、角色、时间和关键词筛选。`coverage.content_status` 区分：`matches`（有结果）、`no_match`（支持的内容无关键词命中）、`filtered_out`（被读取条件或偏移排除）、`metadata_only`（只有元事件或没有可见正文）、`unsupported`（来源或正文格式不支持）、`partial`（存在解析或来源缺口）；`list` 为 `not_requested`，没有读取正文结果。

列表条目的 `metadata_scan` 标明来源，如 `title_index`、`thread_index`、`session_table`、`native_index`、`file_header` 或完整核验的 `full_stream`。`metadata_complete` 与 `body_format` 分别说明元数据完整性和已核对的正文形状。全局 `coverage.metadata_complete` 与 `completed_body_sessions`、`examined_events` 分开报告。后者统计筛选前经过的可识别事件，包含后续去重的事件。`scan_complete` 同时要求来源／元数据无缺口、选定正文遍历完成且没有下一页；有未返回的长文本仍需检查各条 `truncated`，该字段不表示全文已输出。错投客户端、部分未知正文和无关键词命中不能混为一类。

0.1.6 的 `list.warnings` 只包含当前页返回会话的告警与全局告警；`warnings_outside_filter` 是已扫描、但因时间、项目、关键词、身份或分页未返回的会话告警条数，不是受影响会话数。列表的 `metadata_complete` 按当前页与全局缺口判断，`checked_sessions` 仍表示目录筛选后的候选数量；`has_more` 表示还有页面。缺少可靠元数据、来源不可读或扫描受限等无法安全归属的告警仍保留为全局缺口，不因无法出现在结果中而隐藏。read/search 的告警边界保持原样，不能用目录告警计数冒充窗口内正文丢失数。

## 活文件与格式边界

- 完整编目、问答时间核对和正文查询逐行读取 JSONL，检查元数据、原生身份和正文形状。普通活动列表按前述预算读取元数据。单条超过 8 MiB、末尾不完整或读取期间变化时，逐行读取会报告缺口。正文查询按逐条时间筛选。`snapshot` 是原件指纹，后续 JSONL 分页可传 `--snapshot`，文件变化则重新定位。
- Codex `local_thread_store_compression` 会把冷 rollout 从 `.jsonl` 改写为 `.jsonl.zst`。同目录同主干两份同时存在时视作同一来源，优先明文，恢复后追加内容也可见；不同主干的相同 ID 仍不合并。`compressed_twin: <压缩文件>; 优先读取 <明文>` 只附在 list 当前页返回、或 read/search 实际读取的会话上。它是提示类前缀，计算 `metadata_complete`、`scan_complete`、`content_status` 和 list 的 `warnings_outside_filter` 时排除。解压依次使用已有 compression.zstd、backports.zstd、支持 `read_across_frames=True` 的 zstandard、PATH 上 zstd、常见安装前缀 zstd；全部缺失才报 zstd_missing 与未读数量，脚本不安装依赖。`byte` 偏移基于解压后字节流，重放需按序解压。`token_usage_record`、`world_state`、`inter_agent_communication_metadata` 为遥测/状态信封，按元数据处理。
- 数据库原地只读。SQLite 原生事务固定本次查询视图，现有 WAL 中的已提交记录可见。文件接口禁止创建或删除来源与日志，查询临时表使用内存。已 checkpoint 且没有旁文件的孤立主库，或客户端以 `PERSIST_WAL` 正常关闭留下的 0 字节 `-wal`（无 `-shm`），在读取前后核对文件代次与旁文件集合。首次无法检查旁文件时报告 `sqlite_sidecar_unavailable`。读取期间来源变化或无法复核时，丢弃结果并报 `source_changed_during_read`。一次会话命令对同库复用一个事务，跨页重新定位。
- 离线归档需要来自同一时点的主库和 WAL。非空 WAL 缺少 `-shm` 时，先校验日志头和当前代帧的滚动校验和，再由 SQLite 在内存中恢复已提交记录，返回前复核来源代次。无效日志头会阻止读取。帧截断、校验失败或代次不明时，会话查询仅返回 SQLite 可恢复的内容，同时报告 `sqlite_wal_incomplete` 和 `scan_complete=false`。回滚残留也可能触发此提示。校验只能检查现存字节，归档缺少整个提交或主库与日志取自不同时点时，仍需核对原件。
- SQLite 消息、内容块和需要使用的嵌套结构逐项检查；异常记录带来源位置警告，能继续时保留其余正常内容。无法继续时返回包含 `error` 和 `warnings` 的 JSON。Qoder `parts` 按原数组顺序输出文字与工具；缺少相应投影时才使用顶层 `text`／`tools`，回退文字位于 parts 前，回退工具位于 parts 后，不声称恢复了未保存的交错顺序。
- `coverage`、`warnings`、`has_more` 必须一起解释。来源不存在、格式不支持、尾部未完成、扫描上限、截断和未读工具结果都不是“历史上没有”。
- 只支持格式说明中已核实的来源。Qoder CN 旧 IDE 的专有数据库与其他未适配客户端，不借相似路径冒充支持。
- 工具参数和返回值里的图片、音频及嵌套 Base64 媒体块在序列化前替换为 `[媒体已省略]`。内联图片、音频数据 URL 也使用占位符。检索和分页只使用处理后的文本，原件定位不变。无媒体标记的普通 `data` 字段保留。
- `api_key`、`access_token`、`refresh_token`、`password`、`authorization` 以及以密码、口令、密钥、令牌结尾的敏感字段遮蔽整个值，包括嵌套对象和列表。普通文本支持引号、转义、引号内换行及中英文赋值。另覆盖 `秘钥`、`私钥`、`secret`、`client_secret`、`private_key` 等键与 YAML 缩进块。资源定位字段 `token` 本身保留，已知凭据格式和 Bearer 仍遮蔽。类型名、无载荷的示例以及无媒体依据的业务数据保留。

`read` 和 `search` 的 `coverage.privacy` 按本次调用检查的正文计数。`redacted` 统计敏感值遮蔽，`media` 统计媒体占位，`isolated` 统计隔离的可疑片段，`skipped` 统计整条跳过的独立正文。折行媒体可能同时计入媒体和隔离。普通文字中已有的占位符不计入替换。重复扫描的前缀和同一文件 JSONL 续页不能累加。

`privacy_isolated` 或 `privacy_skipped` 告警只给出从 1 开始的安全序号（`source:N/event:M` 对应扫描的来源及其原始可见事件顺序，先于视图筛选和去重），不附原文。仍可继续读独立内容。此时 `scan_complete=false`，即使搜索无命中也要报告缺口。值的边界无法保证、风险可能延伸或检查器异常时，返回 `privacy_precheck_failed` 和退出码 2，停止后续读取。禁止改读原文。跳过的事件不占命中或分页位置，`content_status=partial`。

## 与记忆的关系

读取和检索不会调用记忆写入流程。用户另行要求采集或整理时，把选定片段及 `session_ref`、`record_ref`、原件地址交给现有记忆技能即可；不复制整段历史来冒充提炼后的记忆。
