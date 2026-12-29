"""三道流水线的命令入口。P1 采集和单会话提取，P2 归纳主题，P3 更新当前知识与索引。每道都落库，可分开运行。"""
from argparse import Namespace
from collections import Counter
from datetime import timezone
from pathlib import Path
import time

from collection import instant
import gather
import knowledge
from library import Library
import model
from progress import directory
import refine
from sources import Failure, check_session

CLIENTS = ('codex', 'claude', 'zcode', 'antigravity')
DEFAULTS = dict(budget=120000, workers=8, max_calls=40)


def arguments(commands):
    title = '把各端对话和原生记忆逐道加工成分层记忆库。默认只预览，加 --run 才写入和调用模型'
    cmd = commands.add_parser('build', help=title, description=title, allow_abbrev=False)
    cmd.add_argument('--library', type=Path, help='分层库目录，默认 ~/.local/share/xmemory/library')
    cmd.add_argument('--stage', choices=('p1', 'p2', 'p3'), action='append', help='只运行指定的一道，可重复。默认三道依次运行')
    cmd.add_argument('--client', choices=CLIENTS, action='append', help='只采集和加工指定客户端，可重复。默认四端')
    cmd.add_argument('--project', action='append', help='只采集和加工指定项目名，可重复')
    cmd.add_argument('--since', help='起始时间（含），ISO 日期或时间，无时区按 UTC')
    cmd.add_argument('--until', help='结束时间（不含），ISO 日期或时间，无时区按 UTC')
    cmd.add_argument('--exclude-session', action='append', default=[], metavar='ID', help='跳过指定会话及已有缓存，可重复')
    cmd.add_argument('--sessions-only', action='store_true', help='只取会话，排除原生记忆及其已有缓存')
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
    try:
        start, end = (instant(v, timezone.utc) if v is not None else None for v in (args.since, args.until))
        if start and end and start >= end:
            raise ValueError
    except (ValueError, OverflowError, OSError):
        raise Failure('invalid_period', '请使用 ISO 日期或时间，结束时间须晚于起始时间') from None
    args.since, args.until = (t.isoformat() if t else None for t in (start, end))
    if any(not v.strip() for v in (args.project or []) + args.exclude_session):
        raise Failure('invalid_scope', '项目名和排除的会话 ID 不能为空')
    chosen = None
    if args.run and not args.no_model:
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


def select_sources(library, args, options):
    """后续阶段可单独执行，不能依赖采集时的筛选。保留其他范围的进度和文件。"""
    tasks = {c: Namespace(client=c, exclude_session=args.exclude_session) for c in args.clients}
    for client, task in tasks.items():
        links = ((e['parent'], e['session_id']) for e in library.sessions.values()
                 if e['client'] == client and e.get('parent'))
        gather.exclude_descendants(task, library, links)

    def allowed(kind, key, entry):
        client = entry['client']
        if kind == 'n' and args.sessions_only:
            return False
        if client not in args.clients or (kind, key) in library.unavailable or (kind, client) in library.unavailable:
            return False
        if options.projects and entry['project'].casefold() not in options.projects:
            return False
        sid = entry.get('session_id')
        if (args.exclude_session and not sid) or (sid and client + ':' + sid in library.data['ineligible']):
            return False
        try:
            check_session(tasks[client], sid)
        except Failure:
            return False
        try:
            if not gather.in_window(entry, args, library):
                return False
        except (ValueError, OverflowError, TypeError):
            raise Failure('invalid_library', '请核对清单中的来源时间') from None
        if kind == 'n' and sid:
            name = client + ':' + sid
            talk = library.data['sessions'].get(name, {})
            if (('s', name) in library.unavailable or ('s', client) in library.unavailable
                    or talk.get('skip') == 'pipeline'):
                return False
        return True

    library.select(allowed)


def unprocessed(library, materials):
    """一份材料关联的全部主题都已归纳时，P2 才会登记本次指纹。"""
    return {item['key']: project.casefold() for project, items in materials.items() for item in items
            if refine.pending_material(library, item)}


