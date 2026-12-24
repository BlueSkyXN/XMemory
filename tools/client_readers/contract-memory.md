# 原生记忆与项目输出契约

Python 3.9+；只读本机，不联网、不调用模型、不写客户端、缓存或索引。维护源在 `tools/client_readers/`，技能内代码由同步工具生成。

## 命令与范围

```text
read.py projects [--since DATE] [--project PATH ...]
read.py memory files [--store PATH | --project PATH ...] [--resolve-project] [--role ROLE ...] [--format jsonl]
read.py memory locate [--project PATH ...]
read.py memory list (--store PATH | --project PATH) [--role ROLE ...] [--outline]
read.py memory read --path FILE [FILE ...] [--section N | --text-offset N] [--max-chars N] [--catalog-metadata]
read.py memory read --path FILE --format jsonl [--section N | --text-offset N] [--max-chars N]
read.py memory search --query TEXT [--store PATH | --project PATH] [--role ROLE ...] [--catalog-metadata]
read.py doctor [--candidates]
```

`--project` 正向计算项目归属，不由目录 hash 反推项目。`--store` 必须是当前客户端发现的存储位置。`memory read --path` 只接受已知 store 内的记忆文件；越界或通向 store 外的文件链接报 `not_in_store`。备份默认只列元数据，不读正文；显式 `--include-backups` 才读取。`.git/`、`.DS_Store` 不参与结果。

`memory`、`projects` 和 `doctor` 的客户端数据根固定为当前用户主目录下的默认位置，没有 `--root`，也不读取 `CODEX_HOME`、`CLAUDE_CONFIG_DIR`。迁到其他位置的数据无法由这些命令定位；WorkBuddy 工作区记忆仍按会话 cwd 或 `--project` 发现。会话命令可用 `sessions ... --root PATH` 指定原件。

默认 JSON，可用 `--format markdown`。列表、检索和总览默认每页 40 项，`--limit` 上限 200；按 `next_offset` 继续，不把单页当全量。`--role` 可重复或列多个值。`--since` 是会话最近时间的下界，不据记忆文件旧 mtime 删除候选。

## 选择文件和 SQLite

普通文件命令保持原行为。以下命令用于核对来源，`--source file` 限定文件，`sqlite` 限定数据库，`both` 并列候选。只需文件目录时沿用普通 `memory files`。按路径点读用 `--path`，按 SQL 清单返回的 `source_ref` 点读用 `--ref`。指定 `--source` 的核对模式不使用 `--store`、`--resolve-project` 或 `--catalog-metadata`。只允许记忆时不要加 `--with-state`。

```text
read.py memory check --source both --summary
read.py memory check --source both --version v2 --with-state --format jsonl
read.py memory files --source sqlite --version v1 --role session_summary
read.py memory list --source both --thread ID
read.py memory search --source both --query TEXT
read.py memory read --ref sql:v1:ID:raw_memory --format jsonl
read.py memory read --ref sql:v2:ID:rollout_summary --section 0
read.py memory jobs --version v2 [--thread ID]
```

- Codex 用 `--version v1` 或 `--version v2` 限定原生库。对照时省略版本。文件按官方布局定位，数据库按版本分别选数字后缀最大的现存库。清单只列元数据，`check` 对照两版逐线程摘要正文并检查 V2 入口，其他文件只列角色与规模。`--summary` 省去明细。明细按 `next_offset` 续页。正文点读和检索沿用预检与 8 MiB 上限。
- `coverage.versions` 分列提取量、上次整合选中量、文件量和整合进度。`coverage.comparison` 按线程和版本报告 `matched`、`file_only`、`sqlite_only`、`different`、`ambiguous` 或 `unverified`。比较时只去掉官方文件头和写出时附加的一次换行。`matched` 仅表示同版摘要正文一致。`same_session_as` 只表示同源，不抹去内容差异。`cross_version_same` 和 `cross_version_different` 从两版可比的 SQL 摘要或文件摘要逐字对照。并发改写导致 `source_changed_during_read` 时丢弃本轮结果并重查。
- `--with-state` 额外读取 Codex 线程元数据，可用于核对项目、`memory_mode`、归档和更新时间。按项目筛选 SQL 需要此参数。`indexed_modes` 统计索引内的资格，`indexed_without_extract` 表示所查范围内暂无现存提取，可能涉及任务、保留期限或筛选条件。状态未知保留缺口。`jobs` 返回阶段任务状态及重试信息，省略所有权令牌和原始错误。任务成功、被整合、后续使用是三个独立事实。仅 Codex 支持这些参数和两版原生提取表。
- 六个客户端都可用 `--input PATH` 单独读已有材料，按扩展名选 JSONL 或 SQLite（`.sqlite`、`.db`）。只接受对应客户端的行，不扫描本机存储。JSONL 每行是一个对象，SQL 表名为 `reader_memory`，列为 `client, id, thread_id, project, role, text`。例如 `{"client":"claude","id":"m1","thread_id":null,"project":null,"role":"topic","text":"月末复核"}`。同一客户端的 id 唯一，用 `memory read --input PATH --ref m1` 点读。已有材料不推断原生版本或资格，不提供自动导出。没有适配的原生记忆表时 `native_memory_sqlite=false`。
- 缺少数据库时仍核对已有文件，缺少文件时仍列已有提取。未见、无法读取和内容冲突分别记录。缺少记录不构成删除、遗忘或重建来源的指令。

