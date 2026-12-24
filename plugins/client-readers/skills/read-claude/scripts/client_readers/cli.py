"""技能内的只读入口；会话参数仍交给原解析器。"""
import argparse
import json
import sqlite3
import sys

from . import sessions
from .common import PreflightError, ReaderError, redact, scrub
from . import memory, projects, runtime
from .clients import Context


def parser(client):
    root = argparse.ArgumentParser(description=f"{client} 本机会话、原生记忆与项目总览（只读）")
    commands = root.add_subparsers(dest='command', required=True)
    commands.add_parser('sessions', help='会话元数据、正文和选定事件，见 sessions --help')
    for name, help_text in (('projects', '项目总览'), ('doctor', '读取环境'), ('memory', '客户端记忆文件与 SQLite 提取记录')):
        command = commands.add_parser(name, help=help_text)
        if name == 'doctor':
            command.add_argument('--candidates', action='store_true')
            continue
        command.add_argument('--project', nargs='+', action='extend', default=[])
        command.add_argument('--offset', type=sessions.nonnegative, default=0)
        command.add_argument('--limit', type=sessions.positive, default=40)
        formats = ('json', 'markdown', 'jsonl') if name == 'memory' else ('json', 'markdown')
        command.add_argument('--format', choices=formats, default='json',
                             help='jsonl 按行连续输出文件清单或单篇正文的各页' if name == 'memory' else None)
        if name == 'projects':
            command.add_argument('--since', type=sessions.date_arg)
        else:
            command.add_argument('action', choices=('files', 'locate', 'list', 'read', 'search', 'check', 'jobs'))
            command.add_argument('--source', choices=['file', 'sqlite', 'both'], help='文件、只读数据库或两者')
            command.add_argument('--version', choices=['v1', 'v2'], help='限定 Codex 原生记忆版本')
            command.add_argument('--thread', help='限定来源线程 ID')
            command.add_argument('--ref', help='读取清单返回的 SQL 或独立输入记录 source_ref')
            command.add_argument('--input', help='显式指定独立材料 .jsonl 或 .sqlite，不读取本机原生目录')
            command.add_argument('--with-state', action='store_true', help='同时只读 Codex 线程索引，核对项目及资格')
            command.add_argument('--summary', action='store_true', help='check 只输出汇总，不列逐条记录')
            command.add_argument('--fingerprints', action='store_true',
                                 help='check 对选中记录预检并返回正文校验值，不输出正文')
            command.add_argument('--mark-thread', action='append', default=[], metavar='ID',
                                 help='Codex 文件清单预检时标明是否提及指定线程，不查询线程库')
            command.add_argument('--include-text', action='store_true',
                                 help='check --thread ID 时附上同一轮核对的 Codex 记忆正文')
            command.add_argument('--store')
            command.add_argument('--path', nargs='+', action='extend', help='memory read 读取的一个或多个文件路径')
            command.add_argument('--resolve-project', action='store_true',
                                 help='files 或 check --fingerprints 时额外解析工作区归属，可能访问会话索引')
            command.add_argument('--catalog-metadata', action='store_true', help='read/search 时计算项目归属、索引和跨文件关系')
            command.add_argument('--role', choices=memory.ROLES, nargs='+', action='extend', help='按记忆文件用途过滤')
            command.add_argument('--outline', action='store_true')
            command.add_argument('--include-backups', action='store_true')
            command.add_argument('--query')
            position = command.add_mutually_exclusive_group()
            position.add_argument('--section', type=sessions.nonnegative)
            position.add_argument('--text-offset', type=sessions.nonnegative, default=0)
            command.add_argument('--max-chars', type=sessions.positive, default=6000)
    return root


