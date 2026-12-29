"""执行一轮增量采集。调度在外部，候选和复核线索留给后续整合。"""
from collections import Counter
from copy import copy
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import changes
import extraction
import overview
from progress import Progress, directory, write
from sources import Failure, dialogue, open_session_batch, queued_prompt_ref, session_reader_revision, warning_codes

CITATION = re.compile(r'<oai-mem-citation>.*?</oai-mem-citation>', re.S)


def arguments(cmd):
    cmd.set_defaults(part=None, revision=None, window=None, summary=False, only_changes=False,
                     baseline=None, reviewed=None)
    cmd.add_argument('--run', action='store_true', help='实际采集并保存结果。--dry-run 优先')
    cmd.add_argument('--state-dir', type=Path, help='私有进度与候选目录')
    cmd.add_argument('--kind', choices=('memory', 'sessions', 'overview', 'activity'), help='只采集指定类型')
    cmd.add_argument('--version', choices=('v1', 'v2'), help='限制 Codex 原生记忆版本')
    cmd.add_argument('--resolve-project', action='store_true', help='允许解析工作区归属')
    cmd.add_argument('--include-subagents', action='store_true', help='会话范围包含子会话')
    cmd.add_argument('--timezone', help='日期和自然周的时区，默认本机，支持 Asia/Shanghai 或 +08:00')
    period = cmd.add_mutually_exclusive_group()
    period.add_argument('--days', type=int, help='向前滚动的天数')
    period.add_argument('--yesterday', action='store_true', help='上一个自然日')
    period.add_argument('--last-week', action='store_true', help='上一自然周，周一开始')
    cmd.add_argument('--recheck', action='store_true', help='重查活动信号不变的会话，跳过已处理的相同片段')
    cmd.add_argument('--retry-failed', action='store_true', help='确认上次中断或失败后允许再次调用，可能重复计费')


def instant(text, zone=None):
    v = datetime.fromisoformat(text[:-1] + '+00:00' if text.endswith('Z') else text)
    if v.tzinfo is None:
        v = v.replace(tzinfo=zone)
    return v.astimezone(timezone.utc)


def interval(args, now=None):
    if (args.days is not None or args.yesterday or args.last_week) and (args.since or args.until):
        raise Failure('invalid_period', '自然日、周、滚动天数和显式起止时间分开使用')
    try:
        zone = None
        if args.timezone:
            if re.fullmatch(r'[+-](?:[01]\d|2[0-3]):[0-5]\d', args.timezone):
                zone = datetime.fromisoformat('2000-01-01T00:00:00'+args.timezone).tzinfo
            else:
                zone = ZoneInfo(args.timezone)
        now = now or datetime.now(timezone.utc)
        start = instant(args.since, zone) if args.since else None
        end = instant(args.until, zone) if args.until else None
        if args.days is not None:
            if args.days < 1:
                raise ValueError
            start, end = now - timedelta(days=args.days), now
        if args.yesterday or args.last_week:
            day = now.astimezone(zone).date()
            last = day - timedelta(days=day.weekday() if args.last_week else 0)
            first = last - timedelta(days=7 if args.last_week else 1)
            start, end = (datetime.combine(d, time.min, zone).astimezone(timezone.utc) for d in (first, last))
        if start and end and start >= end:
            raise ValueError
        return start, end
    except (ValueError, OverflowError, ZoneInfoNotFoundError, OSError):
        raise Failure('invalid_period', '请检查日期、时区和天数，起点必须早于终点') from None


def selected(stamp, period):
    start, end = period
    if not (start or end):
        return True
    try:
        value = instant(stamp)
    except (ValueError, AttributeError, TypeError, OverflowError, OSError):
        return None
    return (not start or start <= value) and (not end or value < end)


