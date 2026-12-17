# XMemory 1.10.1 安装说明

XMemory 1.10.1 包含三个记忆技能，随附 Client Readers 0.4.3。单独安装读取器的用户可直接更新所用客户端的技能目录。[下载分发包](https://github.com/BlueSkyXN/XMemory/releases)

| 包 | 内容 |
|---|---|
| XMemory-1.10.1.zip | 三端市场、XMemory 与 Client Readers 插件及说明 |
| XMemory-1.10.1-skills.zip | 三个技能入口、共享资源目录、可选只读脚本与许可证 |
| ClientReaders-0.4.3-skills.zip | 可按客户端选择的六个读取技能 |

按同名 `.zip.sha256` 核对归档；包内的 SHA256SUMS 用于核对文件。

从 XMemory 1.9.x 或 1.10.0 升级可沿用现有三层 Markdown。初始化或更新时按主题抽取知识。要从客户端读取原生记忆正文，请一起更新对应的 Client Readers 至 0.4.3，使用 Python 3.9+。单篇记忆仍限 8 MiB。新版处理折行媒体和多行敏感值，并在隔离内容时标明未覆盖的范围。

从 XMemory 1.8.3 升级时，如果使用了 Client Readers，请同时更新读取器。1.8.3 随附的读取器查询 SQLite 时会复制主库和日志，0.4.0 起改为原地只读查询。

完整市场包：Codex、Claude Code 将解压根作为市场来源；ZCode 使用其下的 plugins/。市场名 xmemory-marketplace，插件 ID xmemory@xmemory-marketplace，读取器独立安装。采用宿主当前支持的市场添加、安装或更新流程。

独立技能包：将 skills/ 下三个 xmemory-动作 入口目录与 xmemory/ 共享资源目录一起放入宿主技能目录，保留相对位置。xmemory/ 没有 SKILL.md，不是第四个技能。

更新旧安装后，在新对话确认只启用 xmemory-update、xmemory-recall、xmemory-note 三个 XMemory 入口；由客户端管理旧插件或旧独立技能，不直接改缓存登记。

正式记忆固定为用户 home 下的 `.agents/memory/`。本库日常读写只需宿主文件工具。旧试验内容不自动迁移或覆盖，启用前明确旧文件的处置。

读取告知模板位于 skills/xmemory/templates/agents-notice.md。将其合并到用户选择的宿主指令入口后，实际检查一个依赖历史的新任务能否读取相关记忆。外部定时和后台触发由宿主安排。

可选只读检查：

```bash
python3 -B /absolute/path/to/skills/xmemory/scripts/xmemory.py status
```

完整包内查看 plugins/xmemory/docs/install.md 与 usage.md；仓库资料见 https://github.com/BlueSkyXN/XMemory 。
