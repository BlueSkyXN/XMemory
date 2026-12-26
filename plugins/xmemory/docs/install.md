# 安装与首次使用

XMemory 1.18.0 提供三个 Skill。基本使用需要宿主能够发现技能、读取和编辑文本文件，并定位当前用户 home。普通 Markdown 任务不需要 Python。

## 安装方式

完整市场包保留三个宿主市场：Codex、Claude Code 使用解压根，ZCode 使用其下的 `plugins/`。插件 ID 为 `xmemory@xmemory-marketplace`，可选读取器为 `client-readers@xmemory-marketplace`。按宿主当前支持的市场安装或更新流程操作。

独立技能包将 `skills/` 下四个目录一起复制到宿主支持的技能目录：三个 `xmemory-动作` 目录包含入口，`xmemory/` 只包含共享参考、模板和可选脚本。共享资源不是第四个 Skill。保留相对位置。

同一客户端选择一种安装方式，避免重复入口。更新旧安装时核对旧的八个入口已被本版三个入口替换，不直接改客户端缓存。先确认新对话能发现 xmemory-update、xmemory-recall、xmemory-note。

## 读取接入

按用户选择，将 [读取告知](../skills/xmemory/templates/agents-notice.md) 合并进宿主的用户指令入口。Skill 可发现并不意味着所有客户端已自动读取记忆；用一个需要历史的新任务检查实际调用。

正式根固定为用户 home 下的 `.agents/memory/`，与当前项目无关。Windows 同样在当前用户 home 定位此相对目录。无需根配置、来源全量清单或预先运行 status。

第一次可以说“整理这些选定材料，保存到 XMemory”。有实际内容才创建笔记、主记忆与入口。若该位置已有旧试验库，先明确旧文件的保留位置或处置，再启用新内容，不自动吸收、覆盖或迁移。

## 读取外部来源与可选检查

从客户端取原生记忆正文时，另装所需的 Client Readers 0.10.0 和 Python 3.9+。缺少兼容读取器时保留来源缺口，本库 Markdown、当前上下文和用户提供的已脱敏材料仍可用。

Python 3.9+ 可运行 [只读检查](../skills/xmemory/references/status.md)。`status` 只检查当前库。[复用与单次提取](../skills/xmemory/references/pipeline.md)默认不联网，选定外部程序或适配器后才可能向模型发送正文。定时、后台和异步发起由外部宿主安排，正式库写入按顺序执行。

## 核对批量加工入口

从插件目录运行 `python3 -B skills/xmemory/scripts/xmemory.py build --help`。若提示没有 `build`，请核对当前使用的源码或包。已发布的 1.18.0 提供 `p1` 和 `collect`，没有三道加工命令。

使用 [`build`](../skills/xmemory/references/build.md) 时，保留完整市场包的插件相对位置，或把所需的 `read-*` 目录与 `xmemory/` 放在同一个 `skills/` 下。该命令自动发现配套读取器，没有单独的 `--reader` 参数。可用 `--client` 指定已装好且允许读取的客户端。默认只预览，`--run` 会写入独立加工库，未加 `--no-model` 时还可能向所选渠道发送材料并计费。
