"""技能内的只读入口；会话参数仍交给原解析器。"""
import argparse
import json
import sys

from . import sessions
from .common import PreflightError, ReaderError, redact, scrub
from . import memory, projects, runtime
from .clients import Context


def parser(client):
    root = argparse.ArgumentParser(description=f"{client} 本机会话、原生记忆与项目总览（只读）")
    commands = root.add_subparsers(dest='command', required=True)
    commands.add_parser('sessions', help='会话元数据、正文和选定事件，见 sessions --help')
    for name, help_text in (('projects', '项目总览'), ('doctor', '读取环境'), ('memory', '客户端原生记忆文件')):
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
            command.add_argument('action', choices=('files', 'locate', 'list', 'read', 'search'))
            command.add_argument('--store')
            command.add_argument('--path', nargs='+', action='extend', help='memory read 读取的一个或多个文件路径')
            command.add_argument('--resolve-project', action='store_true',
                                 help='memory files 时仅解析各记忆目录的项目归属，不读取记忆正文')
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
                if args.resolve_project and args.action != 'files':
                    raise ReaderError('resolve_project_requires_files')
                if args.catalog_metadata and args.action not in ('read', 'search'):
                    raise ReaderError('catalog_metadata_requires_read_or_search')
                if args.store and args.project:
                    raise ReaderError('choose_store_or_project')
                if args.action == 'list' and not (args.store or args.project):
                    raise ReaderError('list_requires_store_or_project')
                if args.action == 'read' and not args.path:
                    raise ReaderError('read_requires_path')
                if args.action == 'search' and not args.query:
                    raise ReaderError('search_requires_query')
                if args.action != 'read' and (args.section is not None or args.text_offset or args.path):
                    raise ReaderError('text_expansion_requires_read')
                if args.path and len(args.path) > 1 and (args.section is not None or args.text_offset):
                    raise ReaderError('single_path_required: --section 与 --text-offset 仅用于单文件展开')
                output = memory.run(ctx, args)
    except PreflightError:
        raise
    except (ReaderError, OSError, ValueError) as exc:
        error = {'error': redact(str(exc)), 'client': client, 'warnings': scrub(ctx.warnings), 'runtime': runtime.describe()}
        if args.command == 'memory':
            error['object_type'] = 'memory'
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
