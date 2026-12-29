# 用脚本采集 XMemory 候选

一次提取用 `p1`，定时增量用 `collect`。脚本负责读取、预检、切段、验证引用和记录进度。每个需提取的分段只向选定的程序提交一次。已有原生记忆直接生成复核清单，模型调用为零。两条命令都不修改共享 Markdown 库。

需要从多端材料生成独立的主题笔记、主记忆和导航时，使用 [`build` 三道流水线](build.md)。该命令有独立的调用预算、进度和输出目录。

独立目录内用 `./xmem`，也可以用 `python3 -B xmem`。移动时保留同目录的模块和 `readers/`。在插件包中可将下文的 `./xmem` 换为 `python3 -B xmemory/scripts/xmemory.py`，从 `skills/` 目录运行。内核和六端读取器使用 Python 3.9+ 标准库。TOML 配置和可选 SDK 适配器需要 Python 3.11+。

## 先预览一个会话

```bash
./xmem p1 --client antigravity --session SESSION_ID --source file --dry-run
./xmem p1 --input selected.jsonl --provider codex --dry-run
./xmem p1 --input - --runner ./my-runner --output candidates.json < selected.jsonl
```

前两条命令预览。第三条会执行指定的程序。`--input -` 接受 UTF-8 Reader JSONL，每行一个事件。下面两行是同一会话。

```jsonl
{"client":"claude","session_id":"demo","seq":1,"id":"a","role":"user","kind":"message","timestamp":"2026-10-06T09:00:00+08:00","text":"只在工作日生成日报。"}
{"client":"claude","session_id":"demo","seq":2,"id":"b","role":"assistant","kind":"message","timestamp":"2026-10-06T09:01:00+08:00","text":"建议先核对日历。"}
```

文件和标准输入中的单会话可以推断客户端与会话 ID。多会话文件或 Reader SQLite 需要同时给出 `--client` 和 `--session`。从客户端原件读取时由 Reader 定位，可用 `--session-root` 收窄。原件和 Reader 导出格式分开使用。

`p1` 默认向标准输出返回 `xmemory/extract-v1` JSON。`--output` 指定一个新文件，成功时标准输出只报文件位置和计数。预览返回 `parts`、`planned_calls` 和 `source_revision`。超过一次调用时可用 `--part 1 --revision VALUE` 逐段执行。超长会话从 `--window 1` 开始，按 `next_part`、`next_window` 继续。需要自动续跑时选 `collect`。`p1` 只处理这一次输入。

自定义程序从标准输入接收一个 JSON 对象，字段为 `instruction`、`allowed_kinds`、`answer_template`、`messages`，可选 `continuity`。前文只供参考。标准输出只写一个对象，复制本次 `answer_template.basis`，用本段 `ref` 选择相应作者允许的类别。没有候选时返回空列表。脚本从原文恢复引文和位置，拒绝不存在的引用、作者错配和改写的引文。可重复使用 `--runner-arg=值`。

```json
{"basis":"复制本次的值","items":[{"ref":"m1","kind":"requirement","claim":"日报限工作日生成。"}]}
```

## 配一次，每次只跑一轮

`collect` 默认预览，显式加 `--run` 才保存结果。下例只读取 Codex 与 Claude 的原生记忆。首次扫描会列出所选范围已有的材料。先核对来源和数量，再交给外部定时器。

```bash
./xmem collect --client codex --client claude --dry-run
./xmem collect --client codex --client claude --run
./xmem collect --client antigravity --kind sessions --provider codex --yesterday --timezone +08:00 --dry-run
```

下面是一个可保存为 `config.toml` 的示例。它增加了 Codex 整合记忆和 Antigravity 会话。只保留允许采集的来源。仅复用原生记忆时去掉 `session_clients` 和整个 `[p1]` 段。

