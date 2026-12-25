"""P1 采集。纯程序：各端对话和原生记忆统一成 JSONL，去掉过程、注入和重复，不调用模型。"""
from argparse import Namespace
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import re

import changes
from collection import CITATION, instant, same_message
from extraction import FOLLOW_UP
from library import digest, project_name
from model import MARK
from sources import Failure, dialogue, documents, read, warning_codes

# 宿主写进用户消息的内容，不是用户说的话。
INJECTED = re.compile(
    r'<(system-reminder|environment_context|permissions instructions|developer_instructions|task-notification|'
    r'local-command-(?:stdout|stderr|caveat)|command-(?:message|name|args)|INSTRUCTIONS|user_shell_command|'
    r'subagent_notification|turn_aborted)\b[^>]*>.*?</\1>', re.S)
WRAPPER = re.compile(r'</?(?:pasted_content|userRequest)\b[^>]*>')
INTERRUPTED = re.compile(r'\[Request interrupted by user[^\]]*\]')
REPLY = re.compile(r'<send_user_message_question_reply>\s*(.*?)\s*</send_user_message_question_reply>', re.S)
ATTACHED = re.compile(r'\A\s*# Files (?:mentioned|pasted) by the user:?\s*\n(.*?)^## My request[^\n]*\n', re.S | re.M)
FENCE = re.compile(r'^(```|~~~)[^\n]*\n(.*?)^\1[ \t]*$', re.S | re.M)
USER_LIMIT, ANSWER_LIMIT, RECEIPT_LIMIT, CODE_LINES = 6000, 5000, 300, 12
IDLE_MINUTES = 30


def _reply(match):
    try:
        pairs = json.loads(match.group(1))
        return '\n'.join('问：%s\n答：%s' % (p['question'], p['answer']) for p in pairs)
    except (ValueError, KeyError, TypeError):
        return match.group(1)


def _files(match):
    names = re.findall(r'^## "?([^":\n]{1,80})', match.group(1), re.M)
    return '（附件：%s）\n' % '、'.join(names) if names else ''


def _clip(text, limit):
    if len(text) <= limit:
        return text
    head = limit * 3 // 4
    return '%s\n…（略去 %d 字）…\n%s' % (text[:head], len(text) - limit, text[head - limit:])


def _code(match):
    lines = match.group(2).splitlines()
    if len(lines) <= CODE_LINES:
        return match.group(0)
    return '\n'.join([match.group(0).split('\n', 1)[0], *lines[:4], '…（略去 %d 行）' % (len(lines) - 4), match.group(1)])


def clean(role, text):
    """返回整理后的正文和标记。长转贴与长代码只留首尾，原文可按 source_ref 回查。"""
    flags = []
    if role == 'user':
        if WRAPPER.search(text):
            flags.append('pasted')
        text = REPLY.sub(_reply, INTERRUPTED.sub('', INJECTED.sub('', text)))
        text = WRAPPER.sub('', ATTACHED.sub(_files, text))
    else:
        if CITATION.search(text):
            # 回答引用了旧记忆。内容可能是记忆的回声，不能当作新的独立依据。
            flags.append('from_memory')
        text = FENCE.sub(_code, CITATION.sub('', text))
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    short = _clip(text, USER_LIMIT if role == 'user' else ANSWER_LIMIT)
    if short != text:
        flags.append('clipped')
    return short, flags


def turns(events):
    """每轮保留用户的话、最后的回答和至多三条简短回执。中间进度只计数。"""
    kept, dropped = [], Counter()
    answer, receipts = None, []

    def close():
        nonlocal answer, receipts
        dropped['receipt'] += max(0, len(receipts) - 3)
        kept.extend(receipts[-3:])
        if answer is not None:
            kept.append(answer)
        answer, receipts = None, []

    for event in events:
        role = event['role']
        if role == 'tool':
            receipts.append(dict(event, text=event['text'][:RECEIPT_LIMIT], flags=[]))
            continue
        text, flags = clean(role, event['text'])
        if not text:
            dropped['injected'] += 1
            continue
        event = dict(event, text=text, flags=flags)
        if role == 'user':
            if answer is not None and answer.get('with_tool_call') and len(answer['text']) < 400:
                # 用户在执行途中插话，前一句只是进度。
                answer = None
                dropped['process'] += 1
            close()
            kept.append(event)
        else:
            dropped['process'] += answer is not None
            answer = event
    close()
    return kept, dropped


