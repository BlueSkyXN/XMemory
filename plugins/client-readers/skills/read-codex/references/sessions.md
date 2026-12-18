# Codex 来源格式

本适配器基于实际记录结构实现；版本升级后先验证字段，不能把未知格式视为空历史。

~/.codex/sessions/ 与 ~/.codex/archived_sessions/ 的 rollout JSONL；活动列表从 session_index.jsonl 取标题，按需从已有 state_*.sqlite 的 threads 表取工作区和原生时间。索引已覆盖的条目无需解压 rollout。带 `_<段 UUID>` 的文件仍属于原线程。`list --session ID` 给出各段原件，读或搜指定的段用 `--root FILE`。

response_item 的 user/assistant 消息和 function/custom tool 调用；event_msg 是重复投影，不重复显示。压缩摘要为 `summary`。优先依原生 `content_item_metadata` 和 `content_item_kinds` 逐块归类，AGENTS.md 或环境注入归入 `system_message`，用户亲自引用相同文字仍按原生用户标记处理。助手的 `phase=commentary` 归入 `commentary`，`final_answer` 归入正文并保留阶段。对 `shell.user_command` 原生组合块按命令和结果分别给出记录引用。

0.1.6 增加 `response_item/agent_message` 与 `web_search_call`：前者保留作者、接收方、消息 ID 和文本，后者保留搜索词与 status；可分别用 `--kind agent_message` 与 `--kind tool_call` 读取。会话列表与事件增加 `thread_source`、`parent_session_id`（原生 `parent_thread_id`）、`agent_path`，缺失时为 null；不改变会话 `variant` 或 `session_ref`，不因线程类型自动排除来源。

支持 `list`、`search`、`read`。`--root` 可指定单个 rollout JSONL 或包含它的目录；指定单个 rollout 或普通会话目录时只查选定来源。显式指定包含 `session_index.jsonl` 的 Codex 数据根时使用该根内的索引与会话目录。默认来源不存在时明确报告。可迁移到其他系统，但不同系统的路径需由用户明确指定，本版未宣称完成所有操作系统和客户端版本验收。

## 项目根与存储位置

会话按日期树 `sessions/YYYY/MM/DD/rollout-<时间>-<uuid>.jsonl` 存放，与项目无关；项目信息在 `session_meta` 的 `cwd`，`--project` 按已知 cwd 匹配。需要查会话中途切换过的工作区时用 `--catalog-metadata`。冷会话可能改写为同主干 `.jsonl.zst`；读取器按固定链使用已有 Python 解压后端或 zstd 命令，全部缺失才按 `zstd_missing` 报告未读数量。两形态同目录同主干并存时优先明文，给 `compressed_twin` 提示。开发者 `additional_tools` 声明可用工具。`token_usage_record`、`world_state`、`inter_agent_communication_metadata` 为遥测/状态信封。已知的 `configuration_update`、`compaction_trigger` 和仅含控制字段的 `context_compaction` 同样按元数据处理。可见的 `compacted.message` 仍保留为压缩摘要。

列表时间来自原生元数据，缺失时使用文件修改时间；未找到原生标题则返回 null，不把首句或 AI 推测当原生标题。图片和附件仅在格式支持时返回占位，不解码二进制；不输出隐藏推理。

用 `--source sqlite` 读取 `thread_history_*.sqlite` 的 `thread_items`，`codex:history:<段 ID>` 精确定位。历史库按物理段存储，能由线程索引或同查文件确认时关联到逻辑线程。未知归属保留 `id_origin=rollout_id`。指定 `--root state_*.sqlite` 只查线程索引。历史条目缺失时核对原件，工具过程、压缩与注入可能只有原件保留。
