# 开发与验证指南

本指南面向修改 XMemory 与 Client Readers 的维护者。安装后的运行时支持 Python 3.9+；仓库检查和构建工具需要 Python 3.11+。下面命令均从仓库根运行。基本技能读写不依赖 Python；三个 Skill 与 xmemory/ 共享资源目录整体分发。

## 源码与分发目录

| 位置 | 维护内容 |
|---|---|
| `plugins/xmemory/skills/` | 三个正式技能、模板、参考与只读 status |
| `plugins/xmemory/skills/xmemory/scripts/` | `xmemory.py` 入口、`status.py` 盘点和 Markdown 分析、`sections.py` 只读章节及分页、`sources.py` 取材、`changes.py` 比较清单、`overview.py` 识别整合记忆与活动线索、`extraction.py` 会话分段与引用校验 |
| 同目录的流水线模块 | `pipeline.py` 命令与范围，`gather.py` 采集与清洗，`extract_parts.py` 分段与断点，`refine.py` 单会话提取和跨会话归纳，`knowledge.py` 章节、归档与入口，`library.py` 库读写和出处，`model.py` 直连接口和客户端命令 |
| `tools/xmemory_openai.py` | 可选的独立 SDK 适配器，由明确的供应商指令调用 |
| `tools/build_standalone.py` | 将相同的 CLI 与六端读取器组装到独立目录。`standalone.py` 处理输入和配置，`collection.py` 执行一轮采集，`progress.py` 管理私有进度 |
| `tools/client_readers/` | 六端读取器公共维护源及两份输出契约 |
| `plugins/client-readers/skills/read-*/scripts/` | 同步生成的包装脚本与运行时副本 |
| `plugins/client-readers/skills/read-*/references/` | 每端布局说明，以及同步生成的公共输出契约 |
| `plugins/*/docs/` 与插件 README | 随完整插件分发的用户文档 |
| `docs/` | 仓库导航、版本、安装包说明与验证证据 |
| `tests/` | status、读取器、运行环境与包装回归 |
| `evals/` | 虚构材料、行为评测输入与判据 |
| `local/`、`dist/` | 被忽略的本机材料与构建输出 |

读取器公共逻辑只在 `tools/client_readers/` 修改。六份 Skill 中的 `references/sessions.md`、`references/memory.md` 是各端独有文档；`output-sessions.md`、`output-memory.md` 由公共契约生成。

```mermaid
flowchart TD
    R["tools/client_readers 维护源与契约"] --> S["sync_client_readers.py"]
    S --> C["六个自包含读取技能"]
    X["XMemory 三个技能与可选 status"] --> V["包检查、测试与链接检查"]
    C --> V
    D["用户文档与三端清单"] --> V
    V --> B["build_release.py"]
    B --> F["XMemory 完整市场包"]
    B --> P["XMemory 独立技能包"]
    B --> Q["Client Readers 独立技能包"]
    B --> H["包内与包外 SHA256"]
```

各读取技能携带完整运行代码，可独立复制；不在运行时跨 Skill 导入。同步脚本只处理 Client Readers，不向 XMemory 嵌入读取器。

## 修改后的检查

只检查副本差异：

```bash
python3 -B tools/sync_client_readers.py
```

维护源或公共契约有改动后再执行同步：

```bash
python3 -B tools/sync_client_readers.py --apply
```

仓库的基本门禁：

```bash
python3 -B tools/check_package.py
python3 -B tools/build_client_readers.py --check
python3 -B -m unittest discover -s tests -v
```

前两项检查清单、版本、允许载荷、相对链接与自包含边界；读取器检查还核对六份副本。`sync` 默认只检查，发现差异退出非零；`--apply` 写入预期副本后再次核对。

需要缩小回归范围时使用对应测试模块：

| 改动 | 测试模块 |
|---|---|
| 复用、单次程序、Agent 和可选供应商 | `tests.test_xmemory_pipeline`、`tests.test_xmemory_provider` |
| 批量读取、调用限额、中断与按进度恢复 | `tests.test_collection`、`tests.test_dual_sources` |
| 三道流水线、三种接口协议和客户端命令 | `tests.test_build` |
| 范围、清洗、分段恢复、主题归纳与知识维护 | `tests.test_build_scope`、`tests.test_build_gather`、`tests.test_build_extract`、`tests.test_build_distill`、`tests.test_build_knowledge` |
| 四端公开夹具和三轮离线采集 | `tests.test_three_stage_fixture` |
| status、入口精简、章节选择、续读与库内链接判断 | `tests.test_xmemory_status` |
| 会话读取与引用 | `tests.test_client_readers` |
| 原生记忆与项目候选 | `tests.test_client_memory` |
| 解释器、zstd、自检和入口兼容 | `tests.test_client_runtime` |
| 文件优先、候选范围、同源分段和续读 | `tests.test_file_first`、`tests.test_reader_scope`、`tests.test_dual_sources` |
| 清单、技能结构与打包 | `tests.test_package` |

