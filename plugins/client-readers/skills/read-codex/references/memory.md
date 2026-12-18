# Codex 原生记忆

规则依据开源 Codex `bb64b894fd`、桌面版 26.1007.71326 与本机只读探测；远端开关和每个会话的双写状态未取得。

| 位置 | 角色或范围 |
|---|---|
| `~/.codex/memories/`、`~/.codex/memories_v2/` | `codex-v1` / `codex-v2`，全局 store |
| `memory_summary.md` | `index`，含导航及二手画像、偏好、经验 |
| V1 `MEMORY.md`、`raw_memories.md` | `consolidated` / `raw_extract`；先 `--outline` 再分段 |
| `rollout_summaries/` | `session_summary`；头部 cwd 给文件级项目，thread_id 给会话线索，rollout_path 保留原样 |
| `extensions/ad_hoc/notes/`、`extensions/*/instructions.md` | `note` / `instructions` |
| `extensions/skysight/resources/` | `activity` |
| V1 `skills/<名称>/SKILL.md` | `skill`，官方整理产物，通常不在客户端技能清单里 |
| `~/.codex/automations/<id>/memory.md` | `automation`；同目录 automation.toml 的 cwds 给项目，多个 cwd 保留候选；名称和调度作为元数据 |
| V1 `automations/`、`local/` | 单列 `unofficial` store，Markdown 为 `process_log` |

文件清单同时列出两版。需要项目归属、自动化配置或跨文件关系时使用编目。V2 按设计没有 MEMORY.md、raw_memories.md、skills，不报缺失。同 thread_id 的摘要互标 `same_session_as`，不因 V2 或较新保存时间判胜；完全相同内容另标 `duplicate_of`。`.git/` 与 `.DS_Store` 跳过。

正规 V1/V2 store 的 `last_written` 是最新文件时间。仅 `memory locate` 计算 `recent_injection`：扫最近 7 天主会话头部，按用户/自动化分列实际出现的库根，无会话为 null；头部注入后的普通用户提及不计数，摘要正文提及另一套目录也不作为注入证据。它不证明双写开关。`memory list/read/search` 不扫描会话；多 cwd 自动化文件按全部候选路径参与项目筛选。

`projects` 从 rollout 首行 `session_meta` 确认会话和项目。近期筛选使用原生线程索引的更新时间。索引缺失、路径或 ID 不符、原件有更新时，读取 JSONL 或压缩流中的记录时间。中途切换目录的具体事件可用 `sessions read` 核对。

输出与运行环境见 [记忆契约](output-memory.md)，会话压缩、身份与偏移见 [会话契约](output-sessions.md)。

## 两版提取与整合状态

核对长会话时，区分原始记录、模型看到的内容和最后保留下来的记忆。按 Codex 0.179 的实现，两版先从最近的 rollout 记录中取材，有总量和单条上限。V1 对过滤后的长输入保留头尾。V2 先保留用户与最终回答，再考虑其他 Agent、进度、上下文和工具，同类优先较新内容，最后恢复时间顺序。拆成多块发送的内容仍属于同一次提取请求。需要找中间被略过的决定时，在用户允许的范围内按原会话查证。

判断某条会话是否纳入时，依次查线程的 `memory_mode`、时间和来源、任务状态、对应版本的提取记录、上次整合是否选中，以及最后使用记录。启用资格后仍可能因活跃、超龄、批次上限、提取无产出或过期清理而没有摘要。禁用或污染的线程不作建库输入。没有线程索引时保留资格未知。

限定一条线程时用 `memory check --thread ID --include-text` 复用同轮核对的正文。只在用户允许时加 `--with-state` 核实记忆资格。

`memories_*.sqlite` 和 `memories_v2_*.sqlite` 分别提供 V1、V2 的 `stage1_outputs.rollout_summary`。V1 另读非空 `raw_memory`。提取时间、来源更新时间、使用次数、上次使用时间、整合选中标记和选中修订时间分别保留。提取库可能有尚未写入文件的候选。Markdown 还包含独立的汇总、技能与扩展。任一侧缺失时不能从另一侧恢复全部内容。

`memory check --source both --summary` 的 `default_v2_ready` 仅估算默认选择条件。按 Codex 0.179 这一实现，有 V1 目录时要求 V2 整合进度至少 20 个线程且入口符合版本行、四个标题和小于 10000 字节的限制。无 V1 目录时默认选择可走 V2。缺少判断依据返回 null。显式配置、客户端版本与实际新会话注入需另核。该版只有选用 V1 且启用 `dual_write` 时才同时生成两版。选用 V2 后只生成 V2，V1 既有材料仍可单独查阅。不要为切版删除任一目录、重置记忆或回写客户端数据库。
