# XMemory 1.19.0 安装说明

XMemory 1.19.0 包含三个记忆技能，随附 Client Readers 0.11.0。单独安装读取器的用户可直接更新所用客户端的技能目录。[下载分发包](https://github.com/BlueSkyXN/XMemory/releases)

| 包 | 内容 |
|---|---|
| XMemory-1.19.0.zip | 三端市场、XMemory 与 Client Readers 插件及说明 |
| XMemory-1.19.0-skills.zip | 三个技能入口、共享资源目录、CLI、可选供应商适配器与许可证 |
| ClientReaders-0.11.0-skills.zip | 可按客户端选择的六个读取技能 |

按同名 `.zip.sha256` 核对归档；包内的 SHA256SUMS 用于核对文件。

从 1.18.0 升级可沿用原有三层 Markdown、`p1` 和 `collect` 配置及采集进度。需要读取会话或原生记忆时，请同时更新对应的 Client Readers 至 0.11.0。独立安装时完整更新三个入口和共享资源，确认 `skills/xmemory/scripts/` 包含 `pipeline.py` 和 `gather.py`。

要预览独立提取或增量采集，在 XMemory 的 `skills/` 目录运行 `python3 -B xmemory/scripts/xmemory.py p1 --help` 或 `python3 -B xmemory/scripts/xmemory.py collect --help`。用法见 `xmemory/references/collection.md`。完整市场包按相对位置找到配套读取器；独立安装可用 `--reader` 指向对应的 `read-<client>/scripts/read.py`。可移动的 `xmem` 目录由源码中的 `tools/build_standalone.py` 单独构建。

从 1.19.0 起，可在同一目录运行 `python3 -B xmemory/scripts/xmemory.py build --help`，查看怎样批量生成独立加工库。`build` 直接从客户端取材，原有 `collect` 候选仍按原流程整理。限定范围、预估调用量和恢复中断见 `xmemory/references/build.md`。默认只预览，`--run` 会写独立目录，未加 `--no-model` 时可能向模型发送材料并计费。

`build` 自动发现读取器，不接受 `--reader`。若返回 `reader_unavailable`，请核对配套插件版本。独立安装时把所需的 `read-*` 目录与 `xmemory/` 放在同一技能目录下。只装了部分读取器时，用 `--client` 指定要读取的客户端，可重复指定。

原有默认范围的增量清单可以继续比较。需要核对 Codex 整合记忆时，为 `changes --client codex --kind overview` 单独建立基线。只有明确选择屏幕活动摘要时才使用 `--kind activity`。检查共享库时，`read --section "主题" --find "关键词" --include-notes` 可定位直接关联的笔记。

换机时，若目标为空，可以复制整份 `~/.agents/memory/`。两边都有记忆时，把另一份库放在单独目录，告诉 Agent “只比较两份 XMemory 的差异”或“把指定项目的新决定合入当前库”。客户端数据库、会话和采集清单留在各自设备上。

读取器使用 Python 3.9+。单篇原生记忆仍限 8 MiB。使用对应技能的 `scripts/read.py memory check --source both --summary` 查看来源范围。Codex 可单独指定 `--version v2`。核查不修改客户端配置，不启动迁移。

从 XMemory 1.8.3 升级时，如果使用了 Client Readers，请同时更新读取器。1.8.3 随附的读取器查询 SQLite 时会复制主库和日志，0.4.0 起改为原地只读查询。

完整市场包：Codex、Claude Code 将解压根作为市场来源；ZCode 使用其下的 plugins/。市场名 xmemory-marketplace，插件 ID xmemory@xmemory-marketplace，读取器独立安装。采用宿主当前支持的市场添加、安装或更新流程。

独立技能包：将 skills/ 下三个 xmemory-动作 入口目录与 xmemory/ 共享资源目录一起放入宿主技能目录，保留相对位置。xmemory/ 没有 SKILL.md，不是第四个技能。

跨批次核对时可用 `changes --client codex --summary` 检查来源范围。需要对照上一轮时保留同范围完整 JSON，再用 `--baseline FILE`。诊断清单放在共享记忆目录之外，按本机私有材料保管。默认不会保存处理状态。

更新旧安装后，在新对话确认只启用 xmemory-update、xmemory-recall、xmemory-note 三个 XMemory 入口；由客户端管理旧插件或旧独立技能，不直接改缓存登记。

正式记忆固定为用户 home 下的 `.agents/memory/`。本库日常读写只需宿主文件工具。旧试验内容不自动迁移或覆盖，启用前明确旧文件的处置。

读取告知模板位于 skills/xmemory/templates/agents-notice.md。将其合并到用户选择的宿主指令入口后，实际检查一个依赖历史的新任务能否读取相关记忆。外部定时和后台触发由宿主安排。

## 可选单次调用

核心技能与 CLI 不依赖模型 SDK。完整包和 XMemory 独立包的 `tools/xmemory_openai.py` 是可选工具，运行它需要 Python 3.11+ 和已有的官方 OpenAI Python SDK。它使用 `CODEX_HOME` 或用户的 `.codex` 中 `config.toml` 指定的自定义 `model_provider`，读取该项的 `base_url` 以及 `env_key` 对应的环境变量或现有 `experimental_bearer_token`。不使用个人登录令牌，不自动切换渠道。仅支持 HTTPS 或回环地址上的 HTTP。需要额外请求头、查询参数或其他认证方式时请用自有命令或 Agent。

先用装有 SDK 的解释器检查本地配置，下面的命令不发起网络请求。将 MODEL 换成已选择的真实模型标识。

```bash
python3 -I -B tools/xmemory_openai.py --check --api responses --model MODEL --effort high
```

在完整包中可运行 `python3 -B plugins/xmemory/skills/xmemory/scripts/xmemory.py extract --help`。单独安装时保留本包的工具文件，通过 `--provider-script` 选择它。按技能共享目录下的 `references/pipeline.md` 预览来源与预计命令次数。明确同意向该渠道发送选定材料并承担费用后再执行。

可选只读检查：

```bash
python3 -B /absolute/path/to/skills/xmemory/scripts/xmemory.py status
python3 -B /absolute/path/to/skills/xmemory/scripts/xmemory.py status --portable --summary
python3 -B /absolute/path/to/skills/xmemory/scripts/xmemory.py status --layers --summary
python3 -B /absolute/path/to/skills/xmemory/scripts/xmemory.py read --compact
python3 -B /absolute/path/to/skills/xmemory/scripts/xmemory.py read --outline
```

先读入口中的更正和约束，再用 `read --section "标题"` 读取对应章节。出现同名标题时按父标题和行号选择。若 `next_offset` 非空，使用原命令加 `--offset <next_offset> --revision <source_revision>` 续读。详见技能包内的 `skills/xmemory/references/status.md`。

完整包内查看 plugins/xmemory/docs/install.md 与 usage.md；仓库资料见 https://github.com/BlueSkyXN/XMemory 。
