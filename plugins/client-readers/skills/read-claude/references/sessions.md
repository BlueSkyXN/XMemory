# Claude Code 来源格式

本适配器基于实际记录结构实现；版本升级后先验证字段，不能把未知格式视为空历史。

~/.claude/projects/ 下的 JSONL。

原生 sessionId、message.id、uuid、parentUuid 分别保留。`mode`、`session-owner` 和标题可位于第一条带 cwd 的记录之前。`api-request-blob` 是模型请求副本。`message.id` 可关联分行保存的助手文本和工具调用。ai-title/custom-title 可提供标题；内部元事件不当用户消息。子代理默认不扫描，需要时显式 --include-subagents。

支持 `list`、`search`、`read`。`--root` 可指定单个 JSONL 或包含 JSONL 的项目目录；默认来源不存在时明确报告。可迁移到其他系统，但不同系统的路径需由用户明确指定，本版未宣称完成所有操作系统和客户端版本验收。

`user` 信封中的 `tool_result` 归入工具结果。有 `isCompactSummary` 的续接记录归入摘要，有非人类 `origin.kind` 的用户角色通知归入运行时上下文。无来源标记的旧 CLI 命令和本地输出按完整的协议标签分别归为 `user_command` 与 `tool_result`。带 human 来源的用户文字按原角色读取。

## 项目根与存储位置

每个工作区一个编码目录：`~/.claude/projects/<编码>/`，编码把工作区绝对路径中的 `/`、`.` 等非字母数字字符替换为 `-`（如 `/opt/work/demo` → `-opt-work-demo`）。`--project` 按记录中的原生 cwd 路径匹配，普通列表先按编码目录缩小范围，再确认 cwd。大段 API 请求副本遮住文件头时，可用尾部同一会话 ID 的记录核对 cwd。目录外的工作区切换用 `--catalog-metadata` 核对。

列表时间来自原生元数据，缺失时使用文件修改时间；未找到原生标题则返回 null，不把首句或 AI 推测当原生标题。图片和附件仅在格式支持时返回占位，不解码二进制；不输出隐藏推理。
