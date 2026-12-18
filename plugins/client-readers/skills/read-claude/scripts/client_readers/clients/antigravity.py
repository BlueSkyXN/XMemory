"""Antigravity CLI 1.5.x：conversation_summaries.db 提供会话元数据，brain/<id> 下的 transcript JSONL 提供正文。

文件优先 transcript_full.jsonl，只有截断版 transcript.jsonl 时降级读取并报告缺口。
显式 SQL 来源的可见问答由 antigravity_steps 读取。未发现原生记忆存储。
"""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlparse
from urllib.request import url2pathname

from ..common import ReaderError, columns, database, epoch, iso, json_rows, metadata_rows, recent_activity, scrub
from ..sessions import event, fast_activity_list, matches_title_or_id, project_matches, record_dialogue_time, summary

INDEX = 'conversation_summaries.db'
FULL, TRUNCATED = 'transcript_full.jsonl', 'transcript.jsonl'
UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', re.IGNORECASE | re.ASCII)
USER = ('USER_EXPLICIT', 'USER_INPUT')
PLANNER = ('MODEL', 'PLANNER_RESPONSE')
TOOL_RESULT = ('MODEL', 'GENERIC')
CHECKPOINT = ('SYSTEM', 'CHECKPOINT')
SYSTEM_MESSAGES = {('SYSTEM', 'SYSTEM_MESSAGE'), ('SYSTEM_SDK', 'SYSTEM_MESSAGE')}
# API 重试与失败通知，不含对话正文。
METADATA = {('SYSTEM', 'ERROR_MESSAGE')}
BODY = {USER, PLANNER, TOOL_RESULT, CHECKPOINT} | SYSTEM_MESSAGES
ATTACHMENT = '[附件：本读取器未展开二进制内容]'


def workspace_paths(raw, locator, warnings):
    """workspace_uris 是 file:// URI 的 JSON 数组；中文等路径经百分号编码。"""
    try:
        values = json.loads(raw) if raw else []
    except ValueError:
        warnings.append(f'invalid_json: {locator}/workspace_uris')
        return []
    if not isinstance(values, list):
        warnings.append(f'invalid_shape: {locator}/workspace_uris; 预期列表')
        return []
    result = []
    for value in values:
        parsed = urlparse(value) if isinstance(value, str) else None
        if parsed is None or parsed.scheme != 'file' or parsed.netloc not in ('', 'localhost'):
            warnings.append(f'unsupported_workspace_uri: {locator}; 只识别本机 file:// 路径')
            continue
        # url2pathname 解码百分号，并在 Windows 上处理盘符与分隔符。
        path = url2pathname(parsed.path)
        if path and path not in result:
            result.append(path)
    return result


def index_rows(root, warnings, session_id=None):
    path = root / INDEX
    if not path.is_file():
        warnings.append(f'index_unavailable: {path}; 标题、项目与父会话未知')
        return None
    for attempt in range(3):
        try:
            with database(path) as con:
                required = ['conversation_id', 'title', 'workspace_uris', 'last_modified_time', 'parent_conversation_id']
                names = columns(con, 'conversation_summaries', required)
                fields = required + [key for key in ('agent_name', 'step_count') if key in names]
                query = 'SELECT ' + ','.join(fields) + ' FROM conversation_summaries'
                if session_id is not None:
                    query += ' WHERE conversation_id=?'
                result = {}
                for row in con.execute(query, (session_id,) if session_id is not None else ()):
                    sid = row['conversation_id']
                    if isinstance(sid, str) and UUID.fullmatch(sid):
                        result[sid] = dict(row)
                    else:
                        warnings.append(f'invalid_shape: {path}/conversation_id; 预期会话 UUID')
                return result
        except sqlite3.OperationalError as exc:
            # 客户端运行中重置 WAL 时，只读连接可能短暂无法打开；有限重试后再报告缺口。
            if attempt == 2:
                warnings.append(f'index_unavailable: {path}; {exc}')
                return None
            time.sleep(0.2)
        except (sqlite3.Error, ReaderError) as exc:
            warnings.append(f'index_unavailable: {path}; {exc}')
            return None


