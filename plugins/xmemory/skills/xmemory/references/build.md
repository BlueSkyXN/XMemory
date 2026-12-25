# 用三道流水线生成分层记忆库

`build` 把各端的对话和原生记忆逐道加工，每一道都落到同一个库里，可以单独运行、检查和重做。支持 Codex、Claude Code、ZCode 和 Antigravity CLI。需要 Python 3.9+ 标准库，读取 TOML 配置需要 3.11+。

| 道 | 回答的问题 | 谁来做 | 落库位置 |
|---|---|---|---|
| P1 | 发生了什么 | 程序采集和清洗，每条会话至多一次模型提取 | `sources/` |
| P2 | 哪些值得长期记住 | 模型跨会话按主题归纳 | `notes/` |
| P3 | 怎样改变已有认知 | 模型对照已有章节合并、替换、归档 | `MEMORY.md`、`memory_summary.md` |

## 运行

以下命令在 `skills/` 目录执行。独立目录里把 `python3 -B xmemory/scripts/xmemory.py` 换成 `./xmem`。

```bash
xm="python3 -B xmemory/scripts/xmemory.py"
$xm build --since 2026-12-01                      # 预览会话数和 P1 调用次数，不写文件
$xm build --since 2026-12-01 --no-model --run     # 只采集和清洗
$xm build --since 2026-12-01 --run                # 三道依次运行
$xm build --stage p2 --stage p3 --project cedar --run
```

- 默认写到 `~/.local/share/xmemory/library`，用 `--library` 另选目录。正式库 `~/.agents/memory/` 由技能维护，这里不能作为输出目录。
- 内容没有变化的会话不会重读，也不会再调用模型。达到 `--max-calls` 或中途失败时退出码为 `3`，原样再运行一次就从未完成处继续。
- 首次使用先选一个 `--project`，看过 `notes/` 和 `MEMORY.md` 再扩大范围。

## 模型

三道共用一个执行端，任选其一。命令行参数优先于 `~/.config/xmemory/config.toml` 的 `[model]`；没有 `[model]` 时沿用 `[p1]` 的渠道和模型。

```toml
[model]
provider = "codex"     # 借用 Codex 配置里选中的渠道，直接发 HTTP 请求，不启动 Codex
model = "MODEL"
effort = "high"
# api = "responses"    # 还可选 chat、messages，默认沿用渠道设置
# output_tokens = 65536 # 含推理的输出上限，渠道不接受时调低
# agent = "agy"        # 或改用 agy、claude 的非交互模式和它们自己的模型
```

`provider = "openai-compatible"` 使用环境变量 `XMEMORY_BASE_URL` 与 `XMEMORY_API_KEY`。直连只用标准库，不需要 SDK。请求不带工具，要求服务端不保存，连接或渠道失败不自动重发，返回格式无效时再请求一次并计入调用上限。清洗后的对话会发给所选模型，可能计费。

耗时主要取决于输出长度。`--workers` 控制并发，`--budget` 控制每次请求的材料大小。

## 库的结构

```text
library/
├── memory_summary.md                 总摘要、通用习惯和索引，召回从这里开始
├── MEMORY.md                         每个项目一节，写当前有效的结论，编号链接到笔记
├── notes/YYYY-MM/日期-项目-主题.md     主题笔记，文末列出来源会话
└── sources/
    ├── manifest.json                 来源清单和各道处理进度
    ├── sessions/<客户端>/<会话>.jsonl  清洗后的对话，每行一条消息
    ├── cards/<客户端>/<会话>.jsonl     单会话提取结果
    └── native/<客户端>/<指纹>.jsonl    原生记忆正文
```

`sessions/` 每行含 `client`、`session_id`、`id`、`timestamp`、`project`、`role`、`kind`、`text`、`branch_type` 和 `source_ref`，可直接作为 Client Readers 的 `--input`。人工修改 `MEMORY.md` 的章节内容会作为下一轮的基础。保留章节前的 `<!-- project:… -->` 标记。

## P1 怎样取舍

| 内容 | 处理 |
|---|---|
| 用户的话 | 全部保留。去掉宿主注入和粘贴包装，超过 6,000 字的转贴留首尾 |
| 助手回答 | 每轮留最后一条。中间进度只计数，长代码留开头 |
| 工具调用和返回 | 不保留过程。每轮至多三条简短回执，例如测试结果 |
| 子代理 | 计入主会话的数量，不单独采集 |
| 分叉会话 | 识别开头沿用的历史，只保留新增部分并记录来源会话 |
| 同一会话的文件和数据库 | 选一份为主，有缺口时用另一份补，按角色和正文判重 |
| 原生记忆 | 按线程或事实文件保存。索引、汇总和屏幕活动摘要不采 |
| 正在进行的会话 | 最近 30 分钟有新消息的留到下一轮 |
| 流水线自己的会话 | 凭提示词开头的标记跳过 |

有缺口的会话照常保留并在清单的 `gaps` 里注明。隐私预检拦下工具返回时，改为只取问答并重新预检。整条会话被拦下时跳过，计入 `errors`。

清洗后不超过 3,000 字的会话直接进入 P2。Codex 线程已有会话级原生摘要时也不再单独提取，改为把摘要和用户原话一起交给 P2 对照。

## 出处怎样保证

- 模型只使用短编号。程序核对编号是否存在，再换成链接，查不到的编号会删除。
- “用户决定、要求、更正、偏好”必须有用户消息为证，否则降为助手建议。“实测结果”必须有回执或用户确认。
- 没有任何出处的笔记和章节不入库。疑似凭据的行会删除。
- 只有后来的材料明确否定旧结论时才标为已失效，写进“已失效”小节。

运行结果里的 `corrected`、`dropped`、`unknown_refs` 是程序更正的次数，明显升高时检查模型或提示词。
