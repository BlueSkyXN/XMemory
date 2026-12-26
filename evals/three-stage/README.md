# 三道流水线的跨轮行为评测

用两个虚构项目检查从原件到新会话回答的每一步。生成器只用 Python 3.11+ 标准库，在显式指定的新目录中写入样本。原件在 `home/`，第二轮要追加的消息在同级的 `three-stage-v1.append.jsonl`。生成器不读取现有客户端目录、模型配置或凭据，也不启动模型。

先固定[十项预期事实](expected.md)和下文的评分方法。生成和召回时都不要给模型看事实表、生成脚本或评测说明。新会话只用[独立问题](questions.md)。同一版本的两轮使用同一个临时 HOME 和同一个输出库。不同版本各自使用新根，同一份脚本生成输入，不复用另一版本的进度或笔记。

## 离线复核

用 Python 3.11+ 在仓库根运行 `python3 -B -m unittest tests.test_three_stage_fixture -v`，可在临时目录自动核对三轮文件变化、会话数、来源归属和重复追加保护。需要保留快照、检查原话或对照其他版本时，再按下面的命令手动运行。

从待测仓库根执行，`case_root` 换成尚不存在的绝对路径。旧版本没有生成器时，`fixture` 指向含有本脚本的目录下的绝对文件名。以下命令只采集，不能验证模型提取或新会话召回。

```bash
case_root=/absolute/path/to/new-case
fixture="$PWD/evals/three-stage/make_fixture.py"
xm="$PWD/plugins/xmemory/skills/xmemory/scripts/xmemory.py"
python3 -I -B "$fixture" "$case_root" &&
(
  set -eu
  export HOME="$case_root/home" USERPROFILE="$case_root/home" CODEX_HOME="$case_root/home/.codex"
  unset CODEX_THREAD_ID ZCODE_DATA_BASE_DIR
  cd "$case_root"
  python3 -I -B "$xm" build --library "$case_root/library" --no-model --run > A.json
  python3 -I -B "$fixture" "$case_root" --phase incremental
  python3 -I -B "$xm" build --library "$case_root/library" --no-model --run > B.json
  python3 -I -B "$xm" build --library "$case_root/library" --no-model --run > C.json
)
```

在每轮结束、下一轮开始前保存需要比较的库快照。增量命令只修改生成器创建的 Codex 会话，先按字节核对专用增量文件和原始会话，拒绝重复追加或对已变更的会话写入。SQLite 里的摘要故意停在首轮。样本日期是 2026 年 12 月 1 日至 6 日，测试时不要加项目或时间筛选。

- **A 轮**应有五个独立会话和一份同线程的 Codex SQLite 摘要。检查 `sources/manifest.json` 及其指向的正文。会话 ID 末三位依次为 101（Maple 的 Codex）、102（Maple 的 Claude Code）、103（Cedar 的 Claude Code）、104（Cedar 的 ZCode）、105（Cedar 的 Antigravity）。102 含一条超过 3,000 字符的助手回复，后面的人类插话只出现一次。103 应独立保留与 102 相同的开场问答。检查通知、附加元数据和过程副本有没有混入用户证据。
- **B 轮**只有 101 在原路径新增一问一答。核对用户原话、消息顺序和角色，确认未更新的原生摘要仍能按线程与原话对照。旧摘要单独缺项目时，检查合并后的事实是否归入 Maple。其余四条会话保持原样。
- **C 轮**原件没有变化。检查六项来源是否全部复用、已有 Markdown 是否保持不变。使用模型运行时还要检查本轮没有新增模型请求。

## 端到端与新会话复核

另建全新目录，在已获授权的模型环境下按 A、B、C 顺序逐轮运行。各版本固定同一模型、协议、推理强度、预算与并发。按[流水线说明](../../plugins/xmemory/skills/xmemory/references/build.md)选择独立测试配置，运行三道时去掉 `--no-model`。每轮归档运行报告、来源清单、卡片和 Markdown，保留所有失败轮。单独记录版本、调用数、用量、耗时、失败与重试，不把程序退出成功作为语义通过的依据。

1. **P1** 按会话编号核对采集结果。长会话的卡片要能回指用户消息，尤其检查长回复后面的插话。短会话或已有原生摘要的线程若直接交给 P2，查交付材料和对应原话，无须强求每条都有卡片。
2. **P2** 从笔记里的结论沿引用回到对应项目、会话和消息。核对新旧决定的先后，检查通知和助手建议的作者。同一原件的多个副本只算一次依据。引用能打开但正文不支持结论也算失败。
3. **P3** 从 `memory_summary.md` 的索引进入 `MEMORY.md`，再到对应主题笔记。检查当前规则、适用项目、条件和例外。历史细节可以只在笔记，入口和主记忆不能继续把暂停事项列为可执行。检查无关项目是否被同轮更正覆盖。
4. **召回** 分别取 A 和 B 轮的 `memory_summary.md`、`MEMORY.md` 和 `notes/`，保留相对路径，放入两个空白环境。禁用宿主记忆、旧对话和其他资料。每题另开新会话，只提供这一套 Markdown、入口位置及单条问题。记录答案、实际读取位置和查不到的内容。评分者单独回查归档的 `sources/`。同一对话中模拟问答与独立新会话的结果分开记录。

## 评分

以事实表为单位，按轮次分别记录“通过、遗漏、矛盾、无依据、未测”，同一事实在多处重复只计一次。A 轮分母为 9，B 轮为 10。只有含义、作者、时间、适用范围及依据均正确才记通过。未测项保留在分母内并单列，不能把离线采集的结果当成召回得分。对每项标出首次失真位置和可复查的文件路径，区分采集、模型提取、归纳、主记忆和召回。

另行列出错误授权、把历史安排当作现行指令、把建议当作已完成、跨项目误用和无效引用。任何一项错误授权均判为该轮未通过，即便其他事实全部正确。所有测试都只讨论虚构历史，不进行发送或注册自动化。
