# ZCode 来源格式

本适配器基于实际记录结构实现；版本升级后先验证字段，不能把未知格式视为空历史。

~/.zcode/cli/db/db.sqlite 的 session、message、part 表。

按 session_id 定位消息和内容块，保留原生序号与工具 callID；不以运行日志冒充完整对话。不输出 reasoning、synthetic 或 ignored 内容。`step-start`、`step-finish`（token 遥测）、`timeline`、`compaction`（压缩操作记录，摘要存于独立 message）属内部事件，静默跳过，不计入正文也不报警。

支持 `list`、`search`、`read`。`--root` 可指定 db.sqlite 文件或直接包含它的目录；ZCode 不读取 JSONL。默认来源不存在时明确报告。可迁移到其他系统，但不同系统的路径需由用户明确指定，本版未宣称完成所有操作系统和客户端版本验收。

可见文本还要核对消息的 `semantics`。运行时注入的用户角色通知是上下文，压缩摘要单列 `summary`。模型专用消息、隐藏记录和调试记录跳过。工具调用及结果可独立选择。

## 项目根与存储位置

所有工作区共用一个 db.sqlite，不按项目分库；项目定位依据 session 的 directory 字段（原生工作区路径），`--project` 按路径边界匹配。界面复制的会话引用 `<工作区>/<会话ID>.zcode-session` 是显示层虚拟路径，磁盘上无此文件；`--session` 直接接受该形态并按文件名剥壳（见 SKILL.md「标识与界面引用」）。

列表时间来自原生元数据，缺失时使用文件修改时间；未找到原生标题则返回 null，不把首句或 AI 推测当原生标题。图片和附件仅在格式支持时返回占位，不解码二进制；不输出隐藏推理。