def jobs(args):
    pairs = []
    for c in args.clients:
        kind = args.kind or ('sessions' if c == 'antigravity' or args.session_root or args.input else 'memory')
        pairs.append((c, kind))
        if args.overview and c == 'codex':
            pairs.append((c, 'overview'))
    pairs.extend((c, 'sessions') for c in args.session_clients)
    pairs = list(dict.fromkeys(pairs))
    if len(pairs) > 1 and (args.input or args.session_root or args.reader or args.project or args.with_state
                           or args.resolve_project or args.include_subagents or args.version):
        raise Failure('ambiguous_scope', '单端限定参数请与对应的单个 --client 一起使用')
    for client, kind in pairs:
        job = copy(args)
        job.client, job.kind = client, kind
        job.since = job.until = None  # 清单始终按完整范围核对。日期只用于选取实际材料。
        job.maintenance_thread = list(args.maintenance_thread)
        if kind == 'sessions' and job.with_state:
            if job.input or client != 'codex' or job.session_root or job.source == 'file':
                raise Failure('state_scope', '--with-state 只用于本机 Codex，不能同时限定文件')
            job.with_state = False
        key = changes.scope(job)
        scope = changes.digest([key, args.with_state, args.context if kind == 'sessions' else None])
        yield job, scope


def get_window(args):
    try:
        return dialogue(args)
    except Failure as exc:
        if exc.code != 'dialogue_too_large' or args.window:
            raise
        args.window = 1
        return dialogue(args)


def same_message(client, event):
    """两种原件各自记时，同一条消息的时间戳不一致，不能用来判重。Antigravity 有共同的步骤号，
    其他端比较角色和正文。同样的话出现几次由计数保留。Codex 只在文件里附记忆引用标记。"""
    identity = event.get('record_id') if client == 'antigravity' else None
    text = ' '.join(CITATION.sub('', event['text']).split())
    return changes.digest([identity, event['role'], text, event.get('text_offset')])


def read_rows(job, key, copies, with_state):
    """按实际来源读取。文件和数据库里相同的问答按角色、正文和出现次数合并。"""
    merged, seen = [], Counter()
    sid = key.partition(':')[2]
    if all(r['role'] == 'index_only' for r in copies):
        raise Failure('index_only', '只找到索引，请核查对话来源')
    for row in sorted(copies, key=lambda r: r['backend'] != 'file'):
        if row.get('empty_index') or row['role'] == 'index_only':
            continue
        args = copy(job)
        args.with_state = with_state
        args.session = row['ref'] if with_state else sid
        if not job.input and not with_state:
            args.source = row['backend']
            if row.get('path'):
                args.session_root = row['path']
        counts, digest = Counter(), None
        while True:
            d = get_window(args)
            cov = d['coverage']
            if d['session']['session_id'] != sid:
                raise Failure('source_mismatch', '会话身份发生变化')
            if not cov.get('scan_complete') or set(warning_codes(d)) - {'compressed_twin'} or (
                    args.with_state and d['session'].get('memory_mode') != 'enabled'):
                raise Failure('partial_source', '会话覆盖或资格不完整，请按来源复核')
            win = cov.get('window')
            if win:
                if digest is not None and digest != win['digest']:
                    raise Failure('source_changed', '会话在换窗期间发生变化')
                digest = win['digest']
            for event in d['items']:
                if event['kind'] == 'user_command' or not event['text'].strip():
                    continue
                signature = same_message(job.client, event)
                counts[signature] += 1
                if counts[signature] > seen[signature]:
                    merged.append(event)
            if not win or not win.get('next_window'):
                break
            if win['next_window'] != args.window + 1:
                raise Failure('invalid_window', '会话窗口不连续')
            args.window = win['next_window']
        seen |= counts
    if len(copies) > 1:
        merged.sort(key=lambda x: x.get('timestamp') or '')
    return merged