def verdict(rows):
    """不值得加工的会话只在清单里留原因。"""
    users = [r for r in rows if r['role'] == 'user']
    if not users:
        return 'no_user'
    if any(MARK in r['text'][:200] for r in users[:2]):
        return 'pipeline'
    if not any(r['role'] == 'assistant' for r in rows):
        return 'no_answer'
    # 中文一句短话往往就是决定，只跳过寒暄和单独的应答。
    if len(users) == 1 and (len(users[0]['text']) < 5 or FOLLOW_UP.fullmatch(users[0]['text'])):
        return 'trivial'
    return None


def chain(rows):
    """逐条累积的指纹，用于识别分叉会话开头沿用的历史。"""
    value, result = '', []
    for row in rows:
        if row['role'] != 'tool':
            value = digest([value, row['role'], ' '.join(row['text'].split())])
            result.append(value)
    return result


def inherited(rows, seen):
    """返回沿用的问答条数及来源会话。至少含一问一答才算分叉，相同开场白不算。"""
    count, parent = 0, None
    for n, value in enumerate(chain(rows), 1):
        if value not in seen:
            break
        count, parent = n, seen[value]
    return (count, parent) if count >= 2 else (0, None)


def job(client, args, kind):
    return Namespace(client=client, kind=kind, reader=None, source=None, input=None, session_root=None, project=None,
                     version=None, since=None, until=None, with_state=False, resolve_project=kind == 'memory' and client != 'codex',
                     include_subagents=kind == 'sessions', exclude_session=list(args.exclude_session), maintenance_thread=[],
                     reviewed=None, revision=None, summary=False, only_changes=False, baseline=None, window=None,
                     context='evidence', thread=None, reader_batch=None)


def _views(task, session_root, view):
    """取一份原件的全部窗口。"""
    one = Namespace(**dict(vars(task), session_root=session_root, context=view, window=None))
    events, gaps = [], set()
    while True:
        try:
            report = dialogue(one)
        except Failure as exc:
            if exc.code != 'dialogue_too_large' or one.window:
                raise
            one.window = 1
            continue
        events += [e for e in report['items'] if e['kind'] != 'user_command']
        gaps.update(set(warning_codes(report)) - {'compressed_twin', 'projection_only'})
        one.window = (report['coverage'].get('window') or {}).get('next_window')
        if not one.window:
            return events, gaps


def fetch(client, args, sid, copies):
    """文件和数据库只选一份为主。主来源缺失或有缺口时，再用另一份的问答补齐。"""
    task = job(client, args, 'sessions')
    task.session = sid
    usable = [c for c in copies if not c.get('empty_index') and c['role'] not in ('index_only', 'indexed_dialogue')]
    if not usable:
        raise Failure('index_only', '只有索引，没有可读的对话')
    merged, seen, gaps, failure = [], Counter(), set(), None
    for backend in ('file', 'sqlite'):
        if merged and not gaps:
            break
        counts, missing = Counter(), set()
        for copy in (c for c in usable if c['backend'] == backend):
            task.source = backend
            try:
                try:
                    events, found = _views(task, copy.get('path'), 'evidence' if not merged else 'dialogue')
                except Failure as exc:
                    # 工具返回里的可疑内容会让整次读取停止。只取问答时由 Reader 重新预检。
                    if exc.code != 'privacy_precheck_failed' or merged:
                        raise
                    events, found = _views(task, copy.get('path'), 'dialogue')
                    found = found | {'receipts_isolated'}
            except Failure as exc:
                failure = exc
                missing.add(exc.code)
                continue
            missing |= found
            for event in events:
                key = same_message(client, event)
                counts[key] += 1
                if counts[key] > seen[key]:
                    merged.append(event)
        seen |= counts
        gaps |= missing
    if not merged:
        raise failure or Failure('no_dialogue', '没有可见的问答')
    merged.sort(key=lambda e: e.get('timestamp') or '')
    return merged, gaps


