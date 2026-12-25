"""供 XMemory 单轮采集使用的私有管道。一个进程服务一个客户端，输入关闭即退出。"""
import json
import sys

from . import portable, sessions
from .common import PreflightError


def _reply(client, parser, number, request):
    sequence, argv = json.loads(request)
    if (sequence != number or not isinstance(argv, list) or not all(isinstance(v, str) for v in argv)
            or argv[:1] != ['sessions']):
        raise ValueError('invalid_request')
    args = parser.parse_args(argv[1:])
    if not ((number == 1 and args.action == 'list' and args.format == 'jsonl') or
            (number > 1 and args.action == 'read' and args.complete)):
        raise ValueError('invalid_request')
    try:
        code, output = sessions.execute(client, args)
    except (PreflightError, RecursionError) as exc:
        code = 2
        output = dict(error=str(PreflightError()), client=client, object_type='session',
                      warnings=getattr(exc, 'warnings', []), coverage=dict(scan_complete=False))
    pages = list(sessions.pages(output, args.limit)) if not code and args.format == 'jsonl' else [output]
    return json.dumps([number, code, pages], ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def serve(client):
    parser = sessions.parser(client)
    with portable.event_request(batch=True):
        for number, request in enumerate(sys.stdin.buffer, 1):
            try:
                sys.stdout.buffer.write(_reply(client, parser, number, request) + b'\n')
                sys.stdout.buffer.flush()
            except (ValueError, TypeError, OSError, SystemExit):
                return 2
    return 0