def transcript(directory, row, warnings):
    for name in (FULL, TRUNCATED):
        path = directory / '.system_generated/logs' / name
        if path.is_file() and not path.is_symlink():
            return path
    if row and row.get('step_count') != 0:
        steps = row.get('step_count')
        detail = f'索引记录 {steps} 步' if isinstance(steps, int) and steps > 0 else '索引步数未知'
        warnings.append(f'transcript_missing: {directory}; {detail}')
    return None


def resolve(root, warnings):
    """返回索引根和显式来源；来源为 None 时枚举整个 brain 与索引。"""
    if root.is_file():
        if root.name in (FULL, TRUNCATED) and root.parent.name == 'logs' and \
                root.parent.parent.name == '.system_generated':
            directory = root.parents[2]
            base = directory.parent.parent if directory.parent.name == 'brain' else None
            return base, [(directory, root, True)]
        warnings.append(f'unsupported_source: {root}')
        return None, []
    # None 表示整库枚举，需同时检查索引中有步骤但没有目录的会话。
    if (root / 'brain').is_dir() or (root / INDEX).is_file():
        return root, None
    if root.name == 'brain':
        return root.parent, None
    if (root / '.system_generated').is_dir() or (root.parent.name == 'brain' and UUID.fullmatch(root.name)):
        base = root.parent.parent if root.parent.name == 'brain' else None
        return base, [(root, None, True)]
    warnings.append(f'unsupported_source: {root}')
    return None, []


def indexed_directories(base, index):
    brain = base / 'brain'
    names = set(index or ())
    if brain.is_dir():
        names.update(p.name for p in brain.iterdir() if p.is_dir() and UUID.fullmatch(p.name))
    return [(brain / name, None, False) for name in sorted(names)]


def record_kind(row):
    """先检查记录形状；未知来源或类型报告缺口，不当作空历史。"""
    source, typ = row.get('source'), row.get('type')
    if not isinstance(source, str) or not isinstance(typ, str) or not isinstance(row.get('step_index'), int):
        return 'unsupported'
    key = (source, typ)
    if key in METADATA:
        return 'metadata'
    if key not in BODY:
        return 'unsupported'
    if any(row.get(k) is not None and not isinstance(row[k], str)
           for k in ('content', 'thinking', 'error', 'created_at', 'status')):
        return 'unsupported'
    calls, media = row.get('tool_calls'), row.get('media')
    if calls is not None and not (isinstance(calls, list) and all(
            isinstance(c, dict) and isinstance(c.get('name'), str) and
            (c.get('args') is None or isinstance(c['args'], dict)) for c in calls)):
        return 'unsupported'
    if media is not None and not (isinstance(media, list) and all(isinstance(m, dict) for m in media)):
        return 'unsupported'
    # 只有隐藏推理或失败信息的规划步骤没有可见正文。
    if key == PLANNER and not row.get('content') and not calls:
        return 'metadata'
    return 'body'