## 比较不同时间的原生记忆

Codex 文件核查会在读取前后比较所选版本和文件角色的成员与修订，包括整合记忆和活动摘要。指定角色时，其他角色的内容变化不会使该次检查失效。`memory check --source file --fingerprints` 可重复加 `--mark-thread ID`，预检后的正文完整提及任一给定线程标识时返回 `mentions_thread=true`。也识别 `rollout-…-线程UUID[_分段UUID].jsonl[.zst]` 文件名，只取逻辑线程 ID。此标记仅用于复核来源，不表明作者或记忆资格。

使用 `memory check --fingerprints --format jsonl` 核对选中材料。可用 `--role` 缩小范围。预检成功后，每项的 `sha256` 对应完整原始字节，`content_sha256` 用于比较正文。Codex 文件摘要仅在能识别文件头、分隔行和末尾换行时去除封装，与同线程同版本的 SQL 摘要比较。其他正文沿用原始校验值。缺少正文、封装无法确认或隔离时保留缺口，不把空值当作相等。默认的 check 和 files 行为不变。

该选项不返回正文，不能同时使用 `--summary` 或 `--include-text`。检查 `coverage.fingerprints`、`scan_complete`、`privacy` 和末页。若显式指定 Codex `--with-state`，只查询线程 ID、工作区及记忆资格，在前后两次短事务中复核这些字段。与归属无关的活动时间刷新不影响本次核对。记忆文件和提取库仍检查读取期间的变化。

非 Codex 的本机来源可显式加 `--resolve-project`，允许另外从会话元数据定位工作区，例如发现 WorkBuddy 的项目记忆。只查文件时不加该选项，已知项目可直接给 `--project`。独立输入仍只查指定材料。

## 按线程复用 Codex 材料

`memory check --thread ID --include-text` 在同一次核对中附上该线程的预检后正文，包括有内容的 V1 原始提取。仅用于明确指定的本机 Codex 线程，不能和 `--summary`、`--input` 混用。两版一起核对或用 `--version` 限定，不需要读取完整会话。默认核查不输出正文。`coverage.includes_text` 标记本次请求，仍需检查每一项实际是否有 `text`。正文合计超过 8 MiB 时改为逐版、逐角色或逐原件点读。

## 文件清单与编目范围

`memory files` 仅枚举已知目录的记忆文件，不打开任何 Markdown 正文，返回 `path`、`store`、`role`、`size`、`mtime`、`project`、`candidates`、`store_status`，支持分页。默认 `metadata_scope=file`，不访问会话历史或数据库；显式加 `--resolve-project` 或传 `--project`（Codex 全局记忆按文件头部归属项目，仍需 `memory list --project`）时为 `metadata_scope=store`，仅计算目录级项目归属（例如 ZCode 只执行去重工作区查询），仍不读取 Markdown 正文或迁移账本。仅在显式 `--include-backups` 时列备份。WorkBuddy 的外部工作区可传 `--project`、已知记忆目录或 `--resolve-project`；未给范围时只列用户目录并提示补充范围。

