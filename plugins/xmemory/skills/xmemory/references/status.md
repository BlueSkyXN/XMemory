# 可选的只读检查与分段读取

基本采集、整理与查阅可直接使用宿主文件工具。仅需要机械盘点时运行 Python 3.9+ 标准库脚本：

```bash
python3 -B /absolute/path/to/skills/xmemory/scripts/xmemory.py status
```

正式根固定为用户 home 下的 `.agents/memory/`。`--root` 仅用于明确的开发夹具或诊断，`--summary` 省略逐文件清单。脚本不读取环境变量 XMEMORY_ROOT。

默认输出 Markdown。可加 `--json` 获得文件数、字节数、入口与主记忆是否存在、具体问题和可选文件清单。报告显示入口与主记忆是否存在、Markdown 数量与大小、缺失的内部文件目标和跳过的符号链接。只检查库内链接的文件目标是否存在，不校验标题锚点或追踪外部来源链接；不读取 config.toml，不解析旧格式元数据，不判断是否已经读全来源或记忆是否正确。

检查行内链接和使用单行定义的引用式链接，支持嵌套方括号文本、括号、转义和空格目标，跳过围栏及行内代码。带协议的外部地址直接跳过，不解析其地址格式。

## 分层用量

`status --layers --summary` 显示入口、主记忆、`topics/`、`notes/` 和其他 Markdown 各占多少 UTF-8 字节，以及入口可折叠的重复链接数和折叠后大小。可与 `--portable`、`--json` 同用。JSON 的 `layers` 只统计已读文件，`compact_entry_bytes` 为精简视图大小，不与原件重复计入总量。10,000 字节提醒不阻止读取，也不触发改写。

## 按标题读取

`read` 只读指定的 XMemory 库，输出 JSON。默认根及诊断用 `--root` 与 `status` 相同。只接受库内普通 Markdown 的相对路径，目录之间用 `/`，不跟随链接去读其他文件。客户端原生记忆仍用对应 Reader。

```bash
xm=/absolute/path/to/skills/xmemory/scripts/xmemory.py
python3 -B "$xm" read --compact
python3 -B "$xm" read --section "Maple 北港日报"
python3 -B "$xm" read --outline
python3 -B "$xm" read --line 12
python3 -B "$xm" read --file topics/日报.md --section "月底例外" --max-bytes 4000
```

- `read` 单独使用时返回原入口。加 `--compact` 会在本机对照 `MEMORY.md`。入口须有主记忆链接，且列表开头的笔记链接与主记忆唯一同名章节中的目标一致，才隐藏重复路径。保留标签、查找提示、待处理项及整理约束。主记忆缺失或不可读时保留原入口。精简只影响返回文本，写入前重读原文。
- 读完入口的更正和约束后，再选主记忆章节。`--section` 优先匹配完整标题，其次匹配唯一片段，忽略大小写。保留标题和子章节，遇到同级或更高标题停止。`parents` 给出上级标题。重名时返回候选，不混合正文。用 `--line` 选择标题所在行，行号从 1 开始。
- `--outline` 只列起始行、包含子章节的字节数和标题。识别 `#` 到 `######` 加空白的标题，跳过围栏代码。标题命令默认查 `MEMORY.md`。可用 `--file` 指定其他主题或笔记。没有这类标题时直接按文件读取。
- `--max-bytes` 限制每页 `text` 的 UTF-8 字节数，默认 8,000，最小 4。JSON 元数据另计。按行分页，单行超长时按完整字符切分。`bytes` 是本页正文大小，`total_bytes` 是所选视图的总大小。命令在本机解析文件，不建立索引或保存切片。
- `next_offset` 不为空时，原命令加 `--offset <next_offset> --revision <source_revision>` 继续，按顺序拼接 `text`。文件或视图发生变化就重新定位，不能沿用旧偏移。入口或选定章节没读完，不能推定没有更正或例外。出错时退出 2，检查 `error` 和 `message`。

## 换机检查

用 `status --portable --summary` 检查当前库。诊断另一份库时可加 `--root <目录>`。Markdown 报告增加“换机提示”，JSON 增加 `portability` 列表，提示不改变 `ok` 或退出码。

- 标出正文和行内代码中常见的本机路径所在文件、行号，跳过围栏示例。历史路径可以保留，操作前确认当前工作区。
- 检查指向库外的文件链接、反斜杠和库内 Markdown 链接的拼写。库内导航优先使用相对路径，外部原件无需随库迁移。
- 提示在忽略大小写、Unicode 规范化后可能重名的 Markdown，以及 Windows 常见保留名和非法字符。

检查只读指定目录，不访问外部目标，不改写路径。提示用于定位需要复核的位置，无法验证另一台设备的挂载状态或软件安装情况。

报告生成成功退出 0，缺库或无法读取退出 2；报告中的问题仍需按实际用途判断。脚本始终只读，不创建目录、缓存、状态或记忆文件。
