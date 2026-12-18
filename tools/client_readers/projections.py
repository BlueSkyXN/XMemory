"""原生 SQL 历史、只含元数据的索引和明确提供的材料。正文交回统一事件预检。"""
from collections import defaultdict
from copy import copy
import json
from pathlib import Path
import sqlite3

from . import portable
from . import sessions as api
from .common import (MEDIA_PLACEHOLDER, ReaderError, columns, database, epoch, iso, scrub)
from .native_memory import latest_db, state_rows


def _item(client, variant, sid, path, *, project=None, title=None, created=None, updated=None, **fields):
    return api.summary(client, variant, sid, path, title=title, title_origin='native' if title else None,
                       project=project, projects=[project] if project else [], created_at=iso(created),
                       updated_at=iso(updated), last_message_at=None, dialogue_time_status='not_checked',
                       metadata_scan='session_table', backend='sqlite', **fields)


def codex_items(path, args, warnings, *, state=None, segments=None):
    """索引的 id 是逻辑线程，历史库的 thread_id 实为物理 rollout_id。"""
    sid = args.session.split(':')[-1] if args.session else None
    if state is None:
        state = {}
    by_segment = dict(segments or {})
    for logical, meta in state.items():
        ids = api.rollout_ids(Path(meta.get('rollout_path') or ''))
        if ids and ids['thread'] == logical and ids['segment']:
            if by_segment.get(ids['segment'], logical) != logical:
                raise ReaderError('ambiguous_segment: 线程与分段归属冲突')
            by_segment[ids['segment']] = logical
    if path.name.startswith('state_'):
        ids = list(state)
        variant = 'state'
    else:
        variant = 'history'
        with database(path) as db:
            columns(db, 'thread_items', ['thread_id', 'turn_id', 'item_id', 'rollout_ordinal',
                                          'created_at_ms', 'item_json'])
            has_index = db.execute("SELECT 1 FROM sqlite_master WHERE name='thread_history_projection_state'").fetchone()
            if has_index:
                columns(db, 'thread_history_projection_state', ['thread_id'])
            table = 'thread_history_projection_state' if has_index else 'thread_items'
            if sid:
                keys = {sid} | {k for k, owner in by_segment.items() if owner == sid}
                ids = [k for k in sorted(keys) if db.execute(
                    f'SELECT 1 FROM {table} WHERE thread_id=? LIMIT 1', (k,)).fetchone()]
            else:
                ids = [r[0] for r in db.execute(f'SELECT DISTINCT thread_id FROM {table}')]
    for key in ids:
        if not portable.identifier(key):
            warnings.append('invalid_history_id')
            continue
        logical = by_segment.get(key, key)
        meta = state.get(logical, {})
        if 'subagent' in str(meta.get('source', '')).lower() and not (sid or args.include_subagents):
            continue
        if args.project and not meta.get('cwd'):
            warnings.append('history_project_unknown: 部分分段无法确认项目')
        row = _item('codex', variant, logical, path, title=meta.get('title'), project=meta.get('cwd'),
                    created=meta.get('created_at_ms') or meta.get('created_at'),
                    updated=meta.get('updated_at_ms') or meta.get('updated_at'),
                    memory_mode=meta.get('memory_mode') or 'unknown', archived=meta.get('archived'),
                    rollout_id=key, id_origin='thread_index' if meta else 'rollout_id',
                    representation='index_only' if variant == 'state' else 'paginated_items')
        row['session_ref'] = f'codex:{variant}:{key}'
        yield row


def _step_path(index, sid):
    from .clients.antigravity import UUID
    if not isinstance(sid, str) or not UUID.fullmatch(sid):
        return None
    path = index.parent / 'conversations' / (sid + '.db')
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        return None
    return path


