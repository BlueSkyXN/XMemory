# XMemory 1.9.0 与 Client Readers 0.4.0 来源读取方案

初始化原生记忆需要一份文件清单和清单中的正文。0.3.1 在读取单篇 Markdown 前会编目，包括其他文件的 SHA256、项目归属与迁移信息。ZCode 的归属查询因此进入共享 SQLite 入口。该入口每次把主库和已有日志复制到临时目录，分批或并行读取不同文件会重复这项磁盘工作。

| 请求 | 0.4.0 读取范围 |
|---|---|
| 枚举原生记忆与目录归属 | `memory files` 读取目录项和文件属性；加 `--resolve-project` 仅计算目录级工作区归属（如 ZCode 去重查询工作区），不打开任何 Markdown 正文 |
| 读取一份或批量读取记忆 | `memory read --path FILE [FILE ...]` 一次校验指定路径，只打开当页 Markdown 并脱敏，或按已选目录和角色检索。连续读一篇长文可加 `--format jsonl`，在一次读取中输出各页。明确要求跨文件查重或索引链接时才全量编目 |
| 按统一语言发现与抽取会话 | `sessions list` 从原生索引、会话表或文件元数据定位工作区、ID、标题、创建和最近活动时间。按 `--time-basis dialogue` 核对最近问答，按 `--catalog-metadata` 查正文内的改名、工作区切换和日期；`read/search` 提供 `--view dialogue/user/assistant/process/full` 五种语义抽取 |
| 确认同源摘要、索引或迁移 | `memory locate/list`、`--catalog-metadata` 或 `projects` 保留关联与告警。目录名不能证明归属时保留候选 |

XMemory 按[来源表](../../plugins/xmemory/skills/xmemory/references/sources.md)区分原生记忆、会话正文、元数据和过程产物。Client Readers 负责六端物理格式原地只读、字段归一化与缺口报告；XMemory 负责范围选择、证据分级（区分用户原话、AI 自述与工具结果）、同源合并与唯一写者落盘。跨客户端初始化按单份清单切分不重叠文件批次，子代理仅并行提炼已取回文本，不对同一数据库并发扫库。无需迁移 XMemory 的 Markdown 结构。

## 读取对象、统一会话字段和抽取视图

`memory` 的对象是客户端原生记忆文件，`sessions` 的对象是会话。两者分别返回 `object_type=memory` 与 `object_type=session`。会话列表统一区分 `updated_at`（最近活动时间）与 `last_message_at`（最近一次人类发言或 AI 回复正文时间）。抽取可通过 `--view` 直接选择 `user`、`assistant`、`dialogue`、`process`、`full`，或用底层 `--role` 与 `--kind` 组合。缺少原生阶段标记的客户端在同一步骤伴随工具调用时标注 `with_tool_call=true`，保留在 `assistant` 和 `dialogue` 视图。`process` 提取有原生标记的进度、工具事件和代理通信。旧 `--include-tools` 保留原有的宽范围。

## SQLite 的读取边界

完整 ZCode 会话和 Qoder CN 桌面会话需要原生数据库。使用 `mode=ro`、`query_only` 和同一命令内复用的读事务。SQLite 即使以 `mode=ro` 打开主库也可能尝试创建 WAL，或复用同进程写者的可写 SHM 映射。读取器通过 Python 标准库 ctypes 使用 SQLite 公共 VFS 接口，把打开 WAL、共享内存映射与删除操作限制为只读，原生 VFS 继续处理锁。临时排序在内存完成。

活库使用已有共享内存索引。离线归档若有同一时点的主库和非空 WAL，且没有 `-shm`，读取器先校验 WAL 头，由 SQLite 在内存恢复已提交记录。读取前后核对文件代次与旁文件集合，来源变化时丢弃结果并要求重读。遇到不完整日志头或不支持的只读接口时报告缺口。对于已完成 checkpoint 的孤立 WAL 模式主库，或客户端以 `PERSIST_WAL` 正常关闭留下的 0 字节 `-wal`（无 `-shm`），在普通只读事务要求新建日志时用 `immutable=1` 读取，并在返回结果前核对主库代次和旁文件集合，出现变化要求重读。整个流程只访问原件，不在来源或临时目录建立数据库副本。

## 升级时的调用变化

已有 `memory read/search` 调用若消费 `duplicate_of`、`indexed`、迁移记录或完整项目归属，请显式传 `--catalog-metadata`。文件模式在信封标记 `metadata_scope=file`。需要检查改名的同 ID 会话副本时也可显式编目。原客户端格式、已知的专有来源及分页方法见[读取器使用说明](../../plugins/client-readers/README.md)。