`memory read --path FILE [FILE ...]` 按输入顺序校验全部路径的 store 边界与角色，然后只打开当页的 Markdown。已知路径的 `coverage.total_items` 计入整批，续页携带相同路径与返回的 `next_offset`。按项目读取 Codex 会话摘要时，在文件所在页核对头部 cwd。`--section` 与 `--text-offset` 仅用于单文件分段展开。`memory search --store DIR --query TEXT` 在选定目录按角色逐份检查正文，按实际命中分页。`memory search --project` 对按目录归属的客户端先限定工作区，再读符合条件的 Markdown。Codex 的全局摘要按文件头部归属项目，按项目检索仍需编目。Claude Code 多路径读取只核对这些文件所在目录的会话归属。省略 store 的检索会枚举已知目录。纯文件读取返回 `metadata_scope=file`，解析目录归属时为 `store`。两者都保留文件自身的 SHA256、frontmatter、原生会话线索及其自带的归属。此范围的 `indexed`、`migrated` 为 null，`duplicate_of`、`same_session_as` 为空数组，尚未计算跨文件关系。读取时文件被替换或变更会报告 `source_changed_during_read` 并丢弃该次正文。

需要跨文件查重、索引链接关系、Codex 文件级项目归属或迁移记录时，使用 `locate/list`，或在 `read/search` 加 `--catalog-metadata`。下表的会话扫描与范围外告警描述编目模式。

连续取清单用 `memory files --format jsonl`。一次枚举后从 `--offset` 起逐行输出，每行至多 `--limit` 项，空清单也输出一页。需要目录归属时加 `--resolve-project`，同一进程只解析一次。Claude Code、Qoder CN 和 WorkBuddy 的归属解析可能需要遍历会话记录。每页检查告警，读到 `next_offset=null` 结束。单独重启命令会重新枚举。

连续读取单个长文件用 `memory read --path FILE --format jsonl`，每行是一个 JSON 页，`--max-chars` 控制每页字符数。文件模式一次读取完整原件，计算 SHA256、解析元数据并脱敏。首项提供完整文件元数据，后续项只带 `path`、`role`、`source_ref`、`sha256`、正文和长度、偏移、截断及章节边界。指定 `--section` 时在章节结尾停止，围栏内的标题不分章。指定 `--text-offset` 时从该位置读到文件结尾。读到 `next_text_offset=null` 即到本次范围末尾，也可提前关闭管道。单独启动数字偏移查询会重新校验当时的完整文件。

## 单文件上限与本地预检

- Client Readers 0.10.0 对记忆正文按原始字节限制为每文件 8 MiB。清单仍列出大文件。超过上限时返回 `memory_file_too_large`、大小、上限和经遮蔽的来源定位。点读保留该项但没有 `text`，检索或编目报告覆盖缺口，其他可读文件继续。调整 `--max-chars` 只改变输出分页。
- 生成章节、检索、分页前，统一遮蔽密码、口令、密钥、令牌等已知中英文赋值和常见凭据，内联图片、音频数据 URL 替换为 `[媒体已省略]`。结构化敏感字段的值整体遮蔽，包括嵌套值。路径、标题和告警同样检查。已遮蔽的定位字段不可当作原路径使用。
- `秘钥`、`私钥`、`secret`、`client_secret`、`private_key` 等赋值也会遮蔽。YAML 缩进的块值按整体处理。普通资源定位字段 `token` 保留，已知凭据格式仍会遮蔽。仅提及媒体类型或省略号示例的文字保留。

`read` 和 `search` 的 `coverage.privacy` 按本次调用检查的正文计数。`redacted` 统计敏感值遮蔽，`media` 统计媒体占位，`isolated` 统计隔离的可疑片段，`skipped` 统计整条跳过的独立正文。折行媒体可能同时计入媒体和隔离。普通文字中已有的占位符不计入替换。重复扫描的前缀和同一文件 JSONL 续页不能累加。

`privacy_isolated` 或 `privacy_skipped` 告警只给出从 1 开始的安全序号（`file:N` 按本次选定文件的遍历顺序，点读含已跳过的分页前缀），不附原文。仍可继续读独立内容。此时 `scan_complete=false`，即使搜索无命中也要报告缺口。值的边界无法保证、风险可能延伸或检查器异常时，返回 `privacy_precheck_failed` 和退出码 2，停止后续读取。禁止改读原文。点读跳过的文件只返回定位字段。JSONL 先前已发出的页不能证明后续读取完成。

## 共同信封

原生记忆返回 `object_type=memory`，文件的 `role` 是用途（如 `index`、`topic`、`session_summary`）。某篇摘要仍是记忆文件，追溯说话人时按其原生会话引用进入 `sessions`。记忆 `schema=client-readers/memory-v1`，总览 `schema=client-readers/projects-v1`，自检 `schema=client-readers/doctor-v1`。

