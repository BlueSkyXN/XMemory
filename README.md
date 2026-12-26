# XMemory

XMemory 是由 Agent 执行的跨客户端长期记忆扩展层。优先从选定的原生记忆中抽取决定、依据和例外，换一个客户端也能直接接续。可通过 Client Readers 对照 SQLite 和文件，按同一线程合并 Codex V1、V2 的材料，保留各版独有的条件。也支持指定的会话、文件和明确反馈。本分支版本为 **1.18.0**；下载见 [Releases](https://github.com/BlueSkyXN/XMemory/releases)，验证范围见 [验证记录](docs/validation.md)。

正式记忆固定在用户 home 下的 `~/.agents/memory/`。内容全部是 Markdown，基本使用不要求 Python、数据库或后台服务。

| Skill | 用途 |
|---|---|
| [xmemory-update](plugins/xmemory/skills/xmemory-update/SKILL.md) | 从指定来源采集并整理记忆，也可只整理已有内容 |
| [xmemory-recall](plugins/xmemory/skills/xmemory-recall/SKILL.md) | 只读查阅偏好、决定、项目背景与经验 |
| [xmemory-note](plugins/xmemory/skills/xmemory-note/SKILL.md) | 记录当前对话的明确要求、结论或更正 |

采集和整合是 update 内部可分别执行的步骤。用户只需说明来源、项目或主题及所需时间范围，例如“整理 ZCode 上周关于这个项目的对话”。维护对话不自动回流成为来源。

## 保存的内容

```text
~/.agents/memory/
├── memory_summary.md                 少量要点与阅读导航
├── MEMORY.md                         当前有效知识与必要条件
└── notes/YYYY-MM/
    └── YYYY-MM-DD-项目或范围-主题.md   有用工作、变化与反馈
```

有价值才记，同源合并，无变化允许不写。普通读取从入口进入相关主记忆，必要时再展开笔记和原件。明确更正当轮应用；中断时入口留下短待处理提示。完整职责见 [内容约定](plugins/xmemory/skills/xmemory/references/format.md)。

## 记忆增长后怎么读

保留完整 Markdown，按标题取所需章节。入口达到 10,000 字节时只提示复查。需要精简阅读时，可用[只读命令](plugins/xmemory/skills/xmemory/references/status.md#按标题读取)折叠重复的笔记路径，保留查找提示、更正和约束。

```bash
xm=plugins/xmemory/skills/xmemory/scripts/xmemory.py
python3 -B "$xm" status --layers --summary
python3 -B "$xm" read --compact
python3 -B "$xm" read --section "Maple 北港日报"
```

回顾过去的设想和决定时，先利用宿主原生记忆，再查共享库对应主题，合并各自独有的条件。用户限定来源时遵守范围。主记忆里只有概括时，可用 `read --section "Maple 维护" --find "默认镜像" --include-notes` 只查这节和直接关联笔记的命中位置。

不确定标题时用 `read --outline`。结果较长时按 `next_offset` 和 `source_revision` 续读。所有视图都从原文件生成，返回文本的长度限制不改变存储内容。

## 准备跨端初始化

六个读取技能可选择文件或 SQLite，也可核对同一客户端的两种来源。Codex 同时覆盖 V1 与 V2。先做[只读核查](plugins/client-readers/README.md#核对文件和数据库)，再按主题提炼。只保留了文件、数据库或其中一个版本时，继续使用可确认的材料并列出缺口。正式记忆仍是三层 Markdown。

## 开始使用

按 [安装说明](docs/release-install.md)安装三个入口及共享资源，选择宿主支持的用户指令入口加入最小读取告知。然后在新对话中尝试：

- “整理这些选定材料，写入 XMemory。”
- “继续这个项目，先查过去的约定与未完成事项。”
- “记住：这个要求只适用于当前项目。”

查阅共享库和即时更正只需宿主文件工具。从客户端读取新的原生记忆正文时，请使用对应的 [Client Readers 0.10.0](plugins/client-readers/README.md) 和 Python 3.9+。按[抽取与防回流](plugins/xmemory/skills/xmemory/references/initialization.md)完成一个主题后回读。

## 独立脚本和定时采集

只需脚本时，从源码构建一个可移动的目录，内含六端读取器。无需安装 Skill 或启动 Codex。构建后可以分别预览一次输入和一次增量任务。

```bash
python3 -B tools/build_standalone.py --output dist/xmem-cli
dist/xmem-cli/xmem p1 --input selected.jsonl --dry-run
dist/xmem-cli/xmem collect --client codex --client claude --dry-run
```

将 `collect --config FILE --run` 交给外部定时器。日常按进度补新材料，每周可加 `--recheck` 查旧编辑。原生记忆只登记变化，选定的会话按段提取。结果进入私有候选目录，正式 Markdown 另行整合。时间范围、模型默认值、自定义程序和失败恢复见[脚本采集说明](plugins/xmemory/skills/xmemory/references/collection.md)。

一轮采集中的同一客户端会话共用一个临时读取进程。读取多个会话的 JSONL 时，程序在内存里按会话记录行首位置，按需回读原件。退出后释放进程和位置表，无需运行后台服务。

## 用三道流水线批量加工

积累了大量历史会话时，用 `build` 从 Codex、Claude Code、ZCode 和 Antigravity CLI 的对话与原生记忆生成一套分层记忆库。只用标准库，默认写到独立目录，正式库不受影响。

| 道 | 做什么 | 落库位置 |
|---|---|---|
| P1 | 采集、清洗、去重。短会话直接交给 P2，长会话可分段提取和续跑 | `sources/` |
| P2 | 分开引用原生摘要和对话原件，按项目和主题归纳决定、更正与依据 | `notes/` |
| P3 | 对照已有章节更新当前知识，保留人工内容，刷新总摘要和索引 | `MEMORY.md`、`memory_summary.md` |

```bash
xm=plugins/xmemory/skills/xmemory/scripts/xmemory.py
python3 -B "$xm" build --project cedar --since 2026-12-01                   # 只读预览
python3 -B "$xm" build --project cedar --since 2026-12-01 --no-model --run  # 只采集
python3 -B "$xm" build --project cedar --since 2026-12-01 --run             # 用选定模型加工
```

默认预览不写库。只需要对话时加 `--sessions-only`，排除原生记忆和已有摘要缓存。用模型运行前先确认材料范围和渠道，选中的内容可能发往外部并产生费用。模型可以是兼容接口或 `agy`、`claude` 的非交互模式。遇到调用上限可按原参数续跑。详见[运行与恢复](plugins/xmemory/skills/xmemory/references/build.md)、[分层设计](docs/pipeline-design.md)和[跨轮评测](evals/three-stage/README.md)。

## CLI 和 Skill 怎么配合

三个 Skill 负责理解意图、提炼和维护。CLI 在本地预检材料，核实作者、范围和引文。只读盘点、复用原生记忆、预览一条会话可分别执行以下命令。

```bash
xm=plugins/xmemory/skills/xmemory/scripts/xmemory.py
python3 -B "$xm" status --json --summary
python3 -B "$xm" changes --client codex --source both --summary
python3 -B "$xm" reuse --client codex --source both
python3 -B "$xm" extract --client antigravity --session ID --dry-run
```

日常维护正式库时，已有原生记忆直接复用。需要从 Session 提取时，可交给当前 Agent 或明确选用的单次模型程序，由一个 Agent 整合三层 Markdown。默认不调用外部模型。可选 SDK 适配器支持 Codex 当前自定义渠道或独立配置的兼容渠道，能选择 Responses 或 Chat Completions。详见[提取流程与命令](plugins/xmemory/skills/xmemory/references/pipeline.md)。

需要补充上次以来的材料时，用 [changes](plugins/xmemory/skills/xmemory/references/changes.md) 对照两轮私有清单。它会区分正文更新、新增版本、副本移动和来源缺口。原生摘要减少时保留共享库已有的决定与例外。会话清单只提示哪里可能有新问答。

核对 Codex 整合记忆时，另用 `changes --client codex --kind overview`。它能发现仅出现在主记忆中的进展，按变化的任务组点读。明确选定已保存的屏幕活动摘要时用 `--kind activity`。两种清单都只提供复核线索。宿主可按[单轮维护模板](plugins/xmemory/skills/xmemory/templates/maintenance-cycle.md)重复检查。

## 换电脑

新设备没有记忆时，复制整个 `~/.agents/memory/` 即可查阅。两边都有内容时，把旧库放在单独目录，告诉 Agent “把这份 XMemory 里的项目决定合入当前库，旧库只读”。也可以[只比较差异](plugins/xmemory/docs/usage.md#换机和合并)。客户端数据库、会话和采集清单留在各自设备上。

普通目录检查需要 Python 3.9+ 标准库，默认输出只读 Markdown 报告。

```bash
python3 -B plugins/xmemory/skills/xmemory/scripts/xmemory.py status
# 换机前额外检查设备路径、链接拼写和文件名兼容性
python3 -B plugins/xmemory/skills/xmemory/scripts/xmemory.py status --portable --summary
```

固定根中的旧试验内容不自动迁移或覆盖；使用 1.8 前先明确既有文件的处置。多客户端顺序共用同一目录，本版不协调并发写入。

## 开发

[开发指南](docs/development.md) · [使用指南](plugins/xmemory/docs/usage.md) · [1.9 来源读取方案](docs/v1.9/README.md) · [历史文档导航](docs/README.md)

开发工具使用 Python 3.11+，客户端运行的可选脚本兼容 Python 3.9+。

```bash
python3 -B tools/check_package.py
python3 -B tools/build_client_readers.py --check
python3 -B -m unittest discover -s tests -v
python3 -B tools/build_release.py --output dist/new-build
```

本地构建只生成归档。PR 和主分支由 [Validate](.github/workflows/validate.yml) 自动验证。维护者从 [Release](https://github.com/BlueSkyXN/XMemory/actions/workflows/release.yml) 手动发起演练或正式发布，详见[发布与重试](docs/development.md#发布与重试)。

许可证：[GNU GPL v3](LICENSE)。