def indexed_items(client, db, path, args, warnings):
    sid = args.session.split(':')[-1] if args.session else None
    if client == 'workbuddy':
        names = columns(db, 'sessions', ['id', 'cwd', 'title', 'created_at', 'updated_at'])
        title = "coalesce(nullif(custom_title,''),title)" if 'custom_title' in names else 'title'
        sql = f'SELECT id,cwd,{title},created_at,updated_at FROM sessions WHERE 1=1'
        if 'deleted_at' in names:
            sql += ' AND deleted_at IS NULL'
        if sid:
            sql += ' AND id=?'
        for key, cwd, title, created, updated in db.execute(sql, (sid,) if sid else ()):
            yield _item(client, 'workbuddy-index', key, path, project=cwd, title=title, created=created,
                        updated=updated, representation='index_only')
    else:
        from .clients.antigravity import workspace_paths
        fields = ['conversation_id', 'workspace_uris', 'parent_conversation_id', 'title', 'last_modified_time']
        names = columns(db, 'conversation_summaries', fields)
        if 'step_count' in names:
            fields.append('step_count')
        sql = 'SELECT ' + ','.join(fields) + ' FROM conversation_summaries'
        if sid:
            sql += ' WHERE conversation_id=?'
        # 指定索引文件时只读该库。默认目录按会话优先选步骤库，FTS 引用可单独回查。
        steps = not args.root and not (args.session or '').startswith('antigravity:fts:')
        for key, uris, parent, title, updated, *count in db.execute(sql, (sid,) if sid else ()):
            if parent and not (args.include_subagents or sid):
                continue
            projects = workspace_paths(uris, 'conversation_summaries', warnings)
            step = _step_path(path, key) if steps else None
            row = _item(client, 'steps' if step else 'fts', key, step or path,
                        project=projects[0] if projects else None, title=title, updated=updated,
                        parent_session_id=parent, representation='step_dialogue' if step else 'indexed_dialogue')
            if step and count:
                row['step_count'] = count[0]
            row['projects'] = projects
            yield row


def _codex_events(s, db, warnings):
    key = s['rollout_id']
    fields = ['turn_id', 'item_id', 'rollout_ordinal', 'created_at_ms', portable.bounded('item_json')]
    sql = 'SELECT ' + ','.join(fields) + ' FROM thread_items WHERE thread_id=? ORDER BY rollout_ordinal, item_id'
    found = False
    for turn, uid, ordinal, stamp, raw in db.execute(sql, (key,)):
        found = True
        loc = f'thread_items/{key}/{ordinal}'
        if raw is None:
            warnings.append('oversized_or_invalid_record: ' + loc)
            continue
        obj = api.json_object(raw, loc, warnings)
        if obj is None:
            continue
        kind = obj.get('type')
        if kind == 'reasoning' or obj.get('channel') == 'analysis':
            continue
        if obj.get('id', uid) != uid:
            warnings.append('history_identity_mismatch: ' + loc)
            continue
        def emit(role, text, category='message', suffix='', **extra):
            return api.event(s, loc + suffix, role, text, kind=category, native_id=uid, record_id=uid,
                             stamp=stamp, turn_id=turn, native_session_id=key, project=s['project'], **extra)
        if kind == 'userMessage' and isinstance(obj.get('content'), list):
            for n, piece in enumerate(obj['content']):
                part = f'/block:{n}'
                if not isinstance(piece, dict):
                    warnings.append('invalid_shape: ' + loc + part)
                elif piece.get('type') == 'text' and isinstance(piece.get('text'), str):
                    from .clients.codex import user_text_parts
                    for suffix, role, category, text in user_text_parts(piece['text'], None):
                        yield emit(role, text, category, part + suffix)
                elif piece.get('type') in ('image', 'localImage', 'audio', 'file', 'localFile'):
                    yield emit('user', MEDIA_PLACEHOLDER, 'attachment', part)
                elif piece.get('type') in ('skill', 'mention') and isinstance(piece.get('name'), str):
                    yield emit('user', piece['name'], 'attachment', part)
                else:
                    warnings.append('unsupported_body: ' + loc + part)
        elif kind in ('agentMessage', 'plan') and isinstance(obj.get('text'), str):
            phase = obj.get('phase')
            if phase not in (None, 'final_answer', 'finalAnswer', 'commentary'):
                warnings.append('unsupported_phase: ' + loc)
                continue
            category = 'commentary' if phase == 'commentary' or kind == 'plan' else 'message'
            yield emit('assistant', obj['text'], category, phase=phase)
        elif kind in ('commandExecution', 'mcpToolCall', 'dynamicToolCall', 'webSearch', 'collabAgentToolCall',
                      'fileChange', 'functionCallOutput'):
            tool = obj.get('tool') or obj.get('name') or kind
            call, result = {
                'commandExecution': ('command', 'aggregatedOutput'), 'mcpToolCall': ('arguments', 'result'),
                'dynamicToolCall': ('arguments', 'contentItems'), 'webSearch': ('query', 'results'),
                'collabAgentToolCall': ('prompt', 'agentsStates'), 'fileChange': ('changes', None),
                'functionCallOutput': (None, 'output')}[kind]
            if call and obj.get(call) is not None:
                yield emit('assistant', obj[call], 'tool_call', '/call', name=tool, call_id=uid)
            output = obj.get(result) if result else None
            if output is None:
                output = obj.get('error')
            if output is not None or obj.get('status') is not None:
                item = emit('tool', output if output is not None else '', 'tool_result', '/result',
                            name=tool, call_id=uid)
                item.update(scrub(dict(status=obj.get('status'), exit_code=obj.get('exitCode'))))
                yield item
        elif kind in ('imageView', 'imageGeneration'):
            yield emit('tool', MEDIA_PLACEHOLDER, 'attachment')
        elif kind in ('enteredReviewMode', 'exitedReviewMode') and isinstance(obj.get('review'), str):
            yield emit('context', obj['review'], 'system_message')
        elif kind in ('contextCompaction', 'subAgentActivity'):
            yield emit('context', kind, 'system_message')
        else:
            warnings.append('unsupported_body: ' + loc)
    if not found:
        warnings.append('history_not_indexed: 当前分段没有可读的历史条目，请核对 rollout 文件')