def waiting_outside_scope(library):
    """缩小取材范围不能解除旧入口的警告。只比较清单身份，不展开范围外原文。"""
    visible = {'s:' + key for key in library.sessions} | {'n:' + key for key in library.natives}
    saved = library.data.get('waiting_sources', {})
    if not all(isinstance(key, str) for key in saved.values()):
        raise Failure('invalid_library', '请核对清单中尚待整合的来源')
    return {name: key for name, key in saved.items() if name not in visible}


def remember_waiting(library, waiting):
    # 只跟踪可能影响已生成章节的来源。尚无章节的项目由各阶段原有断点管理。
    waiting = {name: key for name, key in waiting.items() if library.projects.get(key, {}).get('composed')}
    if waiting != library.data.get('waiting_sources', {}):
        if waiting:
            library.data['waiting_sources'] = waiting
        else:
            library.data.pop('waiting_sources', None)
        library.save()


def progress(result, report, todo, grouped, hidden, projects, fresh, blocked):
    """status 只反映指定阶段是否成功。coverage 另查选区内的材料有没有走完三道。"""
    pending = dict(p1_sessions=len(todo), p2_projects=len(grouped), p3_notes=sum(fresh.values()),
                   p3_projects=len(projects | blocked.keys()))
    next_stage = None
    if todo or any(row['errors'] for row in result.get('gathered', {}).values()):
        next_stage = 'p1'
    elif grouped:
        next_stage = 'p2'
    elif pending['p3_projects'] and not hidden:
        next_stage = 'p3'
    incomplete = bool(next_stage or report['errors'] or hidden)
    result.update(coverage='partial' if incomplete else 'complete', pending=pending, next_stage=next_stage)
    if hidden:
        report['diagnostics'].append(dict(stage='p3', code='pending_scope',
            message='上轮尚有材料不在本次范围内，相关章节未刷新。请核对原范围，或使用独立目录。'))
    if next_stage and (next_stage not in result['stages'] or result['no_model']):
        message = {'p1': '仍有材料需要采集或提取。请按原范围运行 P1 或完整流程。',
                   'p2': '已有材料尚未归纳。请按原范围继续 P2 和 P3。',
                   'p3': '章节或入口仍待更新。请先核对笔记和来源范围，再继续 P3。'}
        report['diagnostics'].append(dict(stage=next_stage, code='pending_' + next_stage, message=message[next_stage]))


def forecast(library, options, result, todo, grouped, hidden, projects, fresh):
    """只估算所选阶段能做的工作。尚未生成的笔记和模型重试无法预知。"""
    stages = result['stages']
    p1 = todo if 'p1' in stages and not result['no_model'] else []
    extracting = {library.sessions[n]['project'].casefold() for n in todo}
    p2 = set(grouped) if 'p2' in stages else set()
    if p1 and 'p2' in stages:
        p2.update(extracting)
    p3 = projects - hidden if 'p3' in stages else set()
    if 'p1' not in stages:
        p3 -= extracting
    if 'p2' not in stages:
        p3 -= grouped
    return dict(p1_calls=sum(len(g) if long else 1 for g, long in refine.packs(library, p1, options.budget)),
                p1_sessions=len(p1), p2_projects=len(p2), p3_projects=len(p3),
                p3_notes=sum(fresh.get(key, 0) for key in p3))