运行时兼容检查使用现有 Python 3.9 解释器，分别执行 [Validate 工作流](../.github/workflows/validate.yml)中 `runtime-python39` 矩阵的两组模块。本机缺少某解释器时记录未运行范围，不为文档检查引入新依赖。

三道流水线的程序测试使用本机模型替身。改动选材、提示词或引用规则时，另用[四端虚构样本](../evals/three-stage/README.md)核对首次加工、追加更正、无变化复用和新会话召回。调用真实模型前先明确授权、可发送材料和预算，失败轮与私有证据留在本地。

用 `python3 -B evals/reader-performance/benchmark.py --baseline <基线源码目录> --rounds 5` 对照同一台机器上的两个版本。基线可从 `4c2e01c` 导出到新目录。脚本只用临时目录中的合成数据，交替运行两个版本，核对完整 JSON 后报告中位耗时。单元测试另查启动次数、完整扫描次数和隐私边界，不用绝对毫秒数判定 CI 成败。

## 构建与包内文档

选择尚无同名归档及校验文件的输出目录：

```bash
python3 -B tools/build_release.py --output dist/release-check
python3 -B tools/verify_release.py dist/release-check
```

| 当前产物 | 内容与文档位置 |
|---|---|
| `XMemory-1.19.0.zip` | 三端市场、两个插件与可选供应商适配器，含 `INSTALL.md`，以及各插件 README、docs、技能参考 |
| `XMemory-1.19.0-skills.zip` | XMemory `skills/`、可选供应商适配器、`INSTALL.md`、许可证 |
| `ClientReaders-0.11.0-skills.zip` | 读取器 `skills/`、README、`docs/validation.md`、许可证 |

构建还生成各包外部 `.zip.sha256` 与内部 `SHA256SUMS`。归档文件名来自插件清单版本；写入 ZIP 使用固定时间与权限，便于比较相同载荷的构建结果。构建拒绝覆盖已有归档。

独立脚本在源码仓库中单独构建，保留现有发行附件清单。测试将输出目录移到独立位置，用合成输入核对 `p1` 预览、`build --no-model` 实际采集和正式库隔离。目录中同时附带[脚本采集说明](../plugins/xmemory/skills/xmemory/references/collection.md)和[批量加工说明](../plugins/xmemory/skills/xmemory/references/build.md)。

```bash
python3 -B tools/build_standalone.py --output dist/xmem-cli
python3 -B -m unittest tests.test_collection tests.test_package tests.test_xmemory_provider -v
```

仅构建读取器时

```bash
python3 -B tools/build_client_readers.py --output dist/readers-check
```

该命令生成读取器插件包与独立技能包；正式整套构建使用前面的 `build_release.py`，其三个产物与当前 Release 附件对应。所有构建命令只生成本地文件，不安装或发布。

修改文档时同时检查以下边界：

- 插件 README 和 docs 的相对链接保留在插件目录内；XMemory 技能间链接保留在同一 `skills/`，读取器每个技能的链接保留在该技能内。
- `docs/release-install.md` 会复制到两个 XMemory 包根作为 `INSTALL.md`；跨包参考使用稳定在线入口，避免依赖仓库相对路径。
- 读取器独立技能包只额外带 README 和 `docs/validation.md`；新建其他插件级文档前先核对构建载荷。
- 文档图使用 Markdown 内嵌 Mermaid，校验图语法、节点含义、方向及文字可读性；表格和正文提供阅读上下文。
- 公开文档与夹具使用虚构项目和占位路径，不带真实会话、凭据或个人资料。

## CI 与行为评测

当前 [Validate 工作流](../.github/workflows/validate.yml)执行五项检查。Python 3.9 的两组用例并行运行，各自保留 10 分钟的上限。