def work_batches(events, seen, budget, prompt, *, claude=False, pending=None):
    """逐片比对。对已采集过的前文只提供有限上下文，不赋予可引用的编号。"""
    previous = []
    # 前文编辑可能改变整份文件的行号和字节位置。优先使用原生标识或发言时刻。
    occurrences = Counter()
    ordinary = {}
    for event in events:
        anchor = event.get('record_id') or event.get('message_id') or event.get('timestamp') or event['record_ref']
        base = changes.digest([anchor, event['role'], event.get('call_id')])
        occurrences[base] += 1
        event['_slot'] = (base, occurrences[base])
        # 旧读取器只看见普通消息，新版可能先返回其插话副本。message_id 是原消息的 source_uuid。
        if claude and queued_prompt_ref(event) and event.get('message_id') and event['message_id'] != anchor:
            source = changes.digest([event['message_id'], event['role'], event.get('call_id')])
            ordinary[event['_slot']] = (source, occurrences[base])
    deliveries = Counter(ordinary.values())
    known = {**seen, **pending} if claude and pending else seen

    def fragment_slot(identity, offset, role):
        slot = changes.digest([identity, offset])
        if not claude or role != 'user':
            return slot, None
        source = ordinary.get(identity)
        if source:
            # 普通消息仍单独可见或同一来源有多次不同投递，各自按记录编号核对。
            if source[0] in occurrences or deliveries[source] != 1:
                return slot, None
            original = changes.digest([source, offset])
            if slot not in known and original in known:
                return original, None
        elif identity in deliveries or slot in known:
            return slot, None
        # 插话可见时单独登记来源与投递编号的对应关系，不占用普通记录的位置。
        # 换回普通副本或投递编号变化时，只有旧投递不再单独可见，才可沿用它的断点。
        link = changes.digest(['claude-queued', source or identity, offset])
        prior = known.get(link)
        if slot not in known and isinstance(prior, str) and prior not in occurrences:
            linked = changes.digest([(prior, identity[1]), offset])
            if linked in known:
                return linked, {link: prior}
        return slot, {link: identity[0]} if source else None

    for group in extraction.packets(events, budget, prompt):
        batch, tokens, prefix = [], {}, []
        for msg, loc in group:
            token = changes.digest([msg['role'], msg['text'], loc.get('timestamp'), loc.get('receipt'),
                                    loc.get('phase'), loc.get('with_tool_call'), loc.get('tool_link_unknown')])
            slot, link = fragment_slot(loc.pop('_slot'), loc['text_offset'], msg['role'])
            if seen.get(slot) == token:
                if link:
                    seen.update(link)
                if not batch:
                    prefix.append((msg, loc))
            else:
                tokens[slot] = token
                if link:
                    # 和正文片段一起进入待确认记录，只有写完候选才计入已完成进度。
                    tokens.update(link)
                batch.append((msg, loc))
        if prefix:
            previous.append(prefix)
        if batch:
            carry = extraction.continuity_for(previous, len(previous)+1, budget)
            yield batch, tokens, carry
        previous.append(group)


