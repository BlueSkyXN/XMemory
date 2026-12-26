# 文档导航

## 想看这次改了什么

XMemory 1.19.0 和 Client Readers 0.11.0 保留了 [v1.18.0](https://github.com/BlueSkyXN/XMemory/releases/tag/v1.18.0) 的单会话提取和增量采集。新增的 `build` 把多端历史整理成一份可查阅、可续跑的独立加工库。

| 你想知道 | 从这里读 |
|---|---|
| 旧 P1/P2 和新 P1/P2/P3 各负责什么 | [新旧流程图与分工对照](pipeline-design.md#旧流程和新流程怎样分工) |
| 一句“先别发”怎样改变旧结论，如何找回原话 | [从原生摘要到当前知识](pipeline-design.md#一次更正会改哪些文件) |
| 怎样预览、只采集、指定模型、恢复中断 | [批量加工指南](../plugins/xmemory/skills/xmemory/references/build.md) |
| 命令已完成，为什么还有旧结论 | [查看处理进度和下一步](../plugins/xmemory/skills/xmemory/references/build.md#判断这批材料是否处理完) |
| 如何复测，早期草稿和修订版差在哪 | [四端样本与问题](../evals/three-stage/README.md) · [1.19.0 验证](validation.md#1190-发布前验证) · [早期对照](validation.md#三道流水线的跨轮验证) |

## 安装、日常使用与开发

- [安装与首次使用](../plugins/xmemory/docs/install.md)
- [使用指南](../plugins/xmemory/docs/usage.md)
- [内容与目录约定](../plugins/xmemory/skills/xmemory/references/format.md)
- [更正、恢复与遗忘](../plugins/xmemory/skills/xmemory/references/maintenance.md)
- [原生记忆抽取与防回流](../plugins/xmemory/skills/xmemory/references/initialization.md)
- [比较两次来源清单](../plugins/xmemory/skills/xmemory/references/changes.md)
- [正式库和独立加工库的分工](../plugins/xmemory/docs/design.md)
- [独立提取和增量采集](../plugins/xmemory/skills/xmemory/references/collection.md)
- [换机和合并](../plugins/xmemory/docs/usage.md#换机和合并)
- [两份 XMemory 的合并评测](../evals/portable/README.md)
- [长入口与分层整理评测](../evals/sections/README.md)
- [增量与自然接续评测](../evals/v1.14.0/README.md)
- [整合记忆、关联笔记和跨轮维护演练](../evals/continuity/README.md)
- [来源选择](../plugins/xmemory/skills/xmemory/references/sources.md)
- [可选只读检查](../plugins/xmemory/skills/xmemory/references/status.md)
- [开发与构建](development.md)
- [验证记录](validation.md)
- [1.9 来源读取方案](v1.9/README.md)
- [1.8 版本说明](v1.8/README.md)
- [Client Readers](../plugins/client-readers/README.md)

历史设计与评测按其版本保留：[1.7](v1.7/README.md)、[1.6](v1.6/README.md)、[1.5](v1.5/README.md)。各版验证结果对应其日期和源码。