```toml
[collection]
clients = ["codex", "claude"]
session_clients = ["antigravity"]
overview = true
timezone = "Asia/Shanghai"
state_dir = "~/.local/share/xmemory/collection"

[p1]
provider = "codex"
# model = "MODEL"
# effort = "high"
# prompt_file = "focus.md"
# provider_python = "/path/to/python3"

[limits]
max_calls = 1
budget = 48000
output_tokens = 12288
timeout = 120
```

```bash
./xmem collect --config config.toml --dry-run
./xmem collect --config config.toml --run
./xmem collect --config config.toml --run --recheck
```

可由 cron、launchd 或其他程序调用第二条命令，使用程序与配置的绝对路径，确保环境变量可用。无需常驻进程、Skill 或对话宿主。建议每天按进度运行一次，每周执行第三条命令核对旧内容。首次导入量大时，先选择日期或小范围。调用限额是每轮总数，达到上限后下轮继续。

- `collect` 未指定配置时读取已有的 `~/.config/xmemory/config.toml`。`p1` 只读显式给出的 `--config`。两个入口都可使用相同结构的 `.json` 文件。相对路径以配置所在目录为准。
- 也可在 `[collection]` 里设置 `run = true`，以便仅用 `collect` 或 `collect --config FILE` 执行。调整范围或重试时显式给出 `--run`。`--dry-run` 始终优先，预览不写入进度或候选。
- `--client` 可重复，指定后只处理这些客户端，省略配置中的补充会话和整合记忆。Codex、Claude、ZCode、QoderCN、WorkBuddy 默认查原生记忆。Antigravity 默认查会话。`--input` 默认按独立会话读取，原生记忆导出需加 `--kind memory`。
- 原始会话范围用 `--kind sessions` 或 `session_clients` 选择。默认读取问答。仅在已获准处理相应内容时指定 `--context evidence`、`--include-subagents` 或 `--with-state`。Antigravity 只查文件时请用 `--session-root` 指定原件，整库排除子会话需要索引。`--exclude-session ID` 可重复。Codex 汇总用 `--kind overview`，已保存的屏幕活动摘要仅在显式指定 `--kind activity` 时读取。

## 模型与提示词

会话提取选择一种方式。预览不验证远端可用性。执行会把所选问答发送给对应程序或模型，可能计费。

- `--runner PROGRAM` 直接使用自己的程序，无需 Codex 或 SDK。
- `--provider codex` 从 `$CODEX_HOME/config.toml` 或 `~/.codex/config.toml` 读取顶层自定义渠道、模型、推理强度和协议。可单独覆盖 `--model`、`--effort` 或 `--api`。认证沿用渠道的 `env_key` 或已有 bearer 配置。交互登录、命名 profile 和额外请求头请用独立程序。
- `--provider openai-compatible --model MODEL --api chat` 使用环境变量 `XMEMORY_BASE_URL` 与 `XMEMORY_API_KEY`，不读取 Codex 配置。支持 `responses` 和 `chat`，默认 `responses`。推理强度未设置时省略。渠道需要 HTTPS 或本机回环 HTTP。

后两种方式使用装有官方 OpenAI SDK 的 Python 3.11+，可用 `--provider-python` 指定。模型选项的优先顺序为命令行、`XMEMORY_PROVIDER` / `XMEMORY_MODEL` / `XMEMORY_EFFORT` / `XMEMORY_API`、配置文件、所选渠道默认值。`--prompt-file` 用 UTF-8 文本自定义提取重点，保留引用和输出要求。凭据留在原配置或环境变量里。内置适配器仅调用一次，关闭自动重试，不挂工具。

## 时间和重跑

| 用法 | 选取范围 |
|---|---|
| 默认 | 对照进度查新来源和有活动的会话，能补到较晚出现的旧消息 |
| `--yesterday`、`--last-week` | 上一自然日、上一自然周，周一零点起算 |
| `--days 7` | 截至本次启动时刻的最近 168 小时 |
| `--since 2026-10-01 --until 2026-10-08` | 含起点，排除终点，仅适用于 `collect` 的区间约定 |
| `--recheck` | 重读活动信号未变的会话，可发现文件长度和修改时间都未改变的编辑 |