def sessions(client, args, library, report, preview):
    task = job(client, args, 'sessions')
    changes.scope(task)
    task.since, task.until = args.since, args.until
    pages = changes.collect(task)
    # 有的客户端让子代理沿用主会话的 ID。先按类型拆开，再按 ID 归并，子代理只计数。
    children = Counter()
    for page in pages:
        for row in page['items']:
            if row.get('parent_session_id') or row.get('variant') == 'subagent':
                children[row.get('parent_session_id') or row['session_id']] += 1
        page['items'] = [r for r in page['items'] if not r.get('parent_session_id') and r.get('variant') != 'subagent']
    report['subagents'] += sum(children.values())
    meta = {row['session_id']: row for page in pages for row in page['items']}
    current, skipped, _ = changes.snapshot(task, pages, {})
    report['excluded'] += len(skipped)
    todo = {}
    for key, copies in current.items():
        sid = key.partition(':')[2]
        old = library.sessions.get(client + ':' + sid)
        if old and old['stamp'] == digest(copies):
            report['unchanged'] += 1
        else:
            todo[sid] = copies
    # 各会话互不依赖，读取可以并行。分叉要按开始时间对照，放在读取之后依次处理。
    with ThreadPoolExecutor(max_workers=6) as pool:
        loaded = {sid: pool.submit(fetch, client, args, sid, copies) for sid, copies in todo.items()}
    seen = {}
    for entry in library.sessions.values():
        if entry['client'] == client and entry['session_id'] not in todo and entry.get('file') and 'rows' not in entry:
            for value in chain(library.rows(entry['file'])):
                seen.setdefault(value, entry['session_id'])
    ready, now = [], datetime.now(timezone.utc)
    for sid, copies in todo.items():
        try:
            events, gaps = loaded[sid].result()
        except Failure as exc:
            # 单条会话不可读时记录原因，其余照常采集。
            report['errors'][exc.code] += 1
            continue
        first = next((e['timestamp'] for e in events if e.get('timestamp')), None)
        last = next((e['timestamp'] for e in reversed(events) if e.get('timestamp')), None)
        if last and instant(last, timezone.utc) > now - timedelta(minutes=IDLE_MINUTES):
            # 还在进行的会话下一轮再采，免得同一条会话反复提取。
            report['active'] += 1
            continue
        ready.append((str(first or meta[sid].get('created_at') or ''), sid, copies, events, gaps))
    for _, sid, copies, events, gaps in sorted(ready, key=lambda item: item[:2]):
        kept, dropped = turns(events)
        count, parent = inherited(kept, seen)
        for value in chain(kept):
            seen.setdefault(value, sid)
        if count:
            spoken = [n for n, row in enumerate(kept) if row['role'] != 'tool']
            kept = kept[spoken[count - 1] + 1:]
            dropped['inherited'] = count
        _store(client, library, report, preview, meta[sid], dict(
            stamp=digest(copies), branch='fork' if count else 'main', parent=parent, subagents=children[sid],
            gaps=sorted(gaps), dropped={k: v for k, v in dropped.items() if v}), kept)


def _store(client, library, report, preview, meta, entry, kept):
    sid = meta['session_id']
    stamps = [r['timestamp'] for r in kept if r.get('timestamp')] or [meta.get('created_at') or meta.get('updated_at')]
    entry.update(client=client, session_id=sid, project=project_name(meta.get('project')), directory=meta.get('project'),
                 title=meta.get('title'), started=stamps[0], ended=stamps[-1], skip=verdict(kept),
                 messages=sum(r['role'] != 'tool' for r in kept), chars=sum(len(r['text']) for r in kept))
    for name in ('process', 'inherited'):
        report[name] += entry['dropped'].get(name, 0)
    report['gaps'].update(entry['gaps'])
    if entry['skip']:
        report['skipped'][entry['skip']] += 1
    else:
        report['sessions'] += 1
        report['chars'] += entry['chars']
        entry['digest'] = digest([[r['role'], r['text']] for r in kept])
        entry['file'] = 'sources/sessions/%s/%s.jsonl' % (client, re.sub(r'[^\w-]', '_', sid))
        rows = []
        for n, r in enumerate(kept, 1):
            row = dict(client=client, session_id=sid, id='m%d' % n, seq=n, timestamp=r.get('timestamp'),
                       project=entry['project'], role=r['role'], kind='tool_result' if r['role'] == 'tool' else 'message',
                       text=r['text'], branch_type=entry['branch'], source_ref=r.get('record_ref'))
            optional = dict(parent_session_id=entry['parent'], flags=r['flags'], receipt=r.get('receipt'))
            row.update({k: v for k, v in optional.items() if v})
            rows.append(row)
        if preview:
            entry['rows'] = rows
        else:
            library.write_rows(entry['file'], rows)
    library.keep(library.sessions, client + ':' + sid, entry)


