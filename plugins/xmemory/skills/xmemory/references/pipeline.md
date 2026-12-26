# 从来源到共享记忆

这里沿用 1.18.0 的两步分工。P1 从会话提取候选，P2 由一个 Agent 归纳并按授权写入正式库。要从多端历史直接生成独立加工库，见 [`build` 的三道流程](build.md)。其中 P2 只写主题笔记，P3 更新项目章节和入口。

先确认允许的客户端、主题、时间、工作区和排除项。原生记忆直接交给整合 Agent。仅在用户选择会话或允许用会话补证时才做 P1。当前对话的明确要求走 [xmemory-note](../../xmemory-note/SKILL.md)。

## 选择入口

直接接脚本时用 [p1 或 collect](collection.md)。`p1` 只处理指定会话，`collect` 按私有进度采集多端变化，可由外部程序定时触发。两者共用下文的分段与引用校验规则。

[CLI](../scripts/xmemory.py) 用 Python 3.9+ 运行。在下面的示例中，把 `$xm` 换成本技能包内 `xmemory/scripts/xmemory.py` 的实际路径。CLI 通过同组技能或完整市场包的 Client Readers 0.10.0 取材。在 Codex 同一 xmemory-marketplace 缓存里自动定位配套版本。其他独立安装布局传 `--reader /absolute/path/read-<client>/scripts/read.py`。不借用其他客户端的读取器。只检查共享库用 [status](status.md)。

