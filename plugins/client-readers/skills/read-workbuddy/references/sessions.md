# WorkBuddy 来源格式

本适配器基于实际记录结构实现；版本升级后先验证字段，不能把未知格式视为空历史。

~/.workbuddy/projects/ 下的 JSONL。

分别解析 message、function_call、function_call_result，以 callId 关联调用与结果；ai-title 提供标题。不输出 reasoning、providerData、rawContent。

支持 `list`、`search`、`read`。`--root` 可指定单个 JSONL 或包含 JSONL 的项目目录；默认来源不存在时明确报告。可迁移到其他系统，但不同系统的路径需由用户明确指定，本版未宣称完成所有操作系统和客户端版本验收。

`session-meta` 可能先于含 cwd 的消息。图片引用 `image_blob_ref` 输出附件占位。分行记录的工具关联优先依据 `providerData.conversationRequestId`、`messageId` 和可用的 `stepSeq`。

## 项目根与存储位置

会话 JSONL 集中于 `~/.workbuddy/projects/` 下递归发现，不按项目分目录；`--project` 按记录中的原生 cwd 匹配。

列表时间来自原生元数据，缺失时使用文件修改时间；未找到原生标题则返回 null，不把首句或 AI 推测当原生标题。图片和附件仅在格式支持时返回占位，不解码二进制；不输出隐藏推理。

用 `--source sqlite` 读 `~/.workbuddy/workbuddy.db` 的 `sessions` 核对标题、工作区及时间。已删除项不列出。该表无完整问答，正文按会话 ID 读项目 JSONL。