def natives(client, args, library, report, preview):
    """原生记忆按线程或事实文件各存一份。汇总和索引类文件是二次转述，不采。"""
    task = job(client, args, 'memory')
    changes.scope(task)
    pages = changes.collect(task)
    times = {}
    for row in (r for page in pages for r in page['items']):
        # 客户端会整批重写摘要文件，文件时间不代表内容更新。数据库给出来源时间时以它为准。
        native = row.get('source_updated_at') or row.get('generated_at')
        times[row['source_ref']] = (native is not None, str(native or row.get('mtime') or ''))
    current, skipped, _ = changes.snapshot(task, pages, {})
    report['excluded'] += len(skipped)
    start = instant(args.since) if args.since else None
    end = instant(args.until) if args.until else None
    wanted = {}
    for key, copies in current.items():
        copies = [c for c in copies if c['role'] not in ('index', 'instructions', 'activity', 'consolidated')]
        stamp = max((times[c['ref']] for c in copies), default=(False, ''))[1]
        if not copies or (start and (not stamp or instant(stamp) < start)) or (end and stamp and instant(stamp) >= end):
            continue
        name = client + ':' + key
        old = library.natives.get(name)
        if old and old['stamp'] == digest(copies):
            report['unchanged'] += 1
            continue
        wanted[name] = (key, copies, stamp)
    with ThreadPoolExecutor(max_workers=6) as pool:
        texts = {name: pool.submit(_native_text, client, args, value[0]) for name, value in wanted.items()}
    for name, (key, copies, stamp) in wanted.items():
        try:
            docs, sid = texts[name].result()
        except Failure as exc:
            report['errors'][exc.code] += 1
            continue
        if any(role == 'session_summary' for role, _, _ in docs):
            docs = [d for d in docs if d[0] != 'raw_extract']
        docs = [d for d in docs if d[2].strip()]
        if not docs:
            continue
        project = next((c['project'] for c in copies if c.get('project')), None)
        entry = dict(client=client, session_id=sid, stamp=digest(copies), project=project_name(project), updated=stamp,
                     chars=sum(len(text) for _, _, text in docs), digest=digest(docs),
                     file='sources/native/%s/%s.jsonl' % (client, digest(key)))
        lines = [dict(client=client, session_id=sid, id='n%d' % n, seq=n, timestamp=stamp, project=entry['project'],
                      role='memory', kind=role, version=version, text=_clip(text, 24000), source_ref=key)
                 for n, (role, version, text) in enumerate(docs, 1)]
        if preview:
            entry['rows'] = lines
        else:
            library.write_rows(entry['file'], lines)
        library.keep(library.natives, name, entry)
        report['natives'] += 1


def _native_text(client, args, key):
    task = job(client, args, 'memory')
    kind, _, value = key.partition(':')
    if kind == 'thread':
        task.source, task.thread = 'both', value
        report = read(task, 'memory', 'check', '--thread=' + value, '--include-text', '--limit', '200')
        docs = documents(task, report)
        return [(d['sources'][0].get('role'), d['sources'][0].get('version'), d['text']) for d in docs], value
    task.source = 'file'
    report = read(task, 'memory', 'read', '--path=' + value, '--max-chars', '100000')
    sid = next(((r.get('native_session') or {}).get('id') for r in report['items']), None)
    return [(r['role'], None, r.get('text') or '') for r in report['items']], sid


def run(args, library, preview):
    result = {}
    for client in args.clients:
        report = dict(sessions=0, natives=0, unchanged=0, active=0, excluded=0, subagents=0, process=0, inherited=0, chars=0,
                      skipped=Counter(), gaps=Counter(), errors=Counter())
        for part in (sessions, natives):
            if part is natives and client == 'antigravity':
                continue
            try:
                part(client, args, library, report, preview)
            except Failure as exc:
                report['errors'][exc.code] += 1
            if not preview:
                library.save()
        result[client] = {k: dict(v) if isinstance(v, Counter) else v for k, v in report.items()}
    return result
