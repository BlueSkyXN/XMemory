"""三道流水线的命令入口。P1 采集和单会话提取，P2 归纳主题，P3 更新当前知识与索引。每道都落库，可分开运行。"""
from argparse import Namespace
from collections import Counter
from pathlib import Path
import time

import gather
from library import Library
import model
from progress import directory
import refine
from sources import Failure

CLIENTS = ('codex', 'claude', 'zcode', 'antigravity')
DEFAULTS = dict(budget=120000, workers=8, max_calls=40)


def arguments(commands):
    title = '把各端对话和原生记忆逐道加工成分层记忆库。默认只预览，加 --run 才写入和调用模型'
    cmd = commands.add_parser('build', help=title, description=title, allow_abbrev=False)
    cmd.add_argument('--library', type=Path, help='分层库目录，默认 ~/.local/share/xmemory/library')
    cmd.add_argument('--stage', choices=('p1', 'p2', 'p3'), action='append', help='只运行指定的一道，可重复。默认三道依次运行')
    cmd.add_argument('--client', choices=CLIENTS, action='append', help='只采集指定客户端，可重复。默认四端')
    cmd.add_argument('--project', action='append', help='P1 提取、P2 和 P3 只处理指定项目名，可重复')
    cmd.add_argument('--since', help='只采集此时间之后有活动的会话和原生记忆，ISO 日期或时间')
    cmd.add_argument('--until', help='只采集此时间之前的内容')
    cmd.add_argument('--exclude-session', action='append', default=[], metavar='ID', help='跳过指定会话，可重复')
    cmd.add_argument('--no-model', action='store_true', help='只做程序采集，不调用模型')
    cmd.add_argument('--run', action='store_true', help='写入分层库并按需调用模型')
    cmd.add_argument('--config', type=Path, help='配置文件，默认 ~/.config/xmemory/config.toml')
    cmd.add_argument('--provider', choices=('codex', 'openai-compatible'), help='直接请求的模型渠道')
    cmd.add_argument('--api', choices=model.APIS, help='接口协议')
    cmd.add_argument('--model', help='模型标识，按原值传给渠道')
    cmd.add_argument('--effort', help='推理强度，按原值传给渠道')
    cmd.add_argument('--agent', choices=sorted(model.AGENTS), help='改用该客户端的非交互模式和它自己的模型')
    cmd.add_argument('--agent-model', help='客户端非交互模式使用的模型')
    cmd.add_argument('--budget', type=int, help='每次请求的材料上限，UTF-8 字节，默认 120000')
    cmd.add_argument('--max-calls', type=int, help='本轮最多调用模型几次，默认 40')
    cmd.add_argument('--workers', type=int, help='同时进行的请求数，默认 8')


def configure(args):
    chosen = model.settings(args.config, agent=args.agent, provider=args.provider, api=args.api, model=args.model,
                            effort=args.effort, agent_model=args.agent_model)
    result = {}
    for name, value in DEFAULTS.items():
        # 旧配置的 budget 和 max_calls 针对单会话命令，不沿用到这里。
        given = getattr(args, name)
        result[name] = value if given is None else given
    if not 8000 <= result['budget'] <= 1024 * 1024 or not 1 <= result['workers'] <= 16 or not 1 <= result['max_calls'] <= 1000:
        raise Failure('invalid_limits', '材料上限为 8000 到 1048576 字节，并发 1 到 16，调用上限 1 到 1000')
    return chosen, Namespace(projects={p.casefold() for p in args.project or []}, label='', **result)


def forecast(library, options):
    """按当前内容估算调用次数。P2、P3 取决于上一道的结果，只给出材料规模。"""
    todo = refine.pending_extract(library, options.projects)
    grouped = refine.materials(library, options.projects)
    return dict(p1_calls=sum(len(g) if long else 1 for g, long in refine.packs(library, todo, options.budget)),
                p1_sessions=len(todo), p2_projects=len(set(grouped) | {library.sessions[n]['project'] for n in todo}))


def run(args):
    chosen, options = configure(args)
    stages = args.stage or ['p1', 'p2', 'p3']
    root = args.library or Path.home() / '.local/share/xmemory/library'
    args.clients = args.client or list(CLIENTS)
    began = time.monotonic()
    result = dict(schema='xmemory/build-v1', library=str(root), dry_run=not args.run, stages=stages)
    with directory(root, not args.run) as folder:
        library = Library(folder)
        if 'p1' in stages:
            result['gathered'] = gather.run(args, library, not args.run)
        if not args.run:
            result['forecast'] = forecast(library, options)
            return dict(result, status='planned')
        report = Counter(errors=Counter())
        if not args.no_model:
            connection = model.connect(chosen)
            options.label = result['model'] = connection.label
            calls = refine.Calls(connection, options.max_calls)
            for name, stage in (('p1', refine.extract), ('p2', refine.distill), ('p3', refine.compose)):
                if name in stages:
                    stage(library, calls, options, report)
            result.update(calls=dict(calls.count), usage=dict(calls.usage))
        errors = report.pop('errors')
        result.update(produced={k: v for k, v in report.items() if v}, errors=dict(errors),
                      seconds=round(time.monotonic() - began, 1), status='partial' if errors else 'complete')
    return result
