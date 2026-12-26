# Client Readers 0.11.0

只读地读取 Codex、Claude Code、ZCode、Qoder CN、WorkBuddy 和 Antigravity CLI 留在本机的会话与原生记忆。每个客户端有一个技能及自包含 `scripts/read.py`，可独立用于历史查阅、工作接续或为 XMemory 提供来源。

## 命令与来源

增量检查用 `memory check --fingerprints --format jsonl` 获取经预检的正文校验值。用 `sessions list --format jsonl` 在同一次枚举中读完会话清单。两者只输出到标准输出，检查末页和告警后再比较同范围材料。

检查 Codex 文件时，`memory check --source file --fingerprints --mark-thread ID` 会用 `mentions_thread` 标出提及指定线程的文件。可重复给出 ID。该标记只提示复核，无法确认内容归属或记忆资格。

| 命令 | 用途 |
|---|---|
| `projects` | 项目候选、会话数、记忆数、路径别名与父子关系 |
| `sessions list/read/search` | 定位会话，读取正文或按关键词检索 |
| `memory files/locate/list/read/search/check/jobs` | 核对文件、提取记录与整合状态，按角色和归属读取 |
| `doctor` | 检查数据根、当前 Python 与已有 zstd 后端 |

| 客户端和读取技能 | 原生记忆与提取记录 | 会话正文及辅助来源 |
|---|---|---|
| Codex ([read-codex](skills/read-codex/SKILL.md)) | `~/.codex/memories/`、`~/.codex/memories_v2/` 中的 `memory_summary.md`、`rollout_summaries/*.md` 等。V1 另有 `MEMORY.md`、`raw_memories.md`。自动化记忆在 `~/.codex/automations/<id>/memory.md`。两版 SQLite 提取记录分别在 `~/.codex/memories_*.sqlite` 和 `~/.codex/memories_v2_*.sqlite` | `~/.codex/sessions/`、`~/.codex/archived_sessions/` 下的 rollout JSONL 或 `.jsonl.zst`。标题日志为 `~/.codex/session_index.jsonl`，`~/.codex/state_*.sqlite` 的 `threads` 可补充线程元数据和记忆资格。`~/.codex/thread_history_*.sqlite` 保存分页历史条目 |
| Claude Code ([read-claude](skills/read-claude/SKILL.md)) | `~/.claude/projects/<编码项目>/memory/MEMORY.md` 及同目录主题 Markdown | `~/.claude/projects/` 下的会话 JSONL。原生 `sessionId` 和记录中的 `cwd` 可定位会话与工作区 |
| ZCode ([read-zcode](skills/read-zcode/SKILL.md)) | `~/.zcode/cli/memories/projects/<项目键>/memory/MEMORY.md` 及同目录主题 Markdown | `~/.zcode/cli/db/db.sqlite` 的 `session` 保存会话元数据，`message` 和 `part` 保存已适配的完整对话。界面的 `.zcode-session` 是引用，`~/.zcode/cli/rollout/model-io-*.jsonl` 是模型调用过程 |
| Qoder CN ([read-qodercn](skills/read-qodercn/SKILL.md)) | `~/.qoder-cn/projects/<编码项目>/memory/`、`~/.qoder-cn/memory/`、`~/.qoder-cn/memories/<用户ID>/projects/<编码>/<分类>/` 和 `~/.qoder-cn/memories/<用户ID>/global/<分类>/` | CLI 使用 `~/.qoder-cn/projects/` 下的 JSONL。macOS 桌面版在 `~/Library/Application Support/com.qodercn.app.stable/main.sqlite` 保存会话表与消息表 |
| WorkBuddy ([read-workbuddy](skills/read-workbuddy/SKILL.md)) | `<工作区>/.workbuddy/memory/`、`~/.workbuddy/MEMORY.md`、`~/.workbuddy/memory/` 和 `~/.workbuddy/user-*/` 下的记忆文件 | `~/.workbuddy/projects/` 下的 JSONL 保存会话消息及工具事件。`~/.workbuddy/workbuddy.db` 的 `sessions` 提供索引 |
| Antigravity CLI ([read-antigravity](skills/read-antigravity/SKILL.md)) | 当前适配布局中未发现原生记忆目录 | `~/.gemini/antigravity-cli/conversations/<ID>.db` 按步骤取可见问答，`conversation_summaries.db` 保存标题、工作区和部分索引分块。`brain/<ID>/.system_generated/logs/transcript_full.jsonl` 保留文件正文与过程。仅有 `transcript.jsonl` 时报告截断 |