| 环境 | 执行内容 |
|---|---|
| Ubuntu / Python 3.11 | 包检查、全套 unittest、构建三份发行包、解压验收并保留产物。PR 和主分支推送还检查读取器独立构建 |
| Ubuntu / Python 3.9 运行时 | status、提取流程、采集、会话、原生记忆、运行环境、文件优先读取、来源范围和双来源测试 |
| Ubuntu / Python 3.9 三道流水线 | `build` 的命令、取材、分段、主题归纳和跨轮知识维护 |
| Windows / Python 3.11 | 一次运行 Ubuntu / Python 3.9 两组合计的全部运行时测试 |
| Ubuntu / Python 3.11 + zstandard | 在 CI runner 安装可选后端，执行 `tests.ci_zstandard_backend` |

`tests.ci_zstandard_backend` 不由常规 `discover` 收集，需要有该后端的环境单独运行。工作流定义只说明检查内容，具体提交的完成结果查 [Actions](https://github.com/BlueSkyXN/XMemory/actions)及[验证记录](validation.md)。

行为评测进一步检查模型是否按来源提炼、识别更正、保留未定归属并正确计证。场景导航见[评测目录索引](README.md)。例如，生成 1.7.0 的虚构输入，包括冷启动与规模变体：

```bash
python3 -B evals/v1.7.0/make_fixture.py /absolute/path/to/new-evaluation --repo /absolute/path/to/source
```

实验目录放在任何 Git 仓库之外：客户端会沿工作目录向上加载 `AGENTS.md`，放在源码 worktree 内时基线也会读到候选的仓库说明。基线源码用 `git archive <提交>` 导出到新目录。生成器拒绝覆盖已有目录，不调用模型。模型评测按对应 README 的场景、授权与判据执行，保留失败轮及原始产物；夹具预检、程序测试和模型评分分别记录。

## 发布与重试

PR 和推送到 `main` 自动运行 Validate。构建任务将三个 ZIP 和三个同名校验文件保存到本次运行的 Artifacts，保留 7 天。产物名称包含提交 SHA、运行编号和尝试次数。核对结果时同时查看五项检查。

1. 在版本 PR 中更新两个插件各自的清单、对应市场条目和安装说明。XMemory 版本决定整套发行标签。读取器包内容保持一致时可沿用其版本，技能、README 或验证文档导致独立读取器包变化时需要升级读取器版本。工作流不会替维护者修改版本号。
2. 合并后打开 [Actions → Release](https://github.com/BlueSkyXN/XMemory/actions/workflows/release.yml)，选择 `main`。默认执行只读演练。确认要对外发布时，勾选正式发布并运行。也可以在仓库中使用下列命令，按目的选择其中一条。

```bash
# 只读演练
gh workflow run release.yml --ref main -f publish=false

# 正式发布
gh workflow run release.yml --ref main -f publish=true
```

[Release 工作流](../.github/workflows/release.yml) 固定触发时的提交，复用 Validate 的全部检查。构建任务核对内外 SHA256、ZIP 目录及逐文件内容，在隔离目录执行打包后的入口和读取器回归。验证通过后，后续任务按同次运行的 artifact ID 取得附件，复核提交和六个文件的摘要。正式发布串行执行，只有发布任务有 `contents: write` 权限，使用 GitHub 自动签发的临时令牌。

演练只读 GitHub 元数据。已发布版本与当前提交不同、六份附件相同时，会提示该版本已发布及标签所指的提交。正式发布遇到标签指向其他提交、旧版本回退或同名包内容冲突时停止。新版本自动生成发布说明，建立草稿，逐个核对 GitHub 返回的附件名、状态、大小及摘要，再创建标签并公开，最后检查标签、发行页和 Latest。

上传中断时在原运行中重试失败任务。若产物已过期，重新运行原工作流的全部任务。流程仅接续提交与附件摘要一致、带本工作流标记的草稿，跳过已匹配的附件。若公开成功后回读中断，重试会核对已发布版本。遇到重复草稿、未完成的同名附件或摘要冲突，先核对对应草稿和日志，流程不会删除附件、移动标签或覆盖正式版。发布完成后，客户端升级和正式记忆采集仍需分别执行。

## 验证记录与交付

将结果写入[验证报告](validation.md)，说明源码版本或提交、环境、命令、通过/失败/跳过项及尚未执行范围。读取器相关结果可同步到随包的[验证记录](../plugins/client-readers/docs/validation.md)，避免在入包文件中记录该包自身的最终哈希。

历史测试数与历史发布状态保留在对应日期和版本下。新文档检查、原修复提交的 CI、正式 Release 和实际客户端升级分别陈述；本地检查完成后，再按授权推进提交、PR、发布或安装。