`client`、`data_root` 给出客户端与实际数据根。`warnings` 由全局告警与本页局部告警组成：`locate` 包含本页 store 及其下属文件的告警；`list/read/search` 只包含本页文件的告警。`warnings_outside_filter` 是其余已扫描局部告警的条数，包含因筛选或分页未返回的告警，按告警文字去重，不计提示。`projects` 将可归属的局部告警附在对应项目页，其余计入范围外数量。

全局告警保留 `source_unavailable`、`migration_ledger_unreadable`、`data_root_override_available` 等无法限定到条目的缺口；会话扫描告警先按来源文件记录，再按下表分配。局部告警还包括 `frontmatter_partial`、`memory_read_error`、`missing_index_target`、`outside_store_symlink`、`automation_config_unreadable`、`automation_cwds_invalid`。缺失索引目标归到索引文件，越界链接、目录中无法读取的文件及自动化配置问题归到 store。

| 客户端 | 记忆命令的会话扫描范围 | 会话扫描告警去向 |
|---|---|---|
| Claude Code | 只扫有 memory/ 的编码目录；指定 --store/--path 时只计算目标目录归属 | 挂到所在 store，并传给其文件条目，因为文件的 project 依赖该归属 |
| Qoder CN | CLI 按编码目录归属；旧分类仍依赖全部会话 cwd | CLI store 编码目录内的来源挂到该 store 及文件；其他目录、桌面库来源的告警为全局 |
| WorkBuddy | 全部会话 cwd，用于发现工作区 | 全局 |
| Codex | 只有 locate 扫描近期主会话头部 | 归属与 recent_injection 扫描中的告警挂到正规 codex-v1/codex-v2 store |
| ZCode | 沿用 SQLite 元数据读取 | 原有数据库读取告警保持全局 |
| Antigravity CLI | 没有原生记忆 store，locate 不读会话；projects 读索引库与正文首行 | 索引库告警为全局，正文与工作区路径告警挂到对应项目行 |

Claude 编目按编码目录在当前调用内复用扫描结果，不访问全量会话缓存。编目指定单文件或 store 时，其他 store 仍枚举文件并计算 SHA256，以保留 `duplicate_of`，但不计算其项目归属、不进入输出。`projects` 仍扫描全部会话；来源告警挂到该文件涉及 cwd 的项目行，没有产出任何 cwd 的来源告警保留为全局缺口。

`read` 初次编目失败时只返回文件定位信息和告警，编目后正文无法读取时保留已取得的元数据和告警，两种情况都不返回 `text`。所选范围内未能编目的文件会降低 `list/search` 覆盖率。无法读到 Codex 摘要头部时，无法按项目排除该文件，也要报告缺口。`search` 跳过不可读文件并在全局报告 `memory_read_error: <path>`，使 `scan_complete=false`，且不重复计入 `warnings_outside_filter`。

`read/search` 的 `sha256` 对应本次正文读取所用的完整原始字节，计算发生在遮蔽与分页之前。编目或正文读取期间文件版本或内容变化时，丢弃这次正文和过期归属，报告 `source_changed_during_read`。read 仅保留定位信息，search 跳过变化文件并报告全局缺口，`scan_complete=false`。重新定位后再读。

项目目录撞名时，文件条目保留 `store_status=ambiguous` 和 `candidates`。指定 `--project` 时，read 不返回归属未定的正文，search 跳过此目录并报告 `ambiguous_project`。先用清单核对候选，确认来源后可按明确路径读取。Codex 自动化显式配置的多个工作区按配置匹配。

`coverage.total_items` 是筛选后的总项数；`scan_complete` 仅在本页无缺口告警、全局无缺口且无下一页时为 true。`compressed_twin:` 为提示类前缀，不参与缺口判定；范围外局部告警也不降低本页覆盖率。`has_more`、`next_offset` 描述项目或文件分页，长正文继续使用 `next_text_offset`。

`memory locate` 另含 `summary={layout: {status: count}}`，按分页前全部选中的 store 汇总。Qoder CN 旧版每个分类仍独立列为 store。

ZCode 与 Antigravity CLI 的输出另含 `known_non_memory`，列出本机存在、但不属于原生记忆的数据路径。Antigravity CLI 没有原生记忆 store，locate 结果为空列表。

`runtime` 给出当前 `python`、`executable` 和选用的 zstd 后端。会话仍保留历史 `schema` 值与引用格式；新字段不改变原引用。

## Store

