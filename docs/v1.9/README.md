# XMemory 1.9.0 与 Client Readers 0.4.0 来源读取方案

初始化原生记忆需要一份文件清单和清单中的正文。0.3.1 在读取单篇 Markdown 前会编目，包括其他文件的 SHA256、项目归属与迁移信息。ZCode 的归属查询因此进入共享 SQLite 入口。该入口每次把主库和已有日志复制到临时目录，分批或并行读取不同文件会重复这项磁盘工作。

| 请求 | 0.4.0 读取范围 |
|---|---|
| 枚举原生记忆 | `memory files` 读取目录项和文件属性，分页返回路径、角色与大小 |
| 读取一份或检索一批记忆 | 按已知路径读取 Markdown，或按已选目录和角色检索。只有明确要求编目或项目归属时才计算跨文件关系 |
| 读取会话 | 指定正文文件或已知 ID，核对原生身份。按需流式解压，或只读查询会话所在的数据库 |
| 确认项目、同源摘要或迁移 | `memory locate/list`、`--catalog-metadata` 或 `projects` 保留关联与告警。目录名不能证明归属时保留候选 |

XMemory 按[来源表](../../plugins/xmemory/skills/xmemory/references/sources.md)区分原生记忆、会话正文、元数据和过程产物。跨客户端初始化分页列出每个来源一次，按不重叠的文件批次读取，由一个写入者整合。无需迁移 XMemory 的 Markdown 结构。

## 读取对象和会话正文

`memory` 的对象是客户端原生记忆文件，`sessions` 的对象是会话。两者分别返回 `object_type=memory` 与 `object_type=session`。会话列表提供元数据，读取和检索默认选取用户与助手的正文。作者由 `--role` 筛选，事件类型由 `--kind` 筛选。需要回答和工具证据时可组合 `message tool_call tool_result`，也可单选调用或结果。进度、压缩摘要、附件、代理通信和运行时消息具有单独类型。旧 `--include-tools` 保留原有的宽范围。

## SQLite 的读取边界

完整 ZCode 会话和 Qoder CN 桌面会话需要原生数据库。使用 `mode=ro`、`query_only` 和同一命令内复用的读事务。SQLite 即使以 `mode=ro` 打开主库也可能尝试创建 WAL，或复用同进程写者的可写 SHM 映射。读取器通过 Python 标准库 ctypes 使用 SQLite 公共 VFS 接口，把打开 WAL、共享内存映射与删除操作限制为只读，原生 VFS 继续处理锁。临时排序在内存完成。

活跃 WAL 依赖已有共享内存索引。索引缺失或所用 SQLite 无法提供所需只读接口时，返回缺口。对于已完成 checkpoint、独立存在的 WAL 模式主库，在普通只读事务要求新建日志时才用 `immutable=1` 读取。返回结果前核对主库代次和旁文件集合，出现变化要求重读。整个流程只访问原件，不在来源或临时目录建立数据库副本。

## 升级时的调用变化

已有 `memory read/search` 调用若消费 `duplicate_of`、`indexed`、迁移记录或完整项目归属，请显式传 `--catalog-metadata`。文件模式在信封标记 `metadata_scope=file`。需要检查改名的同 ID 会话副本时也可显式编目。原客户端格式、已知的专有来源及分页方法见[读取器使用说明](../../plugins/client-readers/README.md)。