各 Skill 内的 `references/sessions.md` 与 `references/memory.md` 列出实际布局和归属规则。Qoder CN 旧 IDE 专有数据库、Antigravity 2.0 桌面端与 IDE 的数据未适配。

`memory`、`projects`、`doctor` 使用当前用户主目录下的默认客户端数据根，没有 `--root`，也不读取 `CODEX_HOME` 或 `CLAUDE_CONFIG_DIR`。异地会话原件用 `sessions --root PATH` 选择；WorkBuddy 工作区记忆可按会话 cwd 或 `--project` 发现。

## 核对文件和数据库

普通命令沿用原有路径。需要两种来源时显式加 `--source both`，只允许一种时选 `file` 或 `sqlite`。缺失、未适配和只有索引的来源分别说明。六端都可用 `--input` 单独读取符合[记忆](skills/read-codex/references/output-memory.md)或[会话](skills/read-codex/references/output-sessions.md)契约的已有材料，不会创建中间库。

以 Codex 技能的 `scripts/read.py` 为例，第一条只查本机两版记忆。第二条还查线程索引，第三条按清单返回的引用读取，最后一条对照原始会话和历史库。

```bash
python3 -B "$reader_script" memory check --source both --summary
python3 -B "$reader_script" memory check --source both --with-state --format jsonl
python3 -B "$reader_script" memory read --ref 'sql:v2:THREAD_ID:rollout_summary' --format jsonl
python3 -B "$reader_script" sessions list --source both --session THREAD_ID
```

`memory check` 核对来源与单会话摘要，不执行记忆生成或切换。SQL 原生记忆正文目前见于 Codex。Claude Code 取原生文件，ZCode 取记忆文件和会话库，Qoder CN 区分 CLI 文件和桌面库，WorkBuddy 的库只提供会话索引，Antigravity CLI 可取独立会话库的问答或查总索引。原始过程优先查对应原件。清单和点读仅选择文件时不需要复制或打开会话库。

单会话的有界问答读取用 `sessions read --session ID --view dialogue --complete`，Codex 按线程核对并取预检后的记忆正文用 `memory check --thread ID --include-text`。检查覆盖缺口，两个命令都不启动模型。XMemory 可选 CLI 通过技能入口调用这些命令。

## 安装