def _fts_events(s, db, warnings):
    """索引中的偏移是 UTF-8 字节。不能还原完整工具记录或逐步时间。"""
    keys = ['chunk_index', 'user_body', 'agent_body', 'user_step_byte_offsets', 'agent_step_byte_offsets']
    columns(db, 'conversations_fts', keys + ['conversation_id'])
    sql = ('SELECT chunk_index,' + ','.join(portable.bounded(k) for k in keys[1:3]) +
           ',user_step_byte_offsets,agent_step_byte_offsets FROM conversations_fts '
           'WHERE conversation_id=? ORDER BY CAST(chunk_index AS INTEGER)')
    found = False
    for chunk, user, agent, users, agents in db.execute(sql, (s['session_id'],)):
        found = True
        events = []
        for role, text, offsets in (('user', user, users), ('assistant', agent, agents)):
            if text == '':
                continue
            try:
                data = text.encode('utf-8')
                points = json.loads(offsets)
                if not isinstance(points, list) or not points or points[0][1] != 0:
                    raise ValueError
                blocks = []
                for n, (step, start) in enumerate(points):
                    end = points[n+1][1] if n+1 < len(points) else len(data)
                    if not (type(step) is int and type(start) is int and type(end) is int
                            and step >= 0 and 0 <= start <= end <= len(data)):
                        raise ValueError
                    block = data[start:end].decode('utf-8').removesuffix('\n')
                    if block:
                        blocks.append((step, role, block))
                events.extend(blocks)
            except (TypeError, ValueError, IndexError, AttributeError, KeyError):
                warnings.append('invalid_fts_chunk: ' + str(chunk))
        for step, role, text in sorted(events):
            loc = f'conversations_fts/{chunk}/{role}/{step}'
            from .clients.antigravity import user_parts
            parts = user_parts(text, loc, warnings) if role == 'user' else [('', role, 'message', text)]
            for suffix, author, kind, body in parts:
                yield api.event(s, loc + suffix, author, body, kind=kind, record_id=str(step),
                                native_session_id=s['session_id'], project=s['project'])
    if not found:
        warnings.append('dialogue_not_indexed: 请核对原始 transcript')