def main(client, argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        return _main(client, argv)
    except (PreflightError, RecursionError) as exc:
        # JSONL 逐页生成，错误路径上的元数据也必须通过预检。
        error = dict(error=str(PreflightError()), client=client, warnings=getattr(exc, 'warnings', []),
                     coverage=dict(scan_complete=False))
        if argv and argv[0] in ('memory', 'sessions'):
            error['object_type'] = 'memory' if argv[0] == 'memory' else 'session'
        print(json.dumps(error, ensure_ascii=False))
        return 2


def _main(client, argv):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    if sys.version_info < (3, 9):
        print(json.dumps({'error': 'python_requires_3_9', 'client': client}))
        return 2
    if argv == ['--session-batch-v1']:
        from .batch import serve
        return serve(client)
    if argv and argv[0] == "sessions":
        return sessions.main(client, argv[1:])
    args = parser(client).parse_args(argv)
    ctx = Context(client, getattr(args, 'project', []))
    try:
        if args.command == 'doctor':
            output = runtime.doctor(ctx, args.candidates)
        else:
            if args.limit > 200 or getattr(args, 'max_chars', 0) > 100000:
                raise ReaderError('limit_exceeded: --limit <= 200，--max-chars <= 100000')
            if args.command == 'projects':
                output = projects.run(ctx, args)
            else:
                if args.resolve_project and args.action != 'files' and not args.fingerprints:
                    raise ReaderError('resolve_project_requires_files')
                if args.catalog_metadata and args.action not in ('read', 'search'):
                    raise ReaderError('catalog_metadata_requires_read_or_search')
                if args.store and args.project:
                    raise ReaderError('choose_store_or_project')
                if args.path and (args.ref or args.input or args.source == 'sqlite' or args.with_state or args.thread):
                    raise ReaderError('path_source_conflict: --path 只点读文件，数据库记录请用 --ref')
                if args.ref and args.action != 'read':
                    raise ReaderError('ref_requires_read')
                if args.summary and args.action != 'check':
                    raise ReaderError('summary_requires_check')
                if args.fingerprints and (args.action != 'check' or args.summary or args.include_text):
                    raise ReaderError('fingerprints_require_check: 使用 memory check --fingerprints，不同时取正文或汇总')
                if args.mark_thread and (not args.fingerprints or client != 'codex' or args.source != 'file'
                                         or args.input or not all(args.mark_thread)):
                    raise ReaderError('mark_thread_scope: 仅支持 Codex 文件 check --fingerprints')
                if args.include_text and (client != 'codex' or args.action != 'check' or not args.thread
                                          or args.summary or args.input):
                    raise ReaderError('text_scope: --include-text 只用于 Codex 原生 memory check --thread ID')
                dual = (args.source or args.ref or args.input or args.thread or args.with_state or
                        args.action in ('check', 'jobs'))
                if args.action == 'list' and not (args.store or args.project or dual):
                    raise ReaderError('list_requires_store_or_project')
                if args.action == 'read' and not (args.path or args.ref):
                    raise ReaderError('read_requires_path')
                if args.action == 'search' and not args.query:
                    raise ReaderError('search_requires_query')
                if args.action != 'read' and (args.section is not None or args.text_offset or args.path):
                    raise ReaderError('text_expansion_requires_read')
                if args.path and len(args.path) > 1 and (args.section is not None or args.text_offset):
                    raise ReaderError('single_path_required: --section 与 --text-offset 仅用于单文件展开')
                output = memory.run(ctx, args)
    except sqlite3.Error as exc:
        error = 'source_changed_during_read' if 'source_changed_during_read' in str(exc) else 'sqlite_unavailable'
        print(json.dumps(dict(error=error, object_type='memory', client=client,
                              coverage={'scan_complete': False}, warnings=scrub(ctx.warnings))))
        return 2
    except PreflightError:
        raise
    except (ReaderError, OSError, ValueError) as exc:
        error = {'error': redact(str(exc)), 'client': client, 'warnings': scrub(ctx.warnings), 'runtime': runtime.describe()}
        if args.command == 'memory':
            error['object_type'] = 'memory'
            error['coverage'] = dict(scan_complete=False)
        print(json.dumps(error, ensure_ascii=False))
        return 2
    if getattr(args, 'format', 'json') == 'jsonl':
        try:
            for page in output:
                print(json.dumps(page, ensure_ascii=False), flush=True)
        except BrokenPipeError:
            # 下游已取够正文。关闭管道，避免退出时重复刷新已关闭的接收端。
            try:
                sys.stdout.close()
            except BrokenPipeError:
                pass
    elif getattr(args, 'format', 'json') == 'json':
        print(json.dumps(output, ensure_ascii=False, indent=2))
    else:
        print(f'# {client} · {args.command}\n')
        for item in output.get('items', []):
            print('## ' + item.get('path', '') + '\n')
            if 'text' in item:
                print(item['text'] + '\n')
            print(json.dumps({k: v for k, v in item.items() if k != 'text'}, ensure_ascii=False, indent=2))
        print('\n读取边界：' + json.dumps({k: v for k, v in output.items() if k != 'items'}, ensure_ascii=False))
    return 0