运行读取脚本需要用户自己的 Python 3.9+，普通读取使用标准库。插件与 XMemory 一起列在 `xmemory-marketplace`，可以单独安装 `client-readers@xmemory-marketplace`。完整市场包及迁移步骤见[安装说明](https://github.com/BlueSkyXN/XMemory/blob/main/docs/release-install.md)。

独立技能包为 `ClientReaders-0.11.0-skills.zip`。按需复制完整的 `read-<client>/` 目录，保留脚本与参考文件；无需统一 CLI、PATH 配置、MCP 或后台服务。

从 Conversation Readers 升级时，通过宿主移除旧 `conversation-readers` 插件并保留需要的数据，再安装本插件。独立技能安装需处理旧的五个 `read-*-conversations` 目录。同一客户端避免同时启用插件和同名独立技能。

## 最短读取路径

按要查的数据选择技能。例如，在 Codex 中查 ZCode 会话用 `read-zcode`。查当前客户端的资料时，先看当前对话和宿主已提供的原生记忆，遵循宿主的记忆使用与引用规则。信息足够时无需再运行脚本。

| 手头的信息 | 读取方式 |
|---|---|
| 查阅近期或指定会话 | 优先用本轮能访问目标会话的原生只读工具。例如，Codex 提供 `list_threads` 时可用它定位会话，已有线程 ID 且提供 `read_thread` 时可直接读取 |
| 宿主没有相应工具、结果不全，或需要核对本机原件 | 用对应技能的 `sessions read --root FILE` 或 `sessions read --session ID` 按需补读 |
| 跨会话检索正文、按时间或角色批量提取 | 直接用 `sessions search`，或用 `sessions list` 选出候选后按需 `sessions read`，见[读取会话](#读取会话) |
| 已知原生记忆路径 | 用 `memory read --path FILE [FILE ...]` 点读或批量读取，本地预检后再输出 |
| 需要记忆文件清单及目录归属 | `memory files --format jsonl` 一次枚举多页，需要从历史核对目录归属时加 `--resolve-project` |
| 需要跨文件查重、同源摘要或索引链接 | `memory locate/list`，或给 `memory read/search` 加 `--catalog-metadata` |
| 需要按最后问答时间筛选会话或统计本机项目 | `sessions list --time-basis dialogue` 或 `projects` |

单份原生记忆上限为 8 MiB。超过上限时检查 `memory_file_too_large`，不拼接未读取的内容。脚本会遮蔽已识别的中英文凭据并省略内联媒体。遇到 `privacy_isolated` 或 `privacy_skipped`，查看 `coverage.privacy` 和缺口位置，可继续读独立内容。出现 `privacy_precheck_failed` 时停止，禁止改用原文。

读取本机原件时，Codex 冷会话流式解压，ZCode 和 Qoder CN 桌面版的数据库正文直接查询原库。

以下示例使用 Codex 脚本，其他客户端替换 Skill 目录即可。路径、会话引用和偏移均须来自实际结果。示例采用 Bash / Zsh；其他 shell 可直接把脚本绝对路径写在 `python3` 后。

```bash
reader_script="/absolute/path/to/client-readers/skills/read-codex/scripts/read.py"
python3 -B "$reader_script" --help
python3 -B "$reader_script" doctor
python3 -B "$reader_script" projects --limit 40
```

项目总览的 `parent` / `children` 在筛选与分页前计算；`aliases` 保留已确认的同 inode 路径。`projects --since` 过滤近期会话计数，有记忆的项目仍可显示，`memory_without_sessions` 按全部会话判断。项目候选由用户选择后再用于采集配置。

## 读取会话

查找 Claude Code 执行任务时用户补充的要求，可用 `sessions search` 搜索原话。读取器会把[可确认来自用户的排队输入](skills/read-claude/references/sessions.md)计入问答，按发言时间核对，过滤任务通知和重复副本。

先按项目或标题定位，也可以用 `--root` 指定已知目录、JSONL 或受支持的 SQLite：

```bash
python3 -B "$reader_script" sessions list --project "/absolute/path/to/Maple" --limit 40
python3 -B "$reader_script" sessions list --project "/absolute/path/to/Maple" --time-basis dialogue --limit 40
python3 -B "$reader_script" sessions list --query "导出"
python3 -B "$reader_script" sessions list --root "/absolute/path/to/rollout.jsonl"
```

`list` 统一返回工作区（`project`/`projects`）、会话 ID 与引用（`session_id`/`session_ref`）、原生标题（`title`）、创建时间（`created_at`/`created_basis`）、最近活动时间（`updated_at`）与最近问答时间（`last_message_at`）。普通活动列表优先使用索引、会话表或文件属性，缺索引时按需核对文件元数据，每个文件最多 32 行、64 KiB。按项目查普通 JSONL 时可在同一预算内用尾部记录核对工作区。`--time-basis dialogue` 核对正文后按最近一次人类发言或 AI 回复排序与筛选。需要正文内的改名、跨工作区或完整元数据时加 `--catalog-metadata`。`list --query` 匹配标题或 ID，正文检索使用 `search`。把 `SESSION_REF` 替换为列表返回的完整 `session_ref`：

```bash
python3 -B "$reader_script" sessions read --session "SESSION_REF" --view dialogue --limit 40
python3 -B "$reader_script" sessions read --session "SESSION_REF" --view user
python3 -B "$reader_script" sessions read --session "SESSION_REF" --view assistant
python3 -B "$reader_script" sessions read --session "SESSION_REF" --view process --format markdown
python3 -B "$reader_script" sessions read --session "SESSION_REF" --view full
python3 -B "$reader_script" sessions search --session "SESSION_REF" --kind tool_result --query "通过"
```

针对一个已定位的会话，`--view dialogue --complete` 取预检后的问答。选 `--view evidence --complete` 可加上精简的测试、错误和状态回执。超过 8 MiB 可按 `--window 1`、后续 `next_window` 读取，逐窗核对摘要值。详见[会话输出](skills/read-codex/references/output-sessions.md)。

会话优先使用 `--view` 选择统一语义视图：`dialogue`（问答正文）、`user`（人类发言与手动命令）、`assistant`（AI 回复）、`process`（进度说明、工具请求与返回、代理消息）、`full`（完整可见记录）。缺少原生阶段的助手文本保留在 `assistant` 和 `dialogue`。同一步调用工具时标记 `with_tool_call=true`。`process` 取有原生标记的进度、工具和代理事件。为兼容旧命令，未传视图和筛选时只取 `message`，显式 `dialogue` 还包含手动命令。可通过 `--role` 与 `--kind` 组合精确筛选。旧 `--include-tools` 保留兼容行为。原生记忆使用 `memory` 子命令，其中的 `--role` 选文件用途。

Codex 多段会话用 `sessions list --session ID` 查看各段，再用 `--root FILE` 选择正文。异地来源的后续调用继续携带同样的 `--root`。目录型子代理来源可用 `--include-subagents` 纳入。

按北京时间查某一天的问答时，先用活动跨度找候选，再对每个候选按消息时间读取。把 `SESSION_REF` 换为列表中的引用。这样也能找到当天聊过、后来又继续的会话。

```bash
python3 -B "$reader_script" sessions list --project "/absolute/path/to/Maple" --since "2026-10-16T00:00:00+08:00" --until "2026-10-16T23:59:59.999999+08:00"
python3 -B "$reader_script" sessions read --session "SESSION_REF" --view dialogue --since "2026-10-16T00:00:00+08:00" --until "2026-10-16T23:59:59.999999+08:00"
```

无时区的时间按 UTC 解释。JSONL 的项目筛选选中包含该目录的会话，read/search 仍可返回同一会话的其他项目片段，归属要结合事件项目和正文核对。

## 读取原生记忆

`store` 是读取器发现的一处原生记忆存储目录。初始化可用文件清单分页。项目归属、索引和重复关系由编目命令提供。

```bash
python3 -B "$reader_script" memory files --limit 40
python3 -B "$reader_script" memory files --resolve-project --format jsonl --limit 40
python3 -B "$reader_script" memory locate --limit 40
python3 -B "$reader_script" memory list --store "/absolute/path/to/store" --outline
python3 -B "$reader_script" memory list --project "/absolute/path/to/Maple" --role topic session_summary
```

`memory files --format jsonl` 每行输出一页，读到 `next_offset=null`。需要遍历会话确认归属时，各页共用一次解析结果。`--store` 与 `--project` 互斥。默认 `memory list` 至少指定其中一个，显式选择来源时可直接列出。`memory read` 支持同批多个路径，校验全部路径后仅打开当页正文。单篇长文使用 JSONL 时，文件头、目录和关联信息只在第一页返回，后续页保留来源、SHA256 和正文偏移。

```bash
python3 -B "$reader_script" memory read --path "/absolute/path/to/store/MEMORY.md" "/absolute/path/to/store/topic.md" --max-chars 6000
python3 -B "$reader_script" memory read --path "/absolute/path/to/store/topic.md" --section 0
python3 -B "$reader_script" memory read --path "/absolute/path/to/store/topic.md" --format jsonl --max-chars 6000
python3 -B "$reader_script" memory search --store "/absolute/path/to/store" --query "回滚"
```

常用角色包括 `index`、`topic`、`session_summary`、`profile`、`activity`。索引用于导航，实际内容按文件角色读取；备份默认只列元数据，显式 `--include-backups` 才读取正文。

`duplicate_of` 标注同客户端字节相同的文件，`same_session_as` 标注同一原生会话的摘要，`migrated` 标注迁移状态。读取器保留各文件，AI 根据正文差异决定如何整理和计证。`--project` 下遇到 `ambiguous_project` 时跳过该目录的正文，先核实候选。`orphan`、`ambiguous` 或 `project=null` 保留未定归属，`near` 只提供查找线索。

## 分页与覆盖怎么读

| 情况 | 返回字段 | 后续操作 |
|---|---|---|
| 列表、检索或总览还有下一页 | `has_more`、`next_offset` | 原条件不变，将返回值传给 `--offset` |
| 会话某条正文被截断 | `truncated`、`record_ref`、`next_text_offset` | 用 `sessions read --record` 定位，再以 `--text-offset` 展开；沿用相同的事件类型和角色 |
| 记忆正文尚未读完 | `next_text_offset` | 连续阅读用单次 `--format jsonl` 逐行取页，直到 `next_text_offset=null`。末页只含全文的一部分时仍有 `truncated=true`。单独跳转用同一 `--path` 和 `--text-offset` |
| JSONL 活文件变化 | 首次 `snapshot` 映射、变化错误 | 后续 read 传 `snapshot[session_ref]`。若命中项有 `snapshot_key`，用其路径作为 `--root`，改传 `snapshot[snapshot_key]`。发生变化后重新定位 |
| 记忆文件读取中变化 | `sha256`、`source_changed_during_read` | 重新列出并核对版本，避免拼接不同版本的正文 |
| 结果中存在读取缺口 | `coverage`、`warnings` | 按具体来源、格式或上限处理，保留未读范围 |
| 已扫描告警未在本页返回 | `warnings_outside_filter` | 结合筛选和分页定位范围外告警 |

列表默认每页 40 项，最多 200 项。正文每页默认 6,000 字符，最多 100,000 字符。`sessions --max-sessions` 默认最多检查 200 个候选会话。遇到 `session_scan_limit` 用 `--root` 缩小范围或提高 `--max-sessions` 后重新查询。翻页只能继续查看已检查的结果。

正文先遮蔽，再检索和切片，字符偏移基于遮蔽后的文本。会话 `--text-offset` 要与 `--record` 配合；记忆 `--section` 和 `--text-offset` 互斥。章节截断后按返回的 `next_text_offset` 继续，并将 `--max-chars` 限在 `section_end - next_text_offset` 内。

`coverage.scan_complete` 结合扫描缺口和结果分页判断，长文本还需检查各条截断字段。ZCode 和 Qoder CN 桌面会话按标题或活动时间查询时，先筛选会话表，再对候选应用 `--max-sessions`。SQLite 在原件上读取已提交的数据。离线归档有同一时点的主库及非空 WAL 时，可在内存恢复缺失的共享索引。出现 `sqlite_wal_incomplete` 时，仅使用可恢复的记录并核对归档。一次会话查询复用读事务，下一页使用新的事务。主库和事务日志均不复制。

| 输出 | schema |
|---|---|
| 会话 | `conversation-readers/v1`，为兼容保留历史名称 |
| 原生记忆 | `client-readers/memory-v1` |
| 项目总览 | `client-readers/projects-v1` |
| 运行自检 | `client-readers/doctor-v1` |

默认输出 JSON，读取类命令可加 `--format markdown`；两种形式都遵守分页与截断。关键词搜索为不区分大小写的字面匹配。完整定义见[会话输出契约](skills/read-codex/references/output-sessions.md)与[原生记忆输出契约](skills/read-codex/references/output-memory.md)，六个技能随包携带同一份公共契约。

## 运行环境与自检

```bash
python3 -B "$reader_script" doctor
# 需要了解已有解释器时再执行；仅探测，不切换环境
python3 -B "$reader_script" doctor --candidates
```

`doctor` 报告当前解释器、数据根和已有后端；`--candidates` 额外启动已找到的解释器做限时探测。脚本不安装依赖或自动换解释器。调用方可使用用户指定的 `CLIENT_READERS_PYTHON`；XMemory 的对应选择为 `XMEMORY_PYTHON`。

Codex 压缩会话按下列顺序使用已有能力：

```mermaid
flowchart TD
    A["compression.zstd"] -->|"不可用"| B["backports.zstd"]
    B -->|"不可用"| C["zstandard · 支持跨 frame"]
    C -->|"不可用"| D["绝对 PATH 目录中的 zstd"]
    D -->|"不可用"| E["常见安装前缀中的 zstd"]
    E -->|"不可用"| F["zstd_missing 与未读数量"]
```

已有 Python 后端时，普通命令省去外部探测；`doctor` 仍列出全部可用后端。缺失时根据自检选择已有 Python 或由用户决定安装后端。脚本输出统一为 UTF-8，支持 `python3 -I -B` 隔离调用。

## 常见问题与数据范围

| 现象 | 核对方法 |
|---|---|
| 数据存在但 locate 没找到 | 核对默认客户端根和实际布局；memory 命令不跟随自定义客户端环境变量 |
| `list_requires_store_or_project` | 为 `memory list` 指定实际返回的 `--store` 或项目路径 |
| `not_in_store` | 从 locate/list 返回的路径读取，检查是否越界或链接到 store 外 |
| `memory_read_error`、`frontmatter_partial` | 按文件定位核对权限、内容和未支持的元数据形状，保留读取缺口 |
| `snapshot_changed_or_unsupported` | 重新定位变化的 JSONL；SQLite 不使用此参数 |
| `zstd_missing` | 运行 doctor，选择已有后端或明确安装需要的能力 |
| 空结果 | 同时看 `coverage.content_status`、告警与筛选范围；区分无命中、格式不支持和未读全 |

程序只读本机，不联网、不调用模型、不写记忆库。常见凭据会遮蔽，输出仍属于用户私有资料；保存或分享前按内容检查。来源中的历史命令仅作材料。

## 维护与验证

仓库的 `tools/client_readers/` 是公共实现及契约维护源，`tools/sync_client_readers.py --apply` 同步六份自包含脚本和两份输出契约。修改维护源后再同步；每个 Skill 独立运行，无运行期跨目录依赖。

在源码仓库根执行检查与构建，输出目录选择尚无同名归档的位置：

```bash
python3 -B tools/build_client_readers.py --check
python3 -B -m unittest tests.test_client_readers tests.test_client_memory tests.test_client_runtime -v
python3 -B tools/build_client_readers.py --output dist/readers-check
```

构建生成本地归档与 SHA256，不安装或发布插件。已有程序、CI 与行为验收的证据范围见[验证记录](docs/validation.md)。许可证：[GNU GPL v3](LICENSE)。