当地日期默认用本机时区，`--timezone` 可指定 IANA 时区或 `+08:00` 等固定偏移。消息按发言时间选择。原生材料按来源更新时间或文件修改时间选择，清单记录 `time_basis`。没有可核对时间的材料在限定日期时报告 `unknown_time`。仅选昨天可能漏掉对旧消息的修改，建议日常任务沿用无日期的增量模式。文件时间只用于发现变化，正文和分段指纹用于判重。补跑相同日期也会跳过已完成的分段。换模型和提示词不会强制重提旧材料，需重新评测时另选 `--state-dir`。

升级 Claude Code 读取器后，建议先按原范围运行 `collect --dry-run`。读取代码变化或旧进度缺少读取器指纹时，程序会重新点读所选的本地 Claude Code 会话，沿用已有片段进度。例如旧版漏掉执行中的用户插话“先别发”，本轮只需补提这条。仍可用 `--recheck` 主动复查。

接续旧进度时，请先用配套的 Client Readers 0.11.0 核对插话。确认范围和用量后，执行 `--run` 才会保存原消息与插话记录的对应关系。以后只读到普通副本时，编号、位置、时间和正文都能对应的片段可复用。若旧进度只记了插话的投递编号，首次接续就只用旧读取器，可能无法识别副本或匹配中断的批次。此时应换回能读到插话的版本核对，不能仅凭同文认定是同一条输入。

## 批量会话读取

从一份 JSONL 读取多个会话时，配套的 Client Readers 先扫描文件，再按行首位置读取所选会话。位置表只在本轮有效。文件被修改或替换时，受影响的点读会报告 `source_changed_during_read`，请等文件稳定后重新运行。已成功保存的批次仍按进度跳过。

同一客户端的一轮会话采集共用一个隔离读取进程。每个会话分别检查范围、作者和敏感信息，数据库按请求结束读事务。指定不支持批量读取的旧版兼容脚本时，仍逐次调用。读取进程超时或异常退出时请先查看已完成的批次，再重新预览。

## 结果在哪里

默认私有目录为 `~/.local/share/xmemory/collection/`，可用 `--state-dir` 调整。不同设备和评测使用独立目录，勿放入共享库或公开仓库。

```text
reports/latest.json              最近一次执行的统计和覆盖缺口
state/<scope>.json               按来源范围记录已处理片段和中断项
candidates/<UTC 日期>/*.jsonl    每批一份复核清单或一段已校验的会话候选
```

标准输出为 `xmemory/collect-v1`。退出码 `0` 表示预览或执行完成，`2` 表示参数、配置、锁或存储失败，`3` 表示部分完成。检查 `dry_run`、`errors`、`scopes`、`planned_calls` 和 `model_calls`。

- 快速索引仅提供活动线索时保留 `scan_complete=false` 和 `activity_index_only=true`。`projection_only` 表示问答索引不能核实完整内容，单独可核的 transcript 仍会处理。`missing` 表示旧来源这次未见，保留旧进度。
- `call_limit` 可按原命令继续。`deferred` 统计用尽额度后暂未点读的会话，实际所需调用数以预览为准。调用失败或中断时先查服务端回执，确认可再次调用后用 `--run --retry-failed`。已经落盘的成功批次可直接恢复。对同一目录的重叠写入会返回 `collection_busy`。

每份 `xmemory/intake-v1` 回执保留采集时间、来源范围和批次。原生记忆在 `changes[].sources` 中保留定位和修订，后续用 `reuse` 按线程、文件或引用点读。会话在 `candidates` 中保留校验后的引文、作者、时间和位置。空候选也有回执。后续整合时再核对更正、遗漏、跨来源重复和适用范围，由写入者决定如何更新三层 Markdown。采集进度只表示材料已处理到候选阶段。