def session(job, key, copies, progress, result, options):
    budget, prompt, period, with_state = options
    # 全文索引不能独立证明完整问答。仍让同一会话的原件独立完成预检和提取。
    usable = [row for row in copies if row['role'] != 'indexed_dialogue' or row.get('empty_index')]
    if not usable:
        raise Failure('projection_only', '只有问答索引，请核对 transcript 或步骤库')
    if len(usable) < len(copies):
        result['errors']['projection_only'] += 1
    pending = progress.data['pending'].get(key)
    if pending and not job.retry_failed:
        raise Failure('retry_confirmation', '有中断或失败的调用，请核对后用 --retry-failed')
    # 用能看见插话的读取器接续旧进度时，补记已核实的来源对应关系。
    stamp = changes.digest(['claude-queued-v1', job.reader_revision, copies] if job.reader_revision else copies)
    if (not pending and not job.recheck and not job.input and not any(period)
            and progress.data['done'].get(key) == stamp and all(r['digest'] for r in copies)):
        return
    if not job.dry_run and not job.input and result['model_calls'] >= job.max_calls:
        # 本轮已无剩余调用额度。留到下一轮点读，避免首次导入时一次展开所有历史会话。
        result['deferred'] += 1
        raise Failure('call_limit', '本轮已达调用上限，剩余会话下次核对')
    events = read_rows(job, key, usable, with_state)
    chosen = []
    for event in events:
        use = selected(event.get('timestamp'), period)
        if use is None:
            result['errors']['unknown_time'] += 1
        elif use:
            chosen.append(event)
    if any(extraction.mixed_history(row['text']) for row in chosen):
        raise Failure('mixed_context', '转贴的宿主上下文需要复核')
    seen = progress.data['fragments'].get(key, {})
    for batch, tokens, carry in work_batches(chosen, seen, budget, prompt, claude=job.client == 'claude' and not job.input,
                                            pending=pending and pending['tokens']):
        messages = [m for m, loc in batch]
        basis = changes.digest([progress.scope, key, tokens, prompt, messages, carry])[:16]
        payload = extraction.encode(extraction.request(basis, messages, carry, prompt))
        if len(payload) > budget:
            raise Failure('budget_exceeded', '请求超出预算')
        result['planned_calls'] += 1
        if job.dry_run:
            continue
        if pending and not set(pending['tokens']).intersection(tokens):
            raise Failure('pending_outside_batch', '请在原范围内复核并重试上次未完成的片段')
        if not job.runner:
            raise Failure('runner_required', '采集原始会话需要明确提供 --runner 或 --provider')
        if result['model_calls'] >= job.max_calls:
            raise Failure('call_limit', '本轮调用数量已达上限，下次从未完成的片段继续')
        progress.data['done'].pop(key, None)
        progress.begin(key, tokens)
        pending = None
        result['model_calls'] += 1
        answer, usage = extraction.invoke(job, payload)
        candidates = extraction.validate(answer, basis, batch)
        progress.emit(key, client=job.client, kind='session', source_revision=basis, candidates=candidates, usage=usage,
                      review=extraction.review_counts([batch], [1], candidates))
        result['candidates'] += len(candidates)
    if pending:
        raise Failure('retry_confirmation', '本次未覆盖上次中断的片段，请核对来源及范围')
    if not any(period) and not job.dry_run:
        progress.data['done'][key] = stamp


def native(key, rows, progress, times, period, accepted, result):
    old = progress.data['done'].get(key, [])
    chosen = []
    for row in rows:
        use = selected(times[row['ref']][0], period)
        if use is None:
            result['errors']['unknown_time'] += 1
        elif use:
            chosen.append(row)
    if not chosen:
        return
    state = changes.difference(old, chosen, False)
    if state in ('unchanged', 'locations_only', 'less_evidence'):
        return
    if state == 'unverified' or any(r.get('partial') for r in chosen):
        raise Failure('unverified', '该来源没有完整的修订信息')
    # 同一线程的多个版本和后端可分属不同日期。只推进窗口内的副本。
    if len(chosen) < len(rows):
        refs = {r['ref'] for r in chosen}
        accepted[key] = chosen + [r for r in old if r['ref'] not in refs]
    else:
        accepted[key] = chosen
    return dict(id=key, state=state, sources=[
        dict(row, updated_at=times[row['ref']][0], time_basis=times[row['ref']][1]) for row in chosen])