每项含 `path`、`layout`、`scope`、`project`、`candidates`、`status`、`aliases`、`files`、`latest_mtime`、`near`、`recent_injection`。`project` 为 `{path,basis}`，无法唯一归属为 null；撞名的所有路径放在 `candidates`，不自动选择。`files` 不计备份。`aliases` 为同 inode 的 store 其他路径写法。`near` 只表示疑似正规目录，不是已认定归属。

- `layout`：`zcode-project`、`claude-project`、`codex-v1`、`codex-v2`、`codex-automation`、`workbuddy-workspace`、`workbuddy-user`、`workbuddy-persona`、`qodercn-cli-project`、`qodercn-desktop`、`qodercn-legacy`。
- `scope`：`project`、`global`、`user`。
- `status`：`ok`（有文件）、`empty`（唯一归属或全局位置无文件）、`orphan`（项目归属未知）、`ambiguous`（撞名）、`unmounted`（所在外置卷未挂载）、`unofficial`（非官方或停用位置）、`unsupported`（未知布局）。项目目录本身缺失不等于外置卷未挂载。
- `basis`：`zcode_path_hash`、`zcode_identity_hash`、`encoded_cwd`、`session_cwd`、`automation_cwds`、`project_arg`、`workspace_path`（WorkBuddy 已知目录）、`none`。没有唯一归属时 `project=null`，不伪造依据。

Codex V1/V2 正规 store 另有 `last_written`。仅 `memory locate` 计算 `recent_injection`，按最近 7 天主会话头部统计 `user`、`automation`，带 `days` 与 `checked_main_sessions`；无可查主会话时为 null。Codex 的 `memory list/read/search` 不读取会话。不以文件更新时间推定注入版本、双写开关或所有会话行为。

## Memory file

每项含 `path`、`rel`、`role`、`size`、`mtime`、`sha256`、`frontmatter`、`frontmatter_partial`、`native_session`、`project`、`indexed`、`duplicate_of`、`same_session_as`、`migrated`。

- `frontmatter` 支持顶层标量、行内简单列表、任意键下一层映射、块式标量列表、普通标量续写；嵌套子键同样支持续写和块式列表。缩进只用空格，空行与 `#` 开头的行跳过；块式列表各项缩进一致。普通标量不以引号或 `[` 开头时，后续更深缩进、非 `- ` 开头的行去首尾空白后以单空格连接，续写中的冒号保留。空值且没有更深行时为 `""`。旧分类目录名仍覆盖 `category`。
- `frontmatter_partial` 完整时为 `[]`；不支持 `|`/`>` 块标量、`{}` 行内映射、锚点/别名/标签（`&`、`*`、`!`）、两层以上映射、映射型列表项、跨行带引号字符串或制表符缩进。相应键不输出值，并记录键名（嵌套为 `parent.child`）；无法归属的行记为 `line:<N>`。重复键保留首次值，并记录该键。
- 每个文件最多一条 frontmatter 告警：`frontmatter_partial: <path>; keys=<k1,k2>; lines=<n>`，`lines` 为涉及不支持写法的非空、非注释行数。缺少结束分隔符时元数据为空，`frontmatter_partial=["line:1"]`，告警为 `frontmatter_partial: <path>; missing_delimiter`。
- `native_session={client,id,from}` 是线索，不能直接当已经核实的原生身份；Codex 摘要另保留头部 `rollout_path`。
- `indexed` 依据同 store 索引的 Markdown 链接或 `[[名称]]`；无索引为 null，有索引但未链接为 false。缺失目标进入 warnings。
- `duplicate_of` 列同客户端原始内容 SHA256 相同的其他文件；`same_session_as` 标同一原生会话的其他摘要；只标注、不合并。
- Qoder CN 命中目标账本时 `migrated={imported_at,unchanged}`；`unchanged` 比较当前字节 hash，不把迁移等同于独立来源。账本状态不明时不推断 imported/skipped 与生成文件的语义关系。

角色：`index`、`topic`、`consolidated`、`session_summary`、`raw_extract`、`daily`、`note`、`profile`、`persona`、`skill`、`automation`、`process_log`、`instructions`、`activity`、`backup`、`unknown`。同名 MEMORY.md 的角色以客户端布局为准。