- **比较**。补充上次以来的变化时，先用 [changes](changes.md) 找到需要复核的来源。只有活动线索时先确认提问和回复。
- **复用**。没有选定原件时仅盘点，选定后得到预检后的材料。限定文件加 `--source file`，限定 SQLite 加 `--source sqlite`。已知 SQL 引用用 `--ref`，已知 Markdown 用 `--path`。Codex 可用 `--thread` 核同一线程的两版内容，单独选版用 `--version v2`。只有明确允许查询线程索引时才加 `--with-state`。
- **整合记忆与活动线索**。见[全局材料的范围与维护标记](changes.md#多组点读与维护来源)。同一文件有多处变化时，重复使用 `--from-change` 批量点读。
- **提取**。一个会话用 `extract --session`。先按[来源规则](sources.md)用对应 Reader 列候选，多份同 ID 原件通过完整引用或 `--session-root` 指定。会话可按 `--since`、`--until` 和 `--project` 限定。独立来源用 `--input`，只接受 Reader 约定的 JSONL 或 SQLite。仅允许原生记忆时不能使用 extract。
- **排除**。先读入口中的整理约束。已知维护或排除线程用 `--exclude-session ID`，可重复。已知禁用或污染的会话跳过。脚本也排除环境提供的当前 Codex 线程。项目或来源身份未知时保留缺口，不根据工作区名称猜测。汇总文件可能混有维护转述，整合时人工剔除。

```bash
python3 -B "$xm" reuse --client codex
python3 -B "$xm" reuse --client codex --thread THREAD_ID --source both
python3 -B "$xm" reuse --client claude --path FILE
python3 -B "$xm" extract --client antigravity --session ID --dry-run
python3 -B "$xm" extract --client antigravity --session ID --source sqlite --dry-run
python3 -B "$xm" extract --client antigravity --session ID --mode agent
```

`extract --dry-run` 仍会读取并预检选定材料，返回范围、分段数和预计命令调用次数，不输出正文也不发起模型调用。不要用空页或缺少某一侧作为遗忘依据。检查 `coverage`、`warnings` 和 `next_part`。指定 `--part N --revision VALUE` 续取，VALUE 取上次的 `source_revision`。材料变化后重新定位。`extract` 自身不落盘保存原文、指纹或候选。`collect` 和 `build` 另有各自的私有目录和进度。

## P1 单会话提取

默认只取用户与 AI 的正文。可识别的手动命令、进度、工具收发、系统注入和隐藏推理不进入提取请求。缺少阶段标记的 AI 文本可能含进度，伴随工具的文字带 `with_tool_call`。长转贴中识别出宿主指令或大量逐行引述时标 `embedded_history`，自动路径以 `mixed_context` 交给 Agent，单次程序停止。按用户原话的边界复核，避免把嵌入的其他会话当成本轮指示。转贴、被引用对话、旧记忆及附件描述均不能自动视作用户决定。只允许查正文时把没有依据的执行结果留为待核。

需要判断实际执行结果，且范围允许检查工具结果时，加 `--context evidence`。Reader 先预检，选择短测试摘要、部分错误和结构化回执，标明来源与偏移。检查 `coverage.receipts`。测试运行次数不能证明通过，状态字段也可能来自示例，按任务与后续结果核实。普通检索内容、工具参数和隐藏推理不送模型。兼容渠道正文里成对的思考标签会被剔除，边界残缺时跳过该消息并交回 Agent。遇到隐私预检失败时停止，不能绕过 Reader。

agy 的文件和逐会话 SQLite 可互补。出现封装不完整或缺少早期问答时，按授权单独核另一侧。独立库的 `step_dialogue` 提供可见问答，`tool_link_unknown` 表示原先是否伴随工具调用无法确认。总索引的 `indexed_dialogue` 只有部分问答，交给 Agent 核对。分支可能沿用其他会话的历史，合并时对照时间、角色和正文，不能把转贴或沿用的前文算成新的反馈。

| 方式 | 何时使用 |
|---|---|
| `--mode auto` | 无独立程序时交给当前 Agent。明确选择程序且来源检查通过、调用次数在预算内时执行单次请求。材料有缺口或超过调用上限则交给 Agent |
| `--mode agent` | 只返回本段的 `request` 和本地 `references`，由当前 Agent 判断，必要时按范围定向查证。不会自动启动新进程执行模型或创建对话 |
| `--mode single` | 每个选定分段单独调用一次指定的提取程序。缺程序、来源有缺口或超过次数预算时报错。调用失败或输出不合法后不自动重发 |

长会话先按 Reader 窗口，再按模型请求分段。预检后超过 8 MiB，从 `--window 1 --dry-run` 开始。每窗按 `--part N --revision VALUE` 续取，读完本窗再用返回的 `next_window` 和同一修订号继续。检查每个窗口的末段与最后窗口，不能只读第一段。每次都会核对所选原件。原件或切分变化时重新预览。

同一窗内尽量整轮分段。必要时拆分长消息，保留位置。后续段可带少量前文 `continuity`，仅帮助理解，不可引用。P2 按窗口、分段、原文顺序核实前后冲突和更正。模型输入 `--budget` 默认 48000 个 UTF-8 字节。`--output-tokens` 默认 12288，包括渠道计入输出的推理。若已知上下文上限，传 `--context-tokens`，先扣输出与 1024 个封装预留，再按每个输入字节预留一个 token 收紧预算。确切用量以渠道回执为准。

默认每条命令最多调用一次。按已有授权调整 `--max-calls N`。模型没有返回可用正文时，核对 `finish_reason` 与 `failed_usage`（渠道提供时）。输出触顶时缩小本段，或在窗口允许时提高输出预算，亦可由 Agent 直接核原文。只保留计数和允许的状态，不采集推理内容。

### 单次程序与渠道

`--runner EXECUTABLE` 可指定可信程序，重复 `--runner-arg=值` 传参数。命令行不传会话或密钥。程序从标准输入读一个 UTF-8 JSON 请求，向标准输出写一个 JSON 对象。一次调用计的是一次启动，第三方程序内部网络请求、日志、工具权限和数据去向由其实现决定。

完整包与 XMemory 独立包的 `tools/xmemory_openai.py` 是可选适配器，需要单独可用的 Python 3.11+ 与官方 OpenAI Python SDK。只使用用户授权的渠道，禁止自动改道和重试。随包解压时可自动定位，宿主仅安装插件时用 `--provider-script` 指定该文件。默认选择当前解释器，可显式用 `--provider-python`。配置和 SDK 不满足时保留 Agent 路径，不代装依赖或修改配置。

```bash
python3 -B "$xm" extract --client antigravity --session ID --mode single --provider codex --api responses --model MODEL --effort high --dry-run
```

`--api chat` 使用 Chat Completions。去掉预览参数才会向所选供应商发送预检后正文，可能计费。模型只收到正文、角色、片段编号、提取指令及必要的结构标记。文件定位信息留在本机，正文仍可能包含私有信息。开关、模型、推理强度、可用额度和数据范围须符合本次授权。请求不带工具，关闭 SDK 自动重试，要求服务端不保存响应。服务商侧实际保存和计费以该服务商为准。

`--provider codex` 读取 `CODEX_HOME/config.toml` 或默认的 `~/.codex/config.toml`，使用顶层 `model_provider` 指向的自定义渠道。省略模型、强度或协议时从该配置补齐，认证使用 `env_key` 或已有的 `experimental_bearer_token`。`--provider openai-compatible` 另用 `XMEMORY_BASE_URL` 和 `XMEMORY_API_KEY`。两者支持 HTTPS 或本机回环 HTTP。需要额外头、查询参数、交互登录、命名配置或宿主临时覆盖时，请用已确认的 `--runner` 或让 Agent 提取。用适配器的 `--check` 配合相同的渠道、协议、模型和强度可在不请求模型时检查本机配置和 SDK。

`--prompt-file` 可替换提取重点，输出结构、作者类别和引文要求保持不变。调整提示词后重新预览，沿用新修订号。

先拿一个短任务核实输入范围、实际时长和输出用量，再决定长任务的分段。高推理模式可能主要消耗推理额度。若渠道允许，可组合 `--context-tokens 131072 --budget 48000 --output-tokens 32768 --timeout 600`。超限后由使用者在该渠道支持的范围内重选预算，脚本不会自动调高预算或重发。

检查 `usage` 中的模型标识是否吻合。若 `counter_warning` 提示推理计数高于输出计数，保留原始计数，不做相减或费用推断。标识不一致时核实渠道别名和实际路由。超时、未完成或未返回正文都不能当成“没有值得记忆的内容”。改用 Agent 核对同一段可保留原预算和修订号。调整预算后重新预览分段，旧编号可能已经改变。

### 两种执行方式的共同约定

每段按独立任务和证据密度选择，跳过相同结论的复述。可选 `claim` 用一行概括结论和适用条件，最多 180 字，不含链接。可选 `related_refs` 至多指明本段六个辅助引用，结果中 `evidence` 给出可回查的材料。概括须回到原话复核。概括超长、带控制符或含受限内容时，丢弃概括，保留校验通过的引文并标记 `claim_omitted`。作者、编号或引文校验失败时整段退回。复制本段 `request.answer_template.basis`，逐条选择已给出的 `ref` 和 `kind`。可选 `quote` 必须为该片段的连续原文。省略时 CLI 从预检后正文取回对应片段。没有长期价值时 `items` 为空。校验后按原件里的消息顺序和字符偏移输出。同一会话分次执行时按 `part` 归并，不按模型返回顺序或调用结束时间判断新旧。

```json
{"basis":"本段的校验值","items":[{"kind":"intent","ref":"m1"},{"kind":"proposal","ref":"m2"},{"kind":"correction","ref":"m3"}]}
```

- 用户可支撑 requirement、decision、correction、intent、preference，AI 可支撑 proposal、report。双方都可以提供 method、reason、condition、unresolved。工具只允许 observation。角色和原文校验不判断陈述真伪。
- 用 Agent 时按同一规则选取。需要机械核对时以同样范围、预算和分段运行 `--mode agent --answer-stdin`，从标准输入给出候选 JSON。检查 `candidates` 中的作者、记录位置、时间、偏移和引文。不要把自动输出整批贴进正式库。
- 本机的 `references` 和 `candidates` 可能带 `review_flags`。原消息有转贴线索时标 `possible_quote`，以问号结尾的用户消息标 `question`，长消息被拆开时每片标 `fragment`。回到相应消息确认发言人和上下文，再决定是否采用。“继续”“帮我修好”等简答标记 `short_follow_up`。请求带 `follow_up`，扩写的概括舍弃并标 `needs_context`。回查相邻提案及后续更正，简答不能独自证明授权了更大范围。提示可能遗漏或误判。
- 核对 `review` 中各角色的片段数、直接采用和仅作辅助的引用数。`check_user_context` 表示本段有用户输入却只有其他作者的候选，先回查用户原话。跨段时再看前后轮。不要按模型候选数量给知识打分。
- 如果后续某段失败，保留已核对的 `partial_candidates`，按 `failed_part` 和修订标识处理缺口。不从错误正文、模型猜测或被拒材料补齐。

## P2 单写者整合

合并复用材料和 P1 候选。按原始任务去重，保留不同版本独有的依据。按时间和适用范围处理明确更正。AI 自述完成只作为报告，实际结果须有证据。若允许核查且有必要，定向读取对应工具返回。没有足够依据则明确未知。

由一个 Agent 按[分层整理](format.md#分层整理)维护主题笔记、主记忆和入口。先在主题内合并，再判断是否有足够依据把共性提炼为偏好。入口增长先查重复导航，历史细节可移到笔记，适用条件和例外仍随结论保留。中断、更正、遗忘按[维护规则](maintenance.md)处理。回读时暂不查客户端原件，能直接说明下一次怎么做、为什么、有什么例外才算形成了知识。没有新增价值就不改写。

### 另开 Agent 整合

用户需要在新会话整理时，指定本机工作区、唯一可写的共享根、只读候选与证据位置、允许范围、排除项和未决冲突。先核对工作区与实际加载的技能。别把原件、凭据和长日志贴进任务描述。复核者可并行准备分主题建议，正式库只有一个写者。写前重读目标并检查是否被他人修改。按主题维护笔记、主记忆和入口，避免把本次资料清单铺进入口。交付时单列可以从哪篇笔记查到哪些来源、哪些只是同一工作、哪些没有采纳以及原因。再用一个未带原材料的上下文回读共享库。