def run(args):
    period = interval(args)
    scopes = list(jobs(args))
    # collect 逐段执行，不使用 extract 的自动回退。
    args.mode = 'auto'
    needs_p1 = any(job.kind == 'sessions' for job, _ in scopes)
    if needs_p1:
        budget, prompt = extraction.prepare(args)
    result = dict(schema='xmemory/collect-v1', dry_run=args.dry_run, model_calls=0, planned_calls=0,
                  candidates=0, native=0, missing=0, deferred=0, errors=Counter(), scopes=[],
                  period=[v.isoformat() if v else None for v in period], max_calls=args.max_calls)
    if needs_p1 and args.provider:
        result['provider'] = dict(source=args.provider, api=args.api, model=args.model, effort=args.effort)
    try:
        with directory(args.state_dir, args.dry_run) as root:
            for job, scope in scopes:
                job.runner, job.runner_arg = args.runner, args.runner_arg
                report = dict(client=job.client, kind=job.kind, scope=scope, warnings=[])
                result['scopes'].append(report)
                job.reader_batch = None
                try:
                    progress = Progress(root, scope, args.dry_run, job.kind == 'sessions')
                    if job.kind == 'sessions':
                        job.reader_revision = session_reader_revision(job)
                        job.reader_batch = open_session_batch(job)
                    if job.kind in overview.ROLES:
                        job.maintenance_thread.extend(progress.data.get('maintenance', []))
                        job.maintenance_thread = sorted(overview.maintenance_ids(job))
                        progress.data['maintenance'] = job.maintenance_thread
                    pages = changes.collect(job)
                    current, skipped, warnings = changes.snapshot(job, pages, progress.data['done']
                                                                 if job.kind != 'sessions' else {})
                    times = {r.get('source_ref'): ((r['source_updated_at'], 'source_updated_at')
                                                   if r.get('source_updated_at') else (r.get('mtime'), 'mtime'))
                             for page in pages for r in page['items']}
                    report.update(tracked=len(current), excluded=len(skipped), warnings=warnings,
                                  scan_complete=pages[-1]['coverage']['scan_complete'])
                    # 活动索引按设计不展开全部文件头。无目录告警且身份已由索引核实时，
                    # 本轮只要求按需点读的会话完整，仍保留 Reader 的清单覆盖标记。
                    indexed = (job.kind == 'sessions' and not job.project and not report['scan_complete']
                               and pages[-1]['coverage'].get('jsonl_metadata_scan') in ('thread_index', 'title_index')
                               and all(r.get('metadata_complete', True) or r.get('id_origin') == 'index'
                                       for page in pages for r in page['items']))
                    if indexed:
                        report['activity_index_only'] = True
                    if (not report['scan_complete'] and not indexed) or set(warnings) - {'compressed_twin'}:
                        result['errors']['incomplete_inventory'] += 1
                    result['missing'] += len(progress.data['done'].keys() - current.keys() - skipped)
                    changeset, accepted = [], {}
                    if job.kind == 'sessions' and progress.data['pending'].keys() - current.keys():
                        result['errors']['pending_source_missing'] += 1
                    for key, rows in current.items():
                        try:
                            if job.kind == 'sessions':
                                session(job, key, rows, progress, result, (budget, prompt, period, args.with_state))
                            else:
                                item = native(key, rows, progress, times, period, accepted, result)
                                if item:
                                    changeset.append(item)
                        except Failure as exc:
                            result['errors'][exc.code] += 1
                            if len(report.get('failures', [])) < 10:
                                report.setdefault('failures', []).append(dict(id=changes.digest(key)[:16],
                                                                              error=exc.code, message=str(exc),
                                                                              **exc.details))
                            # 管道断开或整份输入失效时保留已完成的进度，其余留到下轮。
                            if ((job.reader_batch is not None and job.reader_batch.failed)
                                    or (job.input and exc.code == 'source_changed_during_read')):
                                break
                    result['native'] += len(changeset)
                    if changeset and not job.dry_run:
                        progress.begin('native', done=accepted)
                        progress.emit('native', client=job.client, kind=job.kind, changes=changeset,
                                      review_only=True, maintenance_threads=job.maintenance_thread,
                                      input=str(Path(job.input).resolve()) if job.input else None, version=job.version)
                    progress.save()
                except Failure as exc:
                    result['errors'][exc.code] += 1
                finally:
                    if job.reader_batch is not None:
                        job.reader_batch.close()
            result['status'] = 'partial' if result['errors'] else ('planned' if args.dry_run else 'complete')
            if not args.dry_run:
                result['state_dir'] = str(root)
                result['finished_at'] = datetime.now(timezone.utc).isoformat()
                write(root / 'reports/latest.json', result)
        return result
    except OSError:
        raise Failure('storage_failed', '请检查私有采集目录和磁盘空间，重试前核对未完成的回执') from None