def _supplied_items(client, args, warnings):
    path, source = portable.input_path(args)
    grouped = {}
    sid = args.session.split(':')[-1] if args.session else None
    for r in portable.rows(client, path, 'reader_events', warnings, body=False, target=sid):
        key = r['session_id']
        item = grouped.setdefault(key, _item(client, 'supplied', key, path, representation='supplied'))
        item['backend'] = source
        item['event_count'] = item.get('event_count', 0) + 1
        project = r.get('project')
        if project and project not in item['projects']:
            item['projects'].append(project)
            item['project'] = project
        when = epoch(r.get('timestamp'), None)
        if when is not None:
            if not item['created_at'] or when < epoch(item['created_at']):
                item['created_at'] = iso(when)
            if not item['updated_at'] or when > epoch(item['updated_at']):
                item['updated_at'] = iso(when)
    return list(grouped.values())


def events(s, warnings):
    path = Path(s['source'])
    if s['representation'] == 'step_dialogue':
        from .clients.antigravity_steps import events as step_events
        yield from step_events(s, warnings)
        return
    if s['variant'] == 'supplied':
        previous = -1
        for r in portable.rows(s['client'], path, 'reader_events', warnings, target=s['session_id']):
            if (r['kind'] not in api.EVENT_KINDS or r['role'] not in ('user', 'assistant', 'context', 'tool')
                    or r['seq'] <= previous):
                warnings.append('invalid_event_order_or_role')
                continue
            previous = r['seq']
            yield api.event(s, 'reader_events/' + r['id'], r['role'], r['text'], kind=r['kind'],
                            record_id=r['id'], native_id=r['id'], native_session_id=s['session_id'],
                            project=r.get('project'), stamp=r.get('timestamp'))
        return
    if s['representation'] == 'index_only':
        warnings.append('metadata_only: 该索引不提供会话正文，请选择文件来源')
        return
    with database(path) as db:
        if s['client'] == 'codex':
            yield from _codex_events(s, db, warnings)
        else:
            try:
                yield from _fts_events(s, db, warnings)
            except ReaderError:
                warnings.append('dialogue_index_unavailable: 当前索引没有适配的问答分块')


def _filter(client, rows, args, warnings):
    query = (args.query or '').casefold() if args.action == 'list' else ''
    rows = [s for s in rows if (not args.session or args.session in (s['session_id'], s['session_ref']))
            and api.matches_title_or_id(query, s.get('title'), s['session_id'])
            and any(api.project_matches(x, args.project) for x in (s['projects'] or [None]))]
    rows.sort(key=lambda s: (epoch(s['updated_at']), s['session_ref']), reverse=True)
    if args.action == 'list' and args.time_basis == 'activity':
        rows = api.select(rows, args)
    if len(rows) > args.max_sessions:
        warnings.append('session_scan_limit: 缩小范围或增加 --max-sessions')
        rows = rows[:args.max_sessions]
    if args.action == 'list' and (args.time_basis == 'dialogue' or args.catalog_metadata):
        for s in rows:
            s['dialogue_time_status'] = 'no_dialogue'
            for e in events(s, warnings):
                if e['kind'] in ('message', 'user_command') and e['role'] in ('user', 'assistant'):
                    api.record_dialogue_time(s, e['timestamp'])
    return api.select(rows, args)


def _database_items(client, path, args, warnings, segments, native_root):
    if client == 'antigravity' and native_root and path and args.session and not path.is_file():
        if not args.session.startswith('antigravity:fts:'):
            path = _step_path(path, args.session.split(':')[-1])
    if not path or not path.is_file():
        warnings.append('source_unavailable: ' + client + '/sqlite')
        return []
    if client in ('zcode', 'qodercn'):
        return api.sqlite_summaries(client, path, args, warnings)
    if client == 'codex':
        state = {}
        if native_root or path.name.startswith('state_'):
            try:
                sid = args.session.split(':')[-1] if args.session else None
                state = state_rows(path.parent, warnings, sid, path=path if path.name.startswith('state_') else None,
                                   segment=(args.session or '').startswith('codex:history:'), include_title=True)
            except (OSError, ReaderError, sqlite3.Error):
                warnings.append('state_unreadable')
        return list(codex_items(path, args, warnings, state=state, segments=segments))
    if client in ('workbuddy', 'antigravity'):
        with database(path) as db:
            if client == 'antigravity' and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='trajectory_meta'").fetchone():
                from .clients.antigravity_steps import identity
                return [_item(client, 'steps', identity(db), path, representation='step_dialogue',
                              id_origin='trajectory_meta')]
            rows = list(indexed_items(client, db, path, args, warnings))
            if (client == 'antigravity' and native_root and not rows and args.session
                    and not args.session.startswith('antigravity:fts:')):
                sid = args.session.split(':')[-1]
                step = _step_path(path, sid)
                if step:
                    rows.append(_item(client, 'steps', sid, step, representation='step_dialogue',
                                      id_origin='filename'))
                    warnings.append('index_entry_missing: 会话项目、标题和父会话未知')
            return rows
    warnings.append('native_sqlite_sessions_unavailable: ' + client)
    return []