`--outline` 返回 `section`（从 0 起）、`level`、`title`、`text_offset`；忽略代码围栏内标题。正文先完整遮蔽，再按字符偏移分页，默认 6000、最多 100000 字符。`--section N` 从该标题读到下一标题，`section_end` 给出该段终点；截断后用返回的 `next_text_offset` 继续，`--max-chars` 不超过 `section_end - next_text_offset`，以免展开到下一段。`text_chars` 是完整遮蔽后长度；`source_ref` 是实际文件路径。关键词为不区分大小写的字面检索，不是语义搜索。来源变化后应重新列出并核对 hash，不把不同版本的文本片段拼成完整读取。

## Projects

每项含 `path`、`aliases`、`exists`（true / false / `unmounted`）、`sessions={count,first,last}`、`memory={stores,files}`、`flags`、`parent`、`children`。按最近会话使用时间排序。未唯一归属的记忆不计入某一候选的文件数。

同项目内，文件名有不同原生段标识且与 Codex 线程 ID 一致的分段按一个会话计数，改名或同段副本仍单独统计。ZCode 排除已删除会话，目录归属也使用相同范围。

按日期筛选时，项目中无法核实时间的会话报告 `session_time_unknown`，不计入已确认数量。Antigravity CLI 在旧索引与较新原件冲突时会核对文件尾部。`--since` 只过滤会话计数、first/last 和排序依据。`memory_without_sessions` 按全部会话判断，含同 inode 的别名。保留已有行选择规则：有记忆的项目继续显示，仅有旧会话且未由其他条件引入的项目不显示。

`parent` 为最近祖先项目行的主路径，比较时同时检查主路径及 aliases；宽根不参与父子关系，没有祖先时为 null。`children` 为 parent 指向本行的直接子项目数。两项均在 --project 筛选与分页之前计算，筛选后保留原值，供调用方按父项目分组。

`flags`：`case_variant`、`alias`、`collision`、`nested`、`broad_root`、`unmounted`、`memory_without_sessions`、`orphan_nearby`。等于自身 anchor 的文件系统根（含 Windows 盘符根）、用户主目录和 macOS 根目录下 Volumes 的直接子目录标为 `broad_root`，计算 `nested` 时既不作父目录也不作子目录。其余父子项目标为 `nested`。同 inode 的路径合为 aliases；不同 inode 的 worktree 与大小写变体并列，不替用户合并项目。

Codex 的项目归属取 rollout 首行 `session_meta`。最近活动优先取原生线程索引里与 ID、原件路径匹配的更新时间。原件晚于该时间或缺少匹配项时，按 rollout 记录中的最新时间筛选与排序。时间缺失时 `last` 为 null，按日期查询会在该项目报告 `session_time_unknown`，只计入已确认的近期会话。会话中途切换目录的归属可用 `sessions read` 核对。

## 运行环境

用用户自己的 `python3`；用户明确指定 `CLIENT_READERS_PYTHON` 时由调用方使用它。脚本不进入项目虚拟环境、不自行换解释器、不执行安装、升级或卸载。低于 3.9 报错停止。

zstd 固定顺序：`compression.zstd` → 已有 `backports.zstd` → 已有 `zstandard` → PATH 的 `zstd` → 常见前缀的 `zstd`。zstandard 先用空输入试调 `stream_reader(..., read_across_frames=True)`；探测期间出现任何 Exception 都视为该后端不可用并继续回退，实际读取也传该参数。前缀包括 Apple/Intel Homebrew、Linuxbrew、MacPorts；没有 Homebrew 也可使用 Python 后端。外部工具使用参数列表、超时、流式读取和退出码检查，不经 shell。全部缺失时给出 `zstd_missing`、未读数量与文字建议：指定已有 Python 3.14+；或 `python3 -m pip install --user backports.zstd`；或 macOS `brew install zstd`。由用户自行选择执行。

已有 Python zstd 后端时，普通命令及 `runtime` 信息不启动外部探测；`doctor` 补充列出所有可用后端。PATH 查找结果的所在目录必须属于 PATH 中的绝对路径项，排除当前目录隐式搜索和相对项；常见安装前缀继续探测。

`doctor` 给出当前解释器来源、版本、包数、PEP 668 标记、选择依据、各可用后端及数据根状态。`--candidates` 只以 `-I -B` 启动已找到的其他解释器做探测，每个限时 5 秒；不用于自动切换。别名仅识别 shell 文件里的字面路径，不执行 shell 配置或动态表达式。TOML 先用已有 `tomllib`；无该模块且完整子集解析失败时，自动化配置只要求第一个表头之前的顶层 `cwds`、`name`、`rrule` 可由子集解析，其余值整体跳过。字符串内部及子表中的同名键不参与顶层归属。