def session_summary(directory, path, meta, warnings, file_only=False, *, activity_only=False, need_creation=False):
    sid = directory.name
    meta_warnings = []
    projects = workspace_paths(meta.get('workspace_uris'), f'{INDEX}#{sid}', meta_warnings) if meta else []
    meta = meta or {}
    variant = 'file' if file_only else ('subagent' if meta.get('parent_conversation_id') else 'jsonl')
    result = summary('antigravity', variant, sid, path,
                     title=meta.get('title') or None, title_origin='native_index' if meta.get('title') else None,
                     project=projects[0] if projects else None, projects=projects,
                     parent_session_id=meta.get('parent_conversation_id') or None,
                     agent_name=meta.get('agent_name') or None,
                     created_at=None, created_basis=None, updated_at=None, last_message_at=None,
                     archived=None, id_origin='brain_directory',
                     transcript='full' if path.name == FULL else 'truncated')
    if path.name != FULL:
        warnings.append(f'truncated_transcript: {path}; 缺少 {FULL}，部分正文可能被截断')
    result['metadata_scope'] = 'file' if file_only else 'catalog'
    result['metadata_complete'] = (file_only or bool(meta)) and not meta_warnings
    if activity_only:
        stamp = meta.get('last_modified_time')
        indexed = epoch(stamp, None) is not None
        result.update(metadata_scan='native_index' if meta else 'directory', body_format='not_checked',
                      updated_at=iso(stamp) if indexed else iso(path.stat().st_mtime),
                      updated_basis='native' if indexed else 'file_mtime', dialogue_time_status='not_checked')
        if need_creation:
            with closing(metadata_rows(path, meta_warnings)) as rows:
                for _, row in rows:
                    if epoch(row.get('created_at'), None) is not None:
                        result.update(created_at=iso(row['created_at']), created_basis='first_visible_record')
                        break
            result['metadata_complete'] = result['metadata_complete'] and not meta_warnings
        warnings.extend(meta_warnings)
        return result
    result['dialogue_time_status'] = 'no_dialogue'
    counts = {'body': 0, 'metadata': 0, 'unsupported': 0}
    for offset, row in json_rows(path, meta_warnings):
        kind = record_kind(row)
        counts[kind] += 1
        if kind == 'unsupported':
            warnings.append(f'unsupported_body: {path}#byte:{offset}; 不符合 antigravity 正文格式')
        stamp = row.get('created_at')
        if (kind == 'body' and (row.get('source'), row.get('type')) in (USER, PLANNER) and row.get('content')):
            record_dialogue_time(result, stamp)
        if isinstance(stamp, str) and epoch(stamp, None) is not None:
            if result['created_at'] is None or epoch(stamp) < epoch(result['created_at']):
                result['created_at'] = iso(stamp)
                result['created_basis'] = 'earliest_visible_record'
            if epoch(stamp) >= epoch(result['updated_at']):
                result['updated_at'] = iso(stamp)
    if meta_warnings or counts['unsupported'] or path.name != FULL:
        result.update(dialogue_time_status='unknown', last_message_at=None)
    warnings.extend(meta_warnings)
    indexed_stamp = meta.get('last_modified_time')
    result['updated_basis'] = 'record_time'
    if epoch(indexed_stamp, None) is not None and (result['updated_at'] is None or epoch(indexed_stamp) >= epoch(result['updated_at'])):
        result.update(updated_at=iso(indexed_stamp), updated_basis='native')
    if result['updated_at'] is None:
        result.update(updated_at=iso(path.stat().st_mtime), updated_basis='file_mtime')
    result['metadata_complete'] = (file_only or bool(meta)) and not meta_warnings
    result['metadata_scan'] = 'full_stream'
    result['body_records'] = counts['body']
    result['body_format'] = ('partial' if counts['body'] else 'unsupported') if counts['unsupported'] else (
        'supported' if counts['body'] else 'metadata_only')
    return result


