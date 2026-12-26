# XMemory

由 Agent 维护跨客户端长期记忆，正式内容全部为 Markdown，固定保存在用户 home 下的 `.agents/memory/`。模型和文件工具由宿主提供，本库日常读写无需 Python。

**需要批量整理旧对话时**，可用 [`build` 三道加工](skills/xmemory/references/build.md)生成独立加工库。P1 核对会话和原生记忆，P2 写主题笔记，P3 更新项目章节与导航。检查结果后，另行指定哪些主题要合入正式库。见[新旧分工与两个目录的区别](docs/design.md)。

XMemory 1.19.0 新增三道加工命令。从插件目录运行 `python3 -B skills/xmemory/scripts/xmemory.py build --help` 查看参数。从 1.18.0 升级时，原有记忆和采集进度可以继续使用。

| Skill | 职责 |
|---|---|
| [xmemory-update](skills/xmemory-update/SKILL.md) | 采集选定来源并整理，也可只执行指定阶段 |
| [xmemory-recall](skills/xmemory-recall/SKILL.md) | 按需只读查阅 |
| [xmemory-note](skills/xmemory-note/SKILL.md) | 记住当前对话的要求、结论或更正 |

入口 `memory_summary.md` 提供少量要点和导航，`MEMORY.md` 保存当前有效知识，`notes/YYYY-MM/` 保留有用工作与变化。没有新增价值可以不写文件。

记忆增长后仍可保留完整文档。用 `status --layers --summary` 查看各层大小，`read --compact` 只在阅读时折叠重复路径，`read --section "标题"` 按需取主记忆章节。详见[分段读取](skills/xmemory/references/status.md#按标题读取)。

换端接手时先查用户更正，再按项目定位。跨批次整理可用 [changes](skills/xmemory/references/changes.md) 比较两次清单，跳过只换了位置的副本，保留仍有效的旧知识。

[换机和合并](docs/usage.md#换机和合并)时，可将另一份 XMemory 指定为只读来源，先比较差异或按项目合并到当前库。用 `status --portable` 检查需要复核的路径、文件名和库内链接。

只需从长会话补证时，按[提取流程](skills/xmemory/references/pipeline.md)核对窗口、分段、作者和可选工具回执。定期收集候选时用 [`p1` 或 `collect`](skills/xmemory/references/collection.md)，再交给整合 Agent 决定哪些内容进入正式库。

先按 [安装说明](docs/install.md)接入宿主，再说“整理这个项目的选定材料”或“查上次的决定”。从各端原生记忆[抽取知识](skills/xmemory/references/initialization.md)时，使用相应 Client Readers 0.11.0 预检正文。

[使用指南](docs/usage.md) · [设计说明](docs/design.md) · [单会话提取](skills/xmemory/references/pipeline.md) · [批量加工与恢复](skills/xmemory/references/build.md) · [内容约定](skills/xmemory/references/format.md) · [只读检查](skills/xmemory/references/status.md)

本版采用三层 Markdown，旧对象库不会自动迁移或覆盖。批量加工的图解与对照评测见 [PR #41](https://github.com/BlueSkyXN/XMemory/pull/41)，已合入的版本见[主分支验证记录](https://github.com/BlueSkyXN/XMemory/blob/main/docs/validation.md)。

许可证：[GNU GPL v3](LICENSE)。