def catalogue(client, args, warnings, source_warnings, compressed_twins):
    if args.input:
        if args.root:
            raise ReaderError('input_scope_conflict: --input 不能同时指定 --root')
        return _filter(client, _supplied_items(client, args, warnings), args, warnings)
    roots = [Path(p).expanduser().resolve() for p in (args.root or [])]
    source = args.source or 'sqlite'
    dbs = [p for p in roots if p.suffix in ('.sqlite', '.db') and not p.is_dir()]
    files = [p for p in roots if p not in dbs]
    if (source == 'file' and dbs) or (source == 'sqlite' and files):
        raise ReaderError('source_mismatch: 指定相符的 --root 文件或数据库路径')
    if not roots:
        home = Path.home()
        if source != 'file':
            if client == 'codex':
                if (args.session or '').startswith('codex:state:'):
                    from .clients.codex import state_database
                    dbs = [state_database(home / '.codex')]
                else:
                    dbs = [latest_db(home / '.codex', 'thread_history_')]
                if not dbs[0]:
                    warnings.append('history_unavailable: 尝试仅列线程索引')
                    from .clients.codex import state_database
                    dbs = [state_database(home / '.codex')]
            elif client == 'antigravity':
                dbs = [home / '.gemini/antigravity-cli/conversation_summaries.db']
            elif client == 'workbuddy':
                dbs = [home / '.workbuddy/workbuddy.db']
            elif client in ('zcode', 'qodercn'):
                dbs = [p for p in api.defaults(client) if p.suffix in ('.sqlite', '.db')]
            elif source == 'sqlite':
                warnings.append('native_sqlite_sessions_unavailable: ' + client)
    result = []
    segments = {}
    if source != 'sqlite' and (files or not roots):
        if client == 'zcode':
            if source == 'file' or files:
                warnings.append('native_file_sessions_unavailable: ZCode 原生会话在 SQLite，独立文件用 --input')
        else:
            file_args = copy(args)
            file_args.root = [str(p) for p in files] if files else None
            if not files and client == 'qodercn':
                file_args.root = [str(api.defaults(client)[0])]
            if client == 'qodercn':
                file_args.files_only = True
            raw = api.catalogue(client, file_args, warnings, source_warnings, compressed_twins)
            for item in raw:
                item['backend'] = 'file'
                if client == 'codex':
                    paths = item.get('segment_sources') or [item['source']]
                    for p in paths:
                        match = api.rollout_ids(Path(p))
                        if match and match['segment']:
                            segments[match['segment']] = match['thread']
            result.extend(raw)
    if client == 'qodercn' and source == 'both':
        dbs.extend(p / 'main.sqlite' for p in files if (p / 'main.sqlite').is_file() and p / 'main.sqlite' not in dbs)
    for db in dbs:
        try:
            rows = _database_items(client, db, args, warnings, segments, not roots)
            if client not in ('zcode', 'qodercn'):
                rows = _filter(client, rows, args, warnings)
            for row in rows:
                row['backend'] = 'sqlite'
            result.extend(rows)
        except (sqlite3.Error, ReaderError, OSError) as exc:
            code = str(exc).partition(':')[0] if isinstance(exc, ReaderError) else type(exc).__name__
            warnings.append('sqlite_source_error: ' + code)
    groups = defaultdict(list)
    for s in result:
        groups[s['session_id']].append(s['session_ref'])
    for s in result:
        s['same_session_as'] = [ref for ref in groups[s['session_id']] if ref != s['session_ref']]
    return api.select(result, args)