def process(library, options, result, report, calls):
    stages = result['stages']
    if calls and 'p1' in stages:
        refine.extract(library, calls, options, report)
    todo = refine.pending_extract(library, options.projects)
    extracting = {'s:' + name: library.sessions[name]['project'].casefold() for name in todo}
    try:
        materials = refine.materials(library, options.projects)
    except Failure as exc:
        # 缺失上游证据时，旧章不能按“没有新增材料”重新生成。只读预览不动入口。
        audit = Counter(errors=Counter(), diagnostics=[])
        _, _, blocked = knowledge.pending(library, options, audit)
        if calls and blocked:
            knowledge.mark_pending(library, blocked)
        if 'p2' in stages:
            raise
        refine.record_failure(report, 'p2', exc)
        result.update(coverage='partial', next_stage='p1', pending=None)
        return

    # 用同一批材料核对 P2 前后的处理指纹。仅在私有清单中保留未完成来源的身份。
    outside = waiting_outside_scope(library)
    visible = {e['project'].casefold() for table in (library.sessions, library.natives) for e in table.values()}
    hidden = set(outside.values()) & visible
    incoming = {**extracting, **unprocessed(library, materials)}
    warning = '上游材料待处理，请先核对最新原件，勿沿用旧许可。'
    if not result['dry_run'] and incoming:
        remember_waiting(library, {**library.data.get('waiting_sources', {}), **incoming})
    if calls and 'p2' in stages and materials:
        # 归纳中断或写完笔记后被终止时，下一次查阅也应看到入口中的提示。
        knowledge.mark_pending(library, dict.fromkeys(incoming.values(), warning))
        refine.distill(library, calls, options, report, materials)

    remaining = unprocessed(library, materials)
    grouped = set(remaining.values())
    upstream = dict.fromkeys(hidden | grouped | set(extracting.values()), warning)
    if calls and 'p3' in stages:
        knowledge.compose(library, calls, options, report, upstream=upstream)

    # P3 执行时已报告过错误，盘点时不重复计数，未选中的阶段只影响覆盖情况。
    audit = report if result['dry_run'] and 'p3' in stages else Counter(errors=Counter(), diagnostics=[])
    projects, fresh, blocked = knowledge.pending(library, options, audit)
    if calls and 'p3' not in stages:
        messages = dict.fromkeys(fresh, '章节待更新，请先核对最新笔记，勿沿用旧许可。')
        knowledge.mark_pending(library, {**messages, **upstream, **blocked})
    if not result['dry_run']:
        # 即使再跑 P2 已无变化，旧章也可能还未吸收另外一篇新笔记。
        # 只有更新完章节及入口、且相应来源在本轮可见时才解除标记。
        unfinished = projects | blocked.keys() | upstream.keys()
        waiting = {name: key for name, key in library.data.get('waiting_sources', {}).items()
                   if key in unfinished or name in outside}
        remember_waiting(library, waiting)
    progress(result, report, todo, grouped, hidden, projects, fresh, blocked)
    if result['dry_run']:
        result['forecast'] = forecast(library, options, result, todo, grouped, hidden, projects, fresh)


def run(args):
    if args.no_model and args.stage and set(args.stage) != {'p1'}:
        raise Failure('invalid_stage', '--no-model 只做本地采集，请去掉 --stage 或只选 p1')
    chosen, options = configure(args)
    stages = ['p1'] if args.no_model else [key for key in ('p1', 'p2', 'p3') if not args.stage or key in args.stage]
    root = args.library or Path.home() / '.local/share/xmemory/library'
    args.clients = list(dict.fromkeys(args.client or CLIENTS))
    began = time.monotonic()
    result = dict(schema='xmemory/build-v1', library=str(root), dry_run=not args.run, stages=stages, no_model=args.no_model)
    with directory(root, not args.run) as folder:
        library = Library(folder)
        report = Counter(errors=Counter(), diagnostics=[])
        if 'p1' in stages:
            result['gathered'] = gather.run(args, library, not args.run)
            for client in result['gathered'].values():
                report['errors'].update(client['errors'])
        select_sources(library, args, options)
        if 'gathered' in result:
            gather.report_collisions(library, result['gathered'])
        if 'p2' in stages or 'p3' in stages:
            library.finish_note(write=args.run and 'p2' in stages)
        calls = None
        if chosen is not None:
            connection = model.connect(chosen)
            options.label = result['model'] = connection.label
            calls = refine.Calls(connection, options.max_calls)
        process(library, options, result, report, calls)
        if calls:
            result.update(calls=dict(calls.count), usage=dict(calls.usage), retries=dict(calls.retries),
                          by_stage=calls.by_stage)
        errors = report.pop('errors')
        result['diagnostics'] = report.pop('diagnostics')
        if args.run:
            result.update(produced={k: v for k, v in report.items() if v}, seconds=round(time.monotonic() - began, 1))
        return dict(result, errors=dict(errors), status='partial' if errors else 'complete' if args.run else 'planned')
