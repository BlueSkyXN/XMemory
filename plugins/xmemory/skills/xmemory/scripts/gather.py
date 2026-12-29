"""P1 采集。纯程序：各端对话和原生记忆统一成 JSONL，去掉过程、注入和重复，不调用模型。"""
from argparse import Namespace
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re

import changes
from collection import CITATION, instant, same_message
from extraction import FOLLOW_UP, QUOTED, mixed_history
from library import GENERAL, digest, project_name
from model import MARK
from sources import (Failure, check_session, dialogue, documents, file_text, inventory, queued_prompt_ref, read,
                     session_reader_revision, warning_codes)

# 宿主写进用户消息的内容，不是用户说的话。
INJECTED = re.compile(
    r'<(system-reminder|environment_context|permissions instructions|developer_instructions|task-notification|'
    r'local-command-(?:stdout|stderr|caveat)|command-(?:message|name|args)|INSTRUCTIONS|user_shell_command|'
    r'subagent_notification|turn_aborted)\b[^>]*>.*?</\1>', re.S)
WRAPPER = re.compile(r'</?(?:pasted_content|userRequest)\b[^>]*>')
PASTE_BLOCK = re.compile(r'(<pasted_content\b[^>]*>.*?</pasted_content\b[^>]*>)', re.S)
REPORTED = re.compile(r'[（(](?:然后)?对方说[）)]|(?:以下是聊天记录|对方说)[：:]')
INTERRUPTED = re.compile(r'\[Request interrupted by user[^\]]*\]')
REPLY = re.compile(r'<send_user_message_question_reply>\s*(.*?)\s*</send_user_message_question_reply>', re.S)
ATTACHED = re.compile(r'\A\s*# Files (?:mentioned|pasted) by the user:?\s*\n(.*?)^## My request[^\n]*\n', re.S | re.M)
FENCE = re.compile(r'^(```|~~~)[^\n]*\n(.*?)^\1[ \t]*$', re.S | re.M)
USER_LIMIT, ANSWER_LIMIT, RECEIPT_LIMIT, CODE_LINES = 6000, 5000, 300, 12
RECEIPT_BUDGET = 3 * RECEIPT_LIMIT
IDLE_MINUTES = 30
NATIVE_CHARS = 24000
GATHER_VERSION = 2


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
    """只裁剪转贴和助手长输出，用户本人说的内容留到分段提取。"""
    flags = []
    if role == 'user':
        explicit_paste = '<pasted_content' in text or mixed_history(text)
        if explicit_paste or QUOTED.search(text):
            flags.append('pasted')
        text = WRAPPER.sub('', text)
    else:
        if CITATION.search(text):
            # 回答引用了旧记忆。内容可能是记忆的回声，不能当作新的独立依据。
            flags.append('from_memory')
        text = FENCE.sub(_code, CITATION.sub('', text))
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    if role == 'user' and not explicit_paste:
        return text, flags
    short = _clip(text, USER_LIMIT if role == 'user' else ANSWER_LIMIT)
    if short != text:
        flags.append('clipped')
    return short, flags


def user_parts(text):
    """同一条插话可同时含更正和转述。分开编号，保留同一原件位置。"""
    text = REPLY.sub(_reply, INTERRUPTED.sub('', INJECTED.sub('', text)))
    for part in PASTE_BLOCK.split(ATTACHED.sub(_files, text)):
        if not part.strip():
            continue
        mark = None if part.startswith('<pasted_content') else REPORTED.search(part)
        if mark and mark.start():
            yield clean('user', part[:mark.start()])
            part = '<pasted_content>' + part[mark.start():] + '</pasted_content>'
        yield clean('user', part)


def turns(events):
    """每轮保留用户的话、最后的回答和限长的短回执。中间进度只计数。"""
    kept, dropped = [], Counter()
    answer, receipts = None, []

    def close():
        nonlocal answer, receipts
        if receipts:
            # 沿用原有正文上限。优先保留首条和最近的完整回执，避免只看到末尾的成功。
            kept.append(receipts[0])
            room = RECEIPT_BUDGET - len(receipts[0]['text'])
            start = len(receipts)
            while start > 1:
                room -= len(receipts[start - 1]['text'])
                if room < 0:
                    break
                start -= 1
            kept.extend(receipts[start:])
            dropped['receipt'] += start - 1
        if answer is not None:
            kept.append(answer)
        answer, receipts = None, []

    for event in events:
        role = event['role']
        if role == 'tool':
            receipts.append(dict(event, text=event['text'][:RECEIPT_LIMIT], flags=[]))
            continue
        parts = user_parts(event['text']) if role == 'user' else [clean(role, event['text'])]
        visible = [dict(event, text=text, flags=flags) for text, flags in parts if text]
        if not visible:
            dropped['injected'] += 1
            continue
        if role == 'user':
            if answer is not None and answer.get('with_tool_call') and len(answer['text']) < 400:
                # 用户在执行途中插话，前一句只是进度。
                answer = None
                dropped['process'] += 1
            close()
            kept.extend(visible)
        else:
            dropped['process'] += answer is not None
            answer = visible[0]
    close()
    return kept, dropped