def catalogue(args, warnings, source_warnings=None):
    roots = [Path(p).expanduser().resolve() for p in args.root] if args.root else \
        [Path.home() / '.gemini/antigravity-cli']
    sid = args.session.split(':')[-1] if args.session else None
    candidates, indexes = {}, {}
    query = (args.query or '').casefold() if args.action == 'list' else ''
    activity = fast_activity_list(args)
    for root in roots:
        if not root.exists():
            warnings.append(f'source_unavailable: {root}')
            continue
        base, directories = resolve(root, warnings)
        file_only = (args.action in ('read', 'search') and not args.catalog_metadata and not args.project and
                     (not args.session or ':' not in args.session or args.session.startswith('antigravity:file:')) and
                     (directories is not None or (sid and UUID.fullmatch(sid))))
        if file_only and directories is None:
            directories = [(base / 'brain' / sid, None, True)]
        if getattr(args, 'source', None) == 'file':
            file_only = True
            if directories is None and not sid and not args.include_subagents:
                warnings.append('index_excluded: 无索引无法区分子会话，请指定会话或允许子会话')
                continue
        if not file_only and base is not None and base not in indexes:
            indexes[base] = index_rows(base, warnings, sid)
        elif not file_only and base is None and directories:
            warnings.append(f'index_unavailable: {root}; 不在 Antigravity 数据根内，标题、项目与父会话未知')
        meta = indexes.get(base) if base is not None and not file_only else None
        if directories is None:
            directories = indexed_directories(base, meta)
        for directory, path, explicit in directories:
            if sid and directory.name != sid:
                continue
            row = meta.get(directory.name) if meta else None
            # 子会话只在列表范围内默认隐藏；按 ID 点名或直接指定来源时照常读取。
            if row and row.get('parent_conversation_id') and not (explicit or sid or args.include_subagents):
                continue
            matched = matches_title_or_id(query, (row or {}).get('title'), directory.name)
            if row and not matched:
                continue
            local = []
            path = path or transcript(directory, row, local)
            if path is None:
                if file_only and directory.is_dir():
                    local.append(f'transcript_missing: {directory}')
                if local and args.project:
                    project_warnings = []
                    owners = workspace_paths((row or {}).get('workspace_uris'), f'{INDEX}#{directory.name}', project_warnings)
                    if owners and not project_warnings and not any(project_matches(p, args.project) for p in owners):
                        if source_warnings is not None:
                            source_warnings[str(directory)] = local
                        continue
                    local.extend(project_warnings)
                warnings.extend(local)
                continue
            if args.project and row:
                project_warnings = []
                owners = workspace_paths(row.get('workspace_uris'), f'{INDEX}#{directory.name}', project_warnings)
                if not project_warnings and owners and not any(project_matches(p, args.project) for p in owners):
                    continue
            stamp = epoch(row.get('last_modified_time'), None) if row else None
            try:
                if stamp is None:
                    stamp = path.stat().st_mtime
                if activity and args.since is not None and stamp < args.since and path.stat().st_mtime < args.since:
                    continue
            except OSError as exc:
                warnings.append(f'source_error: {path}; {type(exc).__name__}')
                continue
            candidates[path] = (matched, stamp, str(path), directory, path, row, meta is not None, file_only)
    if len(candidates) > args.max_sessions:
        warnings.append('session_scan_limit: Antigravity 仍有未检查的会话；缩小 --root 或增大 --max-sessions')
    result = []
    for _, stamp, _, directory, path, row, indexed, file_only in sorted(candidates.values(), reverse=True)[:args.max_sessions]:
        local = []
        if indexed and row is None:
            local.append(f'index_entry_missing: {directory.name}; 标题、项目与父会话未知')
        try:
            item = session_summary(directory, path, row, local, file_only, activity_only=activity,
                                   need_creation=args.until is not None)
            if activity and args.since is not None and stamp < args.since:
                verified = recent_activity(path, args.since, 'created_at')
                item.update(updated_at=verified, updated_basis='record_time' if verified else None)
                if verified is None:
                    item['metadata_complete'] = False
        except (OSError, ValueError, ReaderError) as exc:
            warnings.extend(local)
            warnings.append(f'source_error: {path}: {exc}')
            continue
        result.append(item)
        if source_warnings is None:
            warnings.extend(local)
        else:
            source_warnings[str(path)] = local
    return result


# 部分 CLI 版本会把自动续作提示记在 USER_INPUT 中。只隔离完整、独立的提示，
# 用户引用其中一句讨论工具行为时仍保留其问题。
_AUTO_CONTINUE = ("You did not call any tools. You should continue calling tools until you've completed "
                  "your task. If you have completed your task call the finish tool.")


def user_parts(text, locator, warnings):
    """CLI 在一条 USER_INPUT 内拼接用户请求、注入的技能和宿主设置。"""
    raw = text.strip()
    request, tail = text, ''
    if raw.startswith('<USER_REQUEST>'):
        request, end, tail = raw[len('<USER_REQUEST>'):].partition('</USER_REQUEST>')
        if not end or not re.fullmatch(r'\s*(?:<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>)?'
                                       r'\s*(?:<USER_SETTINGS_CHANGE>.*?</USER_SETTINGS_CHANGE>)?\s*', tail, re.S):
            warnings.append('incomplete_user_envelope: ' + locator + '，用户正文与附加内容边界待核')
            yield '/unclassified', 'context', 'system_message', text
            return
        request = request.strip()
    if request.strip() == _AUTO_CONTINUE:
        yield '/reminder', 'context', 'system_message', request
    elif request.strip():
        # 带任务描述的斜杠请求仍有实质内容，只识别单独的压缩命令。
        kind = 'user_command' if request.strip() == '/compact' else 'message'
        yield '', 'user', kind, request
    if tail.strip():
        yield '/metadata', 'context', 'system_message', tail.strip()


