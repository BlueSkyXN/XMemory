#!/usr/bin/env python3
"""XMemory CLI。目录检查、复用原生记忆、从单个会话准备候选。正式写入由技能完成。"""
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, 'reconfigure'):
        stream.reconfigure(encoding='utf-8')
if sys.version_info < (3, 9):
    print("XMemory CLI 需要 Python 3.9+。普通 Markdown 任务可直接用宿主文件工具。")
    raise SystemExit(2)

import status
import sources
import extraction
import changes
import overview
import sections
import standalone
import collection
import pipeline


def parser():
    app = argparse.ArgumentParser(description='检查共享库、提取会话或生成独立加工库。CLI 不写正式记忆。', allow_abbrev=False)
    commands = status.arguments(app)
    sections.arguments(commands)
    pipeline.arguments(commands)
    for name, title in (('changes', '核对两次来源清单，只报告需复核的变化，不读取共享库或调用模型'),
                        ('reuse', '只读原生记忆，不查会话正文，不调用模型'),
                        ('extract', '读取一个会话的问答，按需调用指定程序或交给 Agent'),
                        ('p1', '从单会话提取候选，单段一次调用，可从标准输入读取 JSONL'),
                        ('collect', '执行一轮增量采集。默认预检，显式启用后保存私有候选')):
        command = commands.add_parser(name, help=title, description=title, allow_abbrev=False)
        command.add_argument('--client', choices=sources.CLIENTS, required=name not in ('p1', 'collect'),
                             action='append' if name == 'collect' else 'store')
        command.add_argument('--reader', type=Path, help='单独安装时，指定匹配的 read-*/scripts/read.py')
        command.add_argument('--source', choices=('file', 'sqlite', 'both'), help='限制读取后端')
        command.add_argument('--input', help='只读已提供的 Reader JSONL 或 SQLite 材料')
        command.add_argument('--with-state', action='store_true', help='明确允许额外查询 Codex 线程索引')
        command.add_argument('--project', help='只取指定工作区')
        command.add_argument('--exclude-session', action='append', default=[], metavar='ID', help='排除维护或遗忘的会话，可重复')
        if name in ('changes', 'reuse', 'collect'):
            command.add_argument('--maintenance-thread', action='append', default=[], metavar='ID',
                                 help='核查 Codex 全局文件时标记已知维护线程，可重复。限定来源仍按线程读取')
        if name == 'changes':
            command.add_argument('--kind', choices=('memory', 'sessions', 'overview', 'activity'), default='memory',
                                 help='默认查原生记忆。sessions 查会话，Codex 的 overview 查整合记忆和入口，activity 单查屏幕活动摘要')
            command.add_argument('--version', choices=('v1', 'v2'), help='限定本机 Codex 原生记忆版本')
            command.add_argument('--baseline', type=Path, help='上次同范围 changes 输出的完整 JSON 文件')
            command.add_argument('--reviewed', action='append', metavar='ID',
                                 help='只为已核对的 overview 或 activity 条目生成部分基线，可重复')
            command.add_argument('--revision', help='与 --reviewed 一起使用，传入本轮盘点的 revision')
            command.add_argument('--resolve-project', action='store_true', help='允许从会话元数据发现工作区记忆')
            view = command.add_mutually_exclusive_group()
            view.add_argument('--summary', action='store_true', help='只显示统计和覆盖缺口，不能用作下轮基线')
            view.add_argument('--only-changes', action='store_true', help='仅返回变化及定位，省略全量清单')
            command.add_argument('--session-root', help='会话清单只查指定客户端原件、目录或数据库')
            command.add_argument('--include-subagents', action='store_true', help='会话清单允许列出子会话')
            continue
        command.add_argument('--dry-run', action='store_true', help='预检并报告范围，不显示正文、不启动提取命令')
        if name != 'collect':
            command.add_argument('--part', type=int, help='从 1 开始，只返回或处理所选分段')
            command.add_argument('--revision', help='仅在材料仍与上次返回的 source_revision 一致时继续')
        if name == 'reuse':
            command.add_argument('--version', choices=('v1', 'v2'), help='指定 Codex 记忆版本')
            command.add_argument('--from-change', action='append', metavar='DIGEST',
                                 help='配合 --path，按 overview 或 activity 清单的 digest 只读指定任务组或文件')
            select = command.add_mutually_exclusive_group()
            select.add_argument('--thread', help='合看指定 Codex 线程的记忆版本与来源')
            select.add_argument('--path', help='已知原生记忆文件，只读该文件')
            select.add_argument('--ref', help='指定 SQL 记忆引用或独立材料的记录 ID')
        else:
            if name != 'collect':
                command.add_argument('--session', required=name == 'extract', help='单个会话的 ID 或 Reader 返回的完整引用')
            else:
                collection.arguments(command)
            command.add_argument('--session-root', help='限制在指定客户端原件、会话目录或已适配的数据库')
            command.add_argument('--since', help='起始时间，沿用 Reader 的 ISO 日期时间格式')
            command.add_argument('--until', help='结束时间，采集区间不含终点' if name == 'collect' else '结束时间，含指定时刻')
            command.add_argument('--context', choices=('dialogue', 'evidence'), default='dialogue',
                                 help='默认只取问答。evidence 另取预检后的测试、状态与错误回执片段')
            if name != 'collect':
                command.add_argument('--window', type=int, help='超长来源的读取窗口，从 1 开始。换窗前核对修订号')
            command.add_argument('--context-tokens', type=int,
                                 help='已知模型上下文上限时，预留输出与封装空间后保守收紧输入预算')
            command.add_argument('--output-tokens', '--max-output-tokens', type=int, default=12288,
                                 help='每次生成的总 token 上限，含计入该额度的推理，默认 12288')
            if name == 'extract':
                command.add_argument('--mode', choices=('auto', 'single', 'agent'), default='auto',
                                     help='auto 仅在显式指定 runner 且材料适合时执行单次提取')
            command.add_argument('--budget', type=int, default=48000, help='每份提取请求的 UTF-8 字节上限，默认 48000')
            command.add_argument('--max-calls', type=int, default=1, help='一次命令最多调用几次 runner，默认 1')
            command.add_argument('--runner', help='用户明确选用的单次提取程序。通过标准输入传入一份 JSON 请求')
            command.add_argument('--runner-arg', action='append', default=[], help='附加程序参数，可重复。带选项时用等号')
            command.add_argument('--provider', choices=('codex', 'openai-compatible'),
                                 help='选择 Codex 配置或独立兼容渠道')
            command.add_argument('--api', choices=('responses', 'chat'), help='responses 或 chat（Chat Completions）')
            command.add_argument('--model', help='供应商的模型标识')
            command.add_argument('--effort', help='模型支持的推理强度，按原值传递')
            command.add_argument('--provider-python', type=Path, help='装有官方 OpenAI SDK 的独立 Python 3.11+')
            command.add_argument('--provider-script', type=Path, help='插件分开安装时指定可信的 tools/xmemory_openai.py')
            command.add_argument('--timeout', type=int, default=120, help='每次提取的超时秒数，默认 120')
            if name == 'extract':
                command.add_argument('--answer-stdin', action='store_true', help='从标准输入读取 Agent 候选，重新核对原文与引用')
            else:
                command.set_defaults(mode='single', answer_stdin=False, budget=None, output_tokens=None,
                                     max_calls=None, timeout=None)
                command.add_argument('--config', type=Path, help='独立配置文件，支持 JSON 及 Python 3.11+ 的 TOML')
            if name == 'p1':
                command.add_argument('--output', type=Path, help='保存结果到新的私有 JSON 文件')
            command.add_argument('--prompt-file', type=Path, help='替换提取重点的 UTF-8 文件，保留输出和引用约束')
    return app


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    if args.command == 'status':
        return status.show(args)
    try:
        if args.command == 'read':
            result = sections.run(args)
        elif args.root is not None:
            raise sources.Failure('root_scope', '--root 只用于 status 或 read，指定会话原件请用 --session-root')
        elif args.command == 'changes':
            result = changes.run(args)
        elif args.command == 'build':
            result = pipeline.run(args)
        elif args.command in ('p1', 'collect'):
            if args.command == 'collect':
                # 只有预先配置好的原样任务可自动执行。临时切换来源、模型或重试都要显式 --run。
                args.configured_run = args == cli.parse_args(['collect'] + (
                    ['--config=' + str(args.config)] if args.config else []))
            standalone.configure(args)
            result = collection.run(args) if args.command == 'collect' else standalone.p1(args)
        elif args.part is not None and args.part < 1:
            raise sources.Failure('invalid_part', '分段从 1 开始')
        elif args.command == 'reuse':
            result = overview.reuse(args)
        else:
            result = extraction.run(args)
    except sources.Failure as exc:
        print(json.dumps(dict(error=exc.code, message=str(exc), **exc.details), ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 3 if args.command in ('collect', 'build') and result['status'] == 'partial' else 0


if __name__ == '__main__':
    raise SystemExit(main())