def verdict(rows, *, fork=False):
    """不值得加工的会话只在清单里留原因。"""
    users = [r for r in rows if r['role'] == 'user']
    if not users:
        return 'no_user'
    if any(MARK in r['text'][:200] for r in users[:2]):
        return 'pipeline'
    # 中文一句短话往往就是决定，只跳过寒暄和单独的应答。
    if not fork and len(users) == 1 and FOLLOW_UP.fullmatch(users[0]['text']):
        return 'trivial'
    return None


def source_time(stamp):
    if not isinstance(stamp, str) or not stamp:
        return None
    # 部分客户端用纳秒或 +0800。兼容 Python 3.9 的 fromisoformat。
    stamp = re.sub(r'([.,])(\d+)(?=Z|[+-]\d{2}:?\d{2}|$)', lambda m: '.' + (m[2] + '000000')[:6], stamp)
    stamp = re.sub(r'([+-]\d{2})(\d{2})$', r'\1:\2', stamp)
    try:
        return instant(stamp, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _bounds(args):
    return {key: source_time(value).isoformat() if value else None
            for key, value in (('since', args.since), ('until', args.until))}


def in_window(entry, args, library=None):
    """保存的整个来源必须落在本次范围内，避免把缓存中的其他时段送入模型。"""
    if not args.since and not args.until:
        return True
    if entry.get('time_unknown') or ('window' not in entry and 'ended' not in entry):
        return False
    start, end = source_time(args.since), source_time(args.until)
    first = source_time(entry.get('started') or entry.get('updated'))
    last = source_time(entry.get('ended') or entry.get('updated'))
    # 旧清单按展示顺序取首尾，排在回答前的回执可能更晚。
    if 'ended' in entry and not entry.get('time_bounds') and entry.get('file'):
        if library is None:
            return False
        rows = entry['rows'] if 'rows' in entry else library.rows(entry['file'])
        stamps = [source_time(row.get('timestamp')) for row in rows]
        if not stamps or not all(stamps):
            return False
        first, last = min(stamps), max(stamps)
    return bool(first and last and (not start or first >= start) and (not end or last < end))


def _window(events, args, gaps):
    if not args.since and not args.until:
        return events, Counter()
    start, end = source_time(args.since), source_time(args.until)
    selected, dropped = [], Counter()
    for event in events:
        stamp = source_time(event.get('timestamp'))
        if not stamp:
            gaps.add('time_unknown')
            dropped['time_unknown'] += 1
        elif (start and stamp < start) or (end and stamp >= end):
            dropped['outside_window'] += 1
        else:
            selected.append(event)
    return selected, dropped


def _directories(rows):
    return [p for row in rows for p in (row.get('projects') or [row.get('project')]) if p]


def _project(rows, extra=None):
    """只有各来源指向同一项目，才可按项目取材。同线程缺少路径的副本沿用已核实路径。"""
    paths = _directories(rows)
    if extra:
        paths.append(extra)
    names = {project_name(p).casefold() for p in set(paths)}
    return paths[0] if len(names) == 1 else None


def _selected(path, args):
    return not args.project or bool(path and project_name(path).casefold() in {p.casefold() for p in args.project})


def _child(client, row):
    return (row.get('variant') == 'subagent' or
            (client == 'antigravity' and row.get('parent_session_id')) or
            (client == 'codex' and (row.get('thread_source') in ('subagent', 'guardian_review') or
                                    (row.get('agent_path') or '').startswith('/root/'))))


def _workspace(path):
    """项目名供筛选，分叉判重另核对实际目录。Git 子目录和链接工作树共用主仓库根。"""
    if not path or not Path(path).root:
        return None
    try:
        path, home = Path(path).resolve(), Path.home()
        for folder in (path, *path.parents):
            if folder == home or not folder.name:
                break
            marker = folder / '.git'
            if marker.is_dir():
                return folder
            if marker.is_file():
                line = marker.read_text(encoding='utf-8').strip()
                if line.startswith('gitdir:'):
                    target = (folder / line[7:].strip()).resolve()
                    if target.parent.name == 'worktrees' and target.parent.parent.name == '.git':
                        return target.parent.parent.parent
                return folder
        return path
    except (OSError, RuntimeError, ValueError):
        return None


def _fork_stamp(stamp, parent, sid, roots):
    # 只重读旧版可能裁掉上下文或误认父线程的分叉，其他会话仍复用原指纹。
    if not parent:
        return stamp
    return digest([stamp, 'fork-v2', str(roots.get(sid)), str(roots.get(parent))])


def _prefixes(rows):
    """只在完整问答的边界判重，避免把相同问题后不同的回答截成孤立回答。"""
    value, turns_seen, has_question = '', 0, False
    for index, row in enumerate(rows):
        if row['role'] == 'tool':
            continue
        if 'clipped' in row.get('flags', ()):
            break
        value = digest([value, row['role'], row['text'], row.get('flags') or []])
        if row['role'] == 'user':
            has_question = True
        elif has_question:
            turns_seen += 1
            has_question = False
            yield index + 1, turns_seen, value


def _inherit(kept, seen, sid, started, parent):
    count, owner = 0, parent
    for end, pairs, value in _prefixes(kept):
        candidates = seen.get(value, {})
        # 原生父子关系优先。正文推断还须严格早于本会话且至少两轮吻合。
        if parent:
            if parent in candidates:
                count = end
        elif pairs >= 2 and started and end < len(kept):
            matches = [key for key, stamp in candidates.items() if key != sid and stamp and stamp < started]
            if len(matches) == 1:
                count, owner = end, matches[0]
    if count and count < len(kept) and kept[count]['role'] == 'user':
        # 前缀以完整回答结束。只从本分叉已筛选的问答中保留短答所依赖的上一句。
        reply = kept[count]['text']
        if FOLLOW_UP.fullmatch(reply) or (len(reply) <= 12 and (
                kept[count - 1]['text'].endswith(('?', '？')) or reply.startswith(('先别', '不对', '不要', '暂停', '取消')))):
            count -= 1
    return count, owner


def job(client, args, kind):
    return Namespace(client=client, kind=kind, reader=None, source=None, input=None, session_root=None, project=None,
                     version=None, since=None, until=None, with_state=False, resolve_project=kind == 'memory' and client != 'codex',
                     include_subagents=kind == 'sessions', exclude_session=list(args.exclude_session), maintenance_thread=[],
                     reviewed=None, revision=None, summary=False, only_changes=False, baseline=None, window=None,
                     context='evidence', thread=None, reader_batch=None)


def _views(task, session_root, view):
    """取一份原件的全部窗口。"""
    one = Namespace(**dict(vars(task), session_root=session_root, context=view, window=None))
    events, gaps, revision = [], set(), None
    while True:
        try:
            report = dialogue(one)
        except Failure as exc:
            if exc.code != 'dialogue_too_large' or one.window:
                raise
            one.window = 1
            continue
        session = report['session']
        if session['session_id'] != task.session and session['session_ref'] != task.session:
            raise Failure('source_mismatch', '读取到的会话与清单不一致')
        if _child(task.client, session):
            raise Failure('subagent', '该来源是子代理会话')
        if task.expected_project:
            actual = _project([session], task.expected_project)
            if not actual:
                raise Failure('project_mismatch', '原件工作区与会话清单不一致')
        window = report['coverage'].get('window') or {}
        if window:
            key = (window['digest'], window['count'], window['total_events'])
            if revision and key != revision:
                raise Failure('source_changed', '读取各段时原件发生变化')
            revision = key
            if window.get('next_window') != (one.window + 1 if one.window < window['count'] else None):
                raise Failure('invalid_window', '会话读取窗口不连续')
        for event in report['items']:
            if event['kind'] == 'user_command':
                continue
            # 大于单窗的同一条消息先按原偏移接回，避免把多个回答片段误判为过程。
            if event.get('window_fragment') and event.get('text_offset'):
                if (not events or events[-1]['record_ref'] != event['record_ref'] or
                        len(events[-1]['text']) != event['text_offset']):
                    raise Failure('invalid_window', '消息片段的身份或偏移不连续')
                events[-1]['text'] += event['text']
            else:
                events.append(event)
        gaps.update(set(warning_codes(report)) - {'compressed_twin', 'projection_only'})
        one.window = window.get('next_window')
        if not one.window:
            return events, gaps


def fetch(client, args, sid, copies):
    """文件和数据库只选一份为主。主来源缺失或有缺口时，再用另一份的问答补齐。"""
    task = job(client, args, 'sessions')
    task.expected_project = _project(copies) if args.project else None
    usable = [c for c in copies if not c.get('empty_index') and c['role'] not in ('index_only', 'indexed_dialogue')]
    if not usable:
        raise Failure('index_only', '只有索引，没有可读的对话')
    merged, seen, gaps, failure = [], Counter(), set(), None
    for backend in ('file', 'sqlite'):
        if merged and not gaps:
            break
        counts, missing, prior = Counter(), set(), Counter()
        originals = [c for c in usable if c['backend'] == backend]
        for copy in originals:
            task.source = backend
            task.session = copy['ref'] if backend == 'sqlite' else sid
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
                if exc.code in ('subagent', 'project_mismatch', 'memory_ineligible', 'excluded_session',
                                'privacy_precheck_failed', 'source_changed', 'source_mismatch', 'invalid_window'):
                    raise
                failure = exc
                missing.add(exc.code)
                continue
            missing |= found
            occurrences = Counter()
            for event in events:
                key = same_message(client, event)
                if len(originals) > 1:
                    # 同后端的迁移副本保留原始时间和记录 ID，不能仅按文字合并不同段的重复问答。
                    record = (key, event.get('timestamp'), event.get('record_id'), event.get('message_id'))
                    occurrences[record] += 1
                    if occurrences[record] <= prior[record]:
                        continue
                counts[key] += 1
                if counts[key] > seen[key]:
                    merged.append(event)
            prior |= occurrences
        seen |= counts
        gaps |= missing
    if not merged:
        raise failure or Failure('no_dialogue', '没有可见的问答')
    for event in merged:
        if not source_time(event.get('timestamp')):
            event['timestamp'] = None
            gaps.add('time_unknown')
    if all(e.get('timestamp') for e in merged):
        merged.sort(key=lambda e: source_time(e['timestamp']))
    return merged, gaps


# 客户端可能只启用一种存储，快速清单也只读文件头。这些告警不等于原件读取失败。
OPTIONAL = {'compressed_twin', 'file_metadata_partial', 'history_unavailable', 'source_unavailable',
            'memory_directory_missing', 'memory_database_missing', 'no_native_memory_store',
            'native_sqlite_sessions_unavailable', 'summary_different', 'summary_ambiguous', 'summary_unverified',
            'progress_unavailable', 'jobs_unavailable', 'partial_schema', 'empty_rollout_summary',
            'index_unavailable', 'creation_time_unknown', 'activity_time_unknown', 'revision_unknown',
            'state_unavailable', 'memory_mode_unknown', 'thread_metadata_missing'}


def _snapshot(task, pages, report):
    current, skipped, warnings = changes.snapshot(task, pages, {})
    report['excluded'] += len(skipped)
    report['gaps'].update(set(warnings) - {'file_metadata_partial', 'compressed_twin'})
    report['errors'].update(set(warnings) - OPTIONAL)
    if not warnings and not pages[-1]['coverage']['scan_complete']:
        report['errors']['incomplete_inventory'] += 1
    return current, skipped


def _block(library, kind, key):
    library.unavailable.add((kind, key))


def _eligibility(task, library, pages):
    # 只持久化客户端明确给出的资格。未知、临时排除和时间范围不改变上次的结论。
    modes = defaultdict(set)
    for page in pages:
        for row in page['items']:
            sid = row.get('thread_id') or row.get('session_id')
            if sid and row.get('memory_mode') in ('enabled', 'disabled', 'polluted'):
                modes[task.client + ':' + sid].add(row['memory_mode'])
    table = library.data.setdefault('ineligible', {})
    for name, values in modes.items():
        if values == {'enabled'}:
            table.pop(name, None)
        else:
            table[name] = 'polluted' if 'polluted' in values else 'disabled'
            _block(library, 's', name)


def exclude_descendants(task, library, links):
    """祖先可能已被时间筛走，仍须核对分叉中携带的父线程 ID。"""
    prefix = task.client + ':'
    children = defaultdict(set)
    for parent, sid in links:
        if parent and parent != sid:
            children[parent].add(sid)
    pending = []
    for parent in children:
        try:
            check_session(task, parent)
        except Failure:
            pending.append(parent)
            continue
        if (('s', prefix + parent) in library.unavailable or prefix + parent in library.data['ineligible']
                or library.sessions.get(prefix + parent, {}).get('skip') == 'pipeline'):
            pending.append(parent)
    while pending:
        for sid in children.pop(pending.pop(), ()):
            _block(library, 's', prefix + sid)
            pending.append(sid)


def _session_inventory(task, args, library, report):
    pages = changes.collect(task)
    _eligibility(task, library, pages)
    links = {(e['parent'], e['session_id']) for e in library.sessions.values()
             if e['client'] == task.client and e.get('parent')}
    children, agents, groups = Counter(), set(), defaultdict(list)
    for page in pages:
        for row in page['items']:
            sid = row['session_id']
            if _child(task.client, row):
                parent = row.get('parent_session_id')
                if sid != parent:
                    agents.add(sid)
                children[parent or sid] += 1
            else:
                groups[sid].append(row)
                if row.get('parent_session_id'):
                    links.add((row['parent_session_id'], sid))
    report['subagents'] += sum(children.values())
    for sid in agents:
        groups.pop(sid, None)
        _block(library, 's', task.client + ':' + sid)
    meta = {}
    for sid, rows in groups.items():
        try:
            check_session(task, sid)
        except Failure:
            report['excluded'] += 1
            _block(library, 's', task.client + ':' + sid)
            continue
        path = _project(rows)
        if not _selected(path, args):
            if not path:
                report['gaps']['project_unresolved'] += 1
            report['excluded'] += 1
            _block(library, 's', task.client + ':' + sid)
            continue
        # Codex 的活动清单可能只列当前段。按 Reader 指明的原件补齐其他段的身份和修订。
        missing = {p for r in rows for p in r.get('segment_sources', [])} - {r.get('source') for r in rows}
        if missing:
            local = Namespace(**dict(vars(task), source='file', since=None, until=None))
            parts = inventory(local, 'sessions', 'list', '--session=' + sid, '--include-subagents',
                              *('--root=' + p for p in sorted(missing)))
            extra = [r for page in parts for r in page['items']]
            if ({r.get('source') for r in extra} != missing or
                    any(r.get('session_id') != sid or _child(task.client, r) for r in extra)):
                report['errors']['segment_mismatch'] += 1
                _block(library, 's', task.client + ':' + sid)
                continue
            rows.extend(extra)
            path = _project(rows)
            if not _selected(path, args):
                if not path:
                    report['gaps']['project_unresolved'] += 1
                report['excluded'] += 1
                _block(library, 's', task.client + ':' + sid)
                continue
        parents = {r.get('parent_session_id') for r in rows} - {None, sid}
        links.update((parent, sid) for parent in parents)
        meta[sid] = dict(rows[0], project=path, directories=set(_directories(rows)),
                         parent=next(iter(parents)) if len(parents) == 1 else None,
                         segments=len({r['source'] for r in rows if r.get('segment_sources')} | missing))
    pages[0]['items'] = [row for sid in meta for row in groups[sid]]
    for page in pages[1:]:
        page['items'] = []
    current, skipped = _snapshot(task, pages, report)
    for key in skipped:
        _block(library, 's', task.client + ':' + key.partition(':')[2])
    exclude_descendants(task, library, links)
    for key in list(current):
        name = task.client + ':' + key.partition(':')[2]
        if ('s', name) in library.unavailable or name in library.data['ineligible']:
            _block(library, 's', name)
            report['excluded'] += 1
            del current[key]
    return current, meta, children, links


def _previous_reader_rows(library, old, reader, stamp):
    """只比较未变原件在两版读取器下的结果。调用方先确认旧材料仍在本轮选区。"""
    if (reader and old.get('reader_revision') != reader and old.get('stamp') == stamp
            and old.get('file') and library.file(old['file']).is_file()):
        return library.rows(old['file'])
    return None


def sessions(client, args, library, report, preview):
    task = job(client, args, 'sessions')
    changes.scope(task)
    task.since, task.until = args.since, args.until
    current, meta, children, links = _session_inventory(task, args, library, report)
    reader = session_reader_revision(task)
    bounds = _bounds(args)
    workspaces = {path: _workspace(path) for path in {p for row in meta.values() for p in row['directories']}}
    roots = {}
    for sid, row in meta.items():
        # 同一会话的文件和数据库可能记录了不同目录，无法唯一归属时不据正文推断分叉。
        candidates = {workspaces[p] for p in row['directories']}
        roots[sid] = candidates.pop() if len(candidates) == 1 else None
    library.session_roots[client] = roots
    todo = {}
    for key, copies in current.items():
        sid = key.partition(':')[2]
        name = client + ':' + sid
        old = library.sessions.get(name)
        stamp = digest([GATHER_VERSION, copies, meta[sid]['parent'], project_name(meta[sid]['project'])])
        if (old and old.get('stamp') == _fork_stamp(stamp, old.get('parent'), sid, roots) and not old.get('gaps')
                and (old.get('skip') or library.file(old['file']).is_file())):
            if not in_window(old, args, library):
                previous = old.get('window')
                # 原件虽未变，移动窗口也可能选中新消息。点读确认有新增后再报告冲突。
                extends = previous and (
                    (previous['since'] and (not bounds['since'] or source_time(bounds['since']) < source_time(previous['since']))) or
                    (previous['until'] and (not bounds['until'] or source_time(bounds['until']) > source_time(previous['until']))))
                if not extends:
                    report['skipped']['window_conflict'] += 1
                    _block(library, 's', name)
                    continue
            elif ((not old.get('window') or old['window'] == bounds)
                  and (not reader or old.get('reader_revision') == reader)
                  and (not old.get('dropped', {}).get('receipt') or old.get('receipt_budget') == RECEIPT_BUDGET)):
                report['unchanged'] += 1
                old['subagents'] = children[sid]
                continue
        todo[sid] = (copies, stamp)
    with ThreadPoolExecutor(max_workers=6) as pool:
        loaded = {sid: pool.submit(fetch, client, args, sid, item[0]) for sid, item in todo.items()}
    ready, now = [], datetime.now(timezone.utc)
    for sid, future in loaded.items():
        name = client + ':' + sid
        try:
            events, gaps = future.result()
        except Failure as exc:
            _block(library, 's', name)
            if exc.code == 'subagent':
                report['subagents'] += 1
            else:
                report['errors'][exc.code] += 1
            continue
        links.update((e['parent_session_id'], sid) for e in events if e.get('parent_session_id'))
        stamps = [source_time(e['timestamp']) for e in events if e.get('timestamp')]
        original_start, last = min(stamps, default=None), max(stamps, default=None)
        if last and last > now - timedelta(minutes=IDLE_MINUTES):
            report['active'] += 1
            _block(library, 's', name)
            continue
        # 判定防回流要先看会话开头，不能因时间下界移除标记。
        pipeline = any(e['role'] == 'user' and MARK in e['text'][:200] for e in events)
        selected, dropped = _window(events, args, gaps)
        old = library.sessions.get(name)
        if not selected:
            report['gaps'].update(gaps)
            # 窗口内可能只有用户插话。旧读取器看不到它时，不会进入后面的 _store。
            previous = None
            if reader and old and in_window(old, args, library):
                stamp = _fork_stamp(todo[sid][1], old.get('parent'), sid, roots)
                previous = _previous_reader_rows(library, old, reader, stamp)
            if previous and any(map(queued_prompt_ref, previous)):
                report['errors']['reader_incompatible'] += 1
            else:
                report['skipped']['outside_window'] += 1
            _block(library, 's', name)
            continue
        if old and old.get('file') and not in_window({'window': None, **old}, args, library):
            # 无法把未选择的旧正文写入本轮材料，也不能用局部数据覆盖历史。
            report['errors']['window_conflict'] += 1
            _block(library, 's', name)
            continue
        info = meta[sid]
        # 索引可能没有 thread_source 和父线程，点读原件时才能核实。
        parents = {e.get('parent_session_id') for e in events} | {info['parent']}
        parents -= {None, sid}
        if len(parents) > 1:
            gaps.add('parent_conflict')
        entry = dict(stamp=todo[sid][1], window=bounds if dropped else None, subagents=children[sid],
                     time_unknown=any(not e.get('timestamp') for e in selected), gaps=sorted(gaps),
                     segments=info['segments'], parent=next(iter(parents)) if len(parents) == 1 else None)
        if reader:
            entry['reader_revision'] = reader
        kept, removed = turns(selected)
        # 保留曾按额度裁剪的标记。换版时省略数恰好归零，P2 也能区分旧的未标记指纹。
        if removed['receipt'] or (old and old.get('receipt_budget')):
            entry['receipt_budget'] = RECEIPT_BUDGET
        dropped.update(removed)
        if dropped['outside_window'] or dropped['time_unknown']:
            info['title'] = None
        ready.append((original_start, sid, kept, dropped, entry, pipeline))

    # 原件可能补充清单缺失的父线程信息。写入任何分叉前再次核对整条祖先链。
    exclude_descendants(task, library, links)
    # 首次命中同一项目时才查旧正文。更新较早会话不能把后面的会话当成祖先。
    needed = {roots[sid] for _, sid, *_ in ready} - {None}
    seen = defaultdict(lambda: defaultdict(dict))
    for old in library.sessions.values():
        if (old['client'] != client or old['session_id'] not in meta or old['session_id'] in todo
                or not old.get('file') or old.get('window') or old.get('parent') or old['project'] == GENERAL
                or roots[old['session_id']] not in needed
                or not in_window(old, args, library) or ('s', client + ':' + old['session_id']) in library.unavailable):
            continue
        for _, _, value in _prefixes(library.rows(old['file'])):
            seen[old['project'], roots[old['session_id']]][value][old['session_id']] = source_time(old['started'])
    for start, sid, kept, dropped, entry, pipeline in sorted(
            ready, key=lambda item: (item[0] or now, bool(item[4]['parent']), item[1])):
        if ('s', client + ':' + sid) in library.unavailable:
            report['excluded'] += 1
            continue
        project = project_name(meta[sid]['project'])
        if project != GENERAL and roots[sid] and not entry['window'] and not pipeline and not verdict(kept):
            history = seen[project, roots[sid]]
            count, parent = _inherit(kept, history, sid, start, entry['parent'])
            if count:
                dropped['inherited'] = sum(r['role'] != 'tool' for r in kept[:count])
                kept = kept[count:]
                entry['parent'] = parent
            if not entry['parent']:
                for _, _, value in _prefixes(kept):
                    history[value][sid] = start
        entry['stamp'] = _fork_stamp(entry['stamp'], entry['parent'], sid, roots)
        entry.update(branch='fork' if entry['parent'] else 'main', dropped={k: v for k, v in dropped.items() if v})
        _store(client, library, report, preview, meta[sid], entry, kept, pipeline)


def _store(client, library, report, preview, meta, entry, kept, pipeline):
    sid = meta['session_id']
    old = library.sessions.get(client + ':' + sid, {})
    previous = _previous_reader_rows(library, old, entry.get('reader_revision'), entry['stamp'])
    if previous is not None:
        # sessions 已用请求边界确认旧材料全部在范围内。window 只记录实际裁剪，
        # 旧读取器漏掉窗口外的插话也会让它变空，不能据此放弃核对窗口内的依据。
        required = {ref for row in previous if (ref := queued_prompt_ref(row))}
        if required and not required.issubset(map(queued_prompt_ref, kept)):
            report['errors']['reader_incompatible'] += 1
            _block(library, 's', client + ':' + sid)
            return
    stamps = [r['timestamp'] for r in kept if r.get('timestamp')]
    fallback = meta.get('created_at') or meta.get('updated_at')
    entry.update(client=client, session_id=sid, project=project_name(meta.get('project')), directory=meta.get('project'),
                 time_bounds=True, started=min(stamps, key=source_time, default=fallback), ended=max(stamps, key=source_time, default=fallback),
                 title=meta.get('title'), skip='pipeline' if pipeline else verdict(kept, fork=bool(entry['parent'])),
                 messages=sum(r['role'] != 'tool' for r in kept), chars=sum(len(r['text']) for r in kept))
    for name in ('process', 'inherited'):
        report[name] += entry['dropped'].get(name, 0)
    report['gaps'].update(entry['gaps'])
    if entry['skip']:
        report['skipped'][entry['skip']] += 1
    else:
        report['sessions'] += 1
        report['chars'] += entry['chars']
        filename = sid if re.fullmatch(r'[\w-]+', sid) else digest(sid)
        entry['file'] = 'sources/sessions/%s/%s.jsonl' % (client, filename)
        rows = []
        for n, r in enumerate(kept, 1):
            row = dict(client=client, session_id=sid, id='m%d' % n, seq=n, timestamp=r.get('timestamp'),
                       project=entry['project'], role=r['role'], kind='tool_result' if r['role'] == 'tool' else 'message',
                       text=r['text'], branch_type=entry['branch'],
                       source_ref=r['source_ref'] if entry['segments'] else r['record_ref'])
            optional = dict(parent_session_id=entry['parent'], flags=r['flags'], receipt=r.get('receipt'))
            row.update({k: v for k, v in optional.items() if v})
            rows.append(row)
        entry['digest'] = digest([entry['title'], entry['gaps'], rows])
        if preview:
            entry['rows'] = rows
        elif previous != rows or old.get('file') != entry['file']:
            library.write_rows(entry['file'], rows)
    library.keep(library.sessions, client + ':' + sid, entry)


def _native_text(client, args, key, sources):
    task = job(client, args, 'memory')
    kind, _, value = key.partition(':')
    if kind == 'thread':
        task.source, task.thread = 'both', value
        report = read(task, 'memory', 'check', '--thread=' + value, '--include-text', '--limit', '200')
        if not report['coverage'].get('includes_text'):
            raise Failure('incomplete_text', '读取器没有返回原生摘要')
        rows = report['items']
        if {r['source_ref']: r.get('sha256') for r in rows} != sources:
            raise Failure('source_changed', '原生摘要在盘点后发生变化')
        if any(not isinstance(r.get('text'), str) for r in rows):
            raise Failure('incomplete_text', '部分摘要未通过预检')
        docs = documents(task, report)
        return [(d['sources'][0]['role'], d['sources'][0].get('version'), d['text']) for d in docs], value
    task.source = 'file'
    item, text = file_text(task, value)
    if item['sha256'] != sources[value]:
        raise Failure('source_changed', '记忆文件在盘点后发生变化')
    sid = (item.get('native_session') or {}).get('id')
    check_session(task, sid)
    if args.exclude_session and not sid:
        raise Failure('exclusion_unresolved', '无法核实记忆文件所对应的会话')
    return [(item['role'], None, text)], sid


def _native_blocked(library, client, sid):
    name = client + ':' + (sid or '')
    return (('s', name) in library.unavailable or name in library.data['ineligible']
            or library.sessions.get(name, {}).get('skip') == 'pipeline')


def _summary_coverage(rows):
    """只有逐版可确认的会话摘要来源时间能证明覆盖范围，生成或重写时间不作依据。"""
    versions = defaultdict(list)
    for row in rows:
        if row['role'] == 'session_summary':
            times = versions[row.get('version')]
            stamp = source_time(row.get('source_updated_at'))
            if stamp:
                times.append(stamp)
    if not versions or not all(versions.values()):
        return None
    return min(min(times) for times in versions.values()).isoformat()


def natives(client, args, library, report, preview):
    """原生记忆按线程或事实文件各存一份。汇总和索引类文件是二次转述，不采。"""
    task = job(client, args, 'memory')
    changes.scope(task)
    # 仅在有索引时让 Reader 复核原生摘要的线程资格和工作区。无索引时保留已确认的失格状态。
    has_state = client == 'codex' and any(
        p.stem[6:].isdigit() for p in (Path.home() / '.codex').glob('state_*.sqlite'))
    pages = changes.collect(Namespace(**dict(vars(task), with_state=has_state)))
    _eligibility(task, library, pages)
    source_rows = {r['source_ref']: r for page in pages for r in page['items']}
    # 文件清单没有 frontmatter 中的会话 ID，点读后再按原生身份执行排除。
    if client != 'codex':
        task.exclude_session = []
    current, skipped = _snapshot(task, pages, report)
    for key in skipped:
        _block(library, 'n', client + ':' + key)
    wanted = {}
    for key, copies in current.items():
        copies = [c for c in copies if c['role'] not in ('index', 'instructions', 'activity', 'consolidated')]
        if not copies:
            continue
        name = client + ':' + key
        old = library.natives.get(name)
        sid = key.partition(':')[2] if key.startswith('thread:') else (old or {}).get('session_id')
        linked = library.sessions.get(client + ':' + (sid or ''), {})
        path = _project(copies, linked.get('directory'))
        if not _selected(path, args) or _native_blocked(library, client, sid):
            if args.project and not path:
                report['gaps']['project_unresolved'] += 1
            _block(library, 'n', name)
            report['excluded'] += 1
            continue
        rows = [source_rows[c['ref']] for c in copies]
        # 整批重写的文件使用已核实的同版 SQL 时间。不同版本均须落在本次范围。
        times = {r.get('version'): r.get('source_updated_at') or r.get('generated_at')
                 for r in rows if r.get('source_updated_at') or r.get('generated_at')}
        stamps = [(times.get(r.get('version')) if r.get('comparison') == 'matched' else None)
                  or r.get('source_updated_at') or r.get('generated_at') or r.get('mtime') for r in rows]
        stamps = [t if source_time(t) else None for t in stamps]
        if not all(stamps):
            report['gaps']['time_unknown'] += 1
        eligible = [in_window(dict(updated=t, window=None), args) for t in stamps]
        if not all(eligible):
            if any(eligible):
                report['gaps']['mixed_native_window'] += 1
            report['skipped']['outside_window'] += 1
            _block(library, 'n', name)
            continue
        stamp = max(filter(None, stamps), default=None, key=source_time)
        coverage = _summary_coverage(rows)
        sources = {r['source_ref']: r.get('sha256') for r in rows}
        revision = digest([GATHER_VERSION, copies, sources, stamps, project_name(path)])
        if old and old.get('stamp') == revision and library.file(old['file']).is_file():
            try:
                check_session(job(client, args, 'memory'), sid)
                if args.exclude_session and not sid:
                    raise Failure('exclusion_unresolved', '无法确认原生来源是否属于排除会话')
            except Failure:
                _block(library, 'n', name)
                report['excluded'] += 1
                continue
            if old.get('has_summary'):
                old['coverage_until'] = coverage
            report['unchanged'] += 1
            continue
        wanted[name] = (key, sources, path, stamp, revision, stamps, coverage)
    with ThreadPoolExecutor(max_workers=6) as pool:
        texts = {name: pool.submit(_native_text, client, args, value[0], value[1]) for name, value in wanted.items()}
    for name, (key, _, path, stamp, revision, stamps, coverage) in wanted.items():
        try:
            docs, sid = texts[name].result()
        except Failure as exc:
            _block(library, 'n', name)
            if exc.code in ('excluded_session', 'exclusion_unresolved', 'memory_ineligible'):
                report['excluded'] += 1
            else:
                report['errors'][exc.code] += 1
            continue
        # 同版原始提取可能包含摘要未写的条件。只有全文一致才合并。
        summaries = {(version, text) for role, version, text in docs if role == 'session_summary'}
        docs = [d for d in docs if d[2].strip() and not (d[0] == 'raw_extract' and d[1:] in summaries)]
        linked = library.sessions.get(client + ':' + (sid or ''), {})
        if path and linked.get('directory') and project_name(path).casefold() != linked['project'].casefold():
            report['gaps']['project_unresolved'] += 1
            _block(library, 'n', name)
            report['excluded'] += 1
            continue
        if not docs or _native_blocked(library, client, sid) or any(MARK in d[2] for d in docs):
            _block(library, 'n', name)
            report['excluded'] += 1
            continue
        entry = dict(client=client, session_id=sid, stamp=revision, project=project_name(path), updated=stamp,
                     window=None, time_unknown=not all(stamps), started=min(filter(None, stamps), default=None, key=source_time),
                     chars=sum(len(text) for _, _, text in docs), has_summary=any(d[0] == 'session_summary' for d in docs),
                     file='sources/native/%s/%s.jsonl' % (client, digest(key)))
        if entry['has_summary']:
            entry['coverage_until'] = coverage
        lines = []
        for role, version, text in docs:
            for offset in range(0, len(text), NATIVE_CHARS):
                n = len(lines) + 1
                lines.append(dict(client=client, session_id=sid, id='n%d' % n, seq=n, timestamp=stamp,
                                  project=entry['project'], role='memory', kind=role, version=version,
                                  text=text[offset:offset + NATIVE_CHARS], source_ref=key, text_offset=offset))
        entry['digest'] = digest(lines)
        if preview:
            entry['rows'] = lines
        else:
            library.write_rows(entry['file'], lines)
        library.keep(library.natives, name, entry)
        report['natives'] += 1


def run(args, library, preview):
    result = {}
    if not hasattr(library, 'unavailable'):
        library.unavailable = set()
    for client in args.clients:
        report = dict(sessions=0, natives=0, unchanged=0, active=0, excluded=0, subagents=0, process=0, inherited=0, chars=0,
                      skipped=Counter(), gaps=Counter(), errors=Counter())
        for part in (sessions, natives):
            if part is natives and (client == 'antigravity' or getattr(args, 'sessions_only', False)):
                continue
            try:
                part(client, args, library, report, preview)
            except Failure as exc:
                _block(library, 's' if part is sessions else 'n', client)
                report['errors'][exc.code] += 1
            if not preview:
                library.save()
        result[client] = {k: dict(v) if isinstance(v, Counter) else v for k, v in report.items()}
    return result


def report_collisions(library, gathered):
    """按后续加工实际选中的会话统计同名项目。只报数量，不把工作区路径带进报告。"""
    cached = {}
    projects, roots = defaultdict(set), defaultdict(set)
    for entry in library.sessions.values():
        if entry['project'] == GENERAL:
            continue
        client, sid = entry['client'], entry['session_id']
        current = library.session_roots.get(client, {})
        if sid in current:
            # 本轮有多个候选目录时根为 None，不能靠缓存中的单个路径猜测。
            root = current[sid]
        else:
            path = entry.get('directory')
            if not isinstance(path, str):
                continue
            if path not in cached:
                cached[path] = _workspace(path)
            root = cached[path]
        if root:
            name = entry['project'].casefold()
            roots[name].add(root)
            projects[client].add(name)
    for client, names in projects.items():
        collisions = sum(len(roots[name]) > 1 for name in names)
        if collisions:
            gathered[client]['gaps']['project_name_collision'] = collisions