def events(s, warnings):
    source = s['source']
    for offset, row in json_rows(Path(source), warnings):
        loc = f'byte:{offset}'
        kind = record_kind(row)
        if kind == 'unsupported':
            warnings.append(f'unsupported_body: {source}#{loc}; 不符合 antigravity 正文格式')
            continue
        if kind == 'metadata':
            continue
        if row.get('truncated_fields'):
            warnings.append(f'truncated_record: {source}#{loc}; 原件已截断字段 ' +
                            ','.join(str(x) for x in row['truncated_fields']))
        key = (row['source'], row['type'])
        base = dict(record_id=str(row['step_index']), stamp=row.get('created_at'))
        content = row.get('content') or ''
        media = row.get('media') or []
        if key == USER:
            if content:
                for suffix, role, kind, text in user_parts(content, loc, warnings):
                    yield event(s, loc + suffix, role, text, kind=kind, **base)
            for i, _ in enumerate(media):
                yield event(s, f'{loc}/block:{i}', 'user', ATTACHMENT, kind='attachment', **base)
        elif key == PLANNER:
            calls = row.get('tool_calls') or []
            if content:
                yield event(s, loc, 'assistant', content, with_tool_call=bool(calls), **base)
            for i, call in enumerate(calls):
                yield event(s, f'{loc}/block:{i}', 'assistant', call.get('args'),
                            kind='tool_call', name=call['name'], **base)
        elif key == TOOL_RESULT:
            # 工具结果按步骤顺序跟随调用，原件不保存 call_id，不补造关联。
            item = event(s, loc, 'tool', content, kind='tool_result', **base)
            item['status'] = scrub(row.get('status'))
            if media:
                item['attachments'] = len(media)
            yield item
        elif key == CHECKPOINT:
            if content:
                yield event(s, loc, 'context', content, kind='summary', **base)
        elif content:
            # 系统注入的提醒、看板与成员消息；属于工具层，按需展开。
            yield event(s, loc, 'context', content, kind='system_message', **base)


def sessions(ctx):
    """项目总览用的顶层会话；子会话与 sessions list 默认范围一致，不计入。"""
    meta = index_rows(ctx.root, ctx.warnings) if ctx.root.exists() else None
    result = []
    for sid, row in sorted((meta or {}).items()):
        if row.get('parent_conversation_id'):
            continue
        local = []
        cwds = workspace_paths(row.get('workspace_uris'), f'{INDEX}#{sid}', local)
        path = transcript(ctx.root / 'brain' / sid, row, local)
        first = None
        if path is not None:
            rows = json_rows(path, local)
            try:
                for _, item in rows:
                    first = iso(item.get('created_at')) if isinstance(item.get('created_at'), str) else None
                    break
            except OSError as exc:
                local.append(f'session_metadata_unreadable: {path}; {type(exc).__name__}')
            finally:
                rows.close()
        source = str(path or ctx.root / 'brain' / sid)
        ctx.session_warnings[source] = local
        if cwds:
            result.append(dict(source=source, container=str(ctx.root / 'brain'), cwds=cwds, id=sid,
                               first=first, last=iso(row.get('last_modified_time'))))
    return result


def project_sessions(ctx, since):
    for session in ctx.sessions:
        last = epoch(session['last'], None)
        if since is not None and last is not None and last < since:
            path = Path(session['source'])
            try:
                if path.is_file() and path.stat().st_mtime >= since:
                    session = dict(session, last=recent_activity(path, since, 'created_at'))
            except OSError:
                session = dict(session, last=None)
        yield session


def locate(ctx):
    """没有原生记忆存储；列出已知的非记忆数据，避免把空结果误读为未检查。"""
    ctx.known_non_memory = [str(ctx.root / name) for name in ('brain', 'conversations', 'implicit', 'annotations')
                            if (ctx.root / name).exists()]
    return []


def role(item, path):
    return 'unknown'
