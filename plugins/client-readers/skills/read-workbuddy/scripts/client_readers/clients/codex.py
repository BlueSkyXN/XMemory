"""Codex V1/V2 与自动化记忆；按 rollout 首行归属项目。"""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3

from . import json_sessions
from ..common import database, epoch, iso, json_rows
from ..memory import store
from .. import runtime


def user_block_kinds(payload):
    """按位置读取原生来源标记。旧版 rollout 可能只有 content_item_kinds。"""
    meta = payload.get('internal_chat_message_metadata_passthrough')
    if meta is None:
        return []
    if not isinstance(meta, dict):
        raise ValueError('internal_chat_message_metadata_passthrough')
    content = payload.get('content')
    size = len(content) if isinstance(content, list) else 1

    def aligned(key):
        values = meta.get(key)
        if values is None or values == []:
            return [None] * size
        if not isinstance(values, list) or len(values) != size:
            raise ValueError(key)
        return values

    return [user_block_kind(label, detail) for label, detail in zip(
        aligned('content_item_kinds'), aligned('content_item_metadata'))]


def user_block_kind(label, detail):
    if label is not None and not isinstance(label, str):
        raise ValueError('content_item_kinds')
    if detail is not None:
        if not isinstance(detail, dict):
            raise ValueError('content_item_metadata')
        provenance = detail.get('provenance')
        if provenance is not None:
            if not isinstance(provenance, dict) or not isinstance(provenance.get('type'), str):
                raise ValueError('content_item_metadata')
            origin = provenance['type']
            if origin == 'user':
                return 'message'
            if origin not in ('unknown', 'user_configured'):
                return 'user_command' if label == 'shell.user_command' else 'system_message'
        if detail.get('harness_injected') is True or detail.get('source_tool_namespace'):
            return 'user_command' if label == 'shell.user_command' else 'system_message'
    if label == 'shell.user_command':
        return 'user_command'
    if label and label != 'unknown':
        return 'message' if label.startswith('user.') else 'system_message'
    return None


_SHELL_COMMAND = re.compile(r'<user_shell_command>\s*<command>\n(.*?)\n</command>\s*'
                            r'<result>\n(.*?)\n</result>\s*</user_shell_command>', re.DOTALL)


def legacy_context_block(text):
    # 旧版缺少逐块标记时，仅识别宿主完整包裹的片段。
    text = text.strip()
    if (text.startswith('# AGENTS.md instructions') and '\n<INSTRUCTIONS>' in text
            and text.endswith('</INSTRUCTIONS>')):
        return True
    return any(text.startswith('<' + tag + '>') and text.endswith('</' + tag + '>')
               for tag in ('environment_context', 'skill', 'turn_aborted', 'subagent_notification',
                           'agent_message_board_notification', 'user_shell_command', 'goal_context'))


def user_text_parts(text, kind):
    """一个用户角色的文本块可能同时保存手动命令及其执行结果。"""
    if kind == 'user_command' or (kind is None and text.lstrip().startswith('<user_shell_command>')):
        shell = _SHELL_COMMAND.fullmatch(text.strip())
        if shell:
            yield '/command', 'user', 'user_command', shell[1]
            yield '/result', 'tool', 'tool_result', shell[2]
            return
        kind = 'system_message'
    if kind is None:
        kind = 'system_message' if legacy_context_block(text) else 'message'
    yield '', 'context' if kind == 'system_message' else 'user', kind, text


def sessions(ctx):
    return json_sessions(ctx, ctx.root / 'sessions', True) + json_sessions(ctx, ctx.root / 'archived_sessions', True)


def state_database(root):
    versions = (path for path in root.glob('state_*.sqlite') if path.stem[6:].isdigit())
    return max(versions, key=lambda path: int(path.stem[6:]), default=None)


def session_index(root, ids, warnings, *, include_metadata=False, report_unmapped=False):
    """标题日志优先。一次读取所需线程元数据，限制在本次发现的 ID 内。"""
    result = {}
    index = root / 'session_index.jsonl'
    if index.is_file():
        unmatched = set()
        try:
            for _, row in json_rows(index, warnings):
                sid, title = row.get('id'), row.get('thread_name')
                if not isinstance(sid, str):
                    continue
                if sid not in ids:
                    if report_unmapped:
                        unmatched.add(sid)
                    continue
                if isinstance(title, str):
                    result[sid] = dict(title=title, title_origin='native_index', metadata_scan='title_index')
                    if epoch(row.get('updated_at'), None) is not None:
                        result[sid]['title_updated_at'] = iso(row['updated_at'])
            if unmatched:
                warnings.append(f'index_entries_without_source: {len(unmatched)} 个标题索引 ID 未匹配当前来源文件名')
        except OSError:
            warnings.append('title_index_unavailable: ' + str(index))
    missing = sorted(ids if include_metadata else ids - result.keys())
    db = state_database(root) if missing else None
    if db is not None:
        try:
            with database(db) as con:
                names = {r[1] for r in con.execute('PRAGMA table_info(threads)')}
                fields = [k for k in ('id', 'title', 'rollout_path', 'cwd', 'created_at_ms', 'updated_at_ms',
                                       'created_at', 'updated_at') if k in names]
                if 'id' not in fields:
                    warnings.append('title_index_unavailable: ' + str(db))
                    return result
                for start in range(0, len(missing), 400):
                    batch = missing[start:start + 400]
                    params = ','.join('?' for _ in batch)
                    for row in con.execute(f'SELECT {", ".join(fields)} FROM threads WHERE id IN ({params})', batch):
                        row = dict(row)
                        meta = result.setdefault(row['id'], {})
                        if isinstance(row.get('title'), str) and row['title'] and not meta.get('title'):
                            meta.update(title=row['title'], title_origin='native_index')
                        meta.update(metadata_scan='thread_index', rollout_path=row.get('rollout_path'),
                                    project=row['cwd'] if isinstance(row.get('cwd'), str) else None)
                        for key in ('created_at', 'updated_at'):
                            ms = row.get(key + '_ms')
                            value = iso(ms / 1000) if isinstance(ms, (float, int)) else iso(row.get(key))
                            if epoch(value, None) is not None:
                                meta[key] = value
        except (OSError, sqlite3.Error):
            warnings.append('title_index_unavailable: ' + str(db))
    return result


def recent_activity(path, since):
    """仅在索引会排除较新原件时找续聊证据。改写时间与无法核实的尾部都不能证明命中。"""
    if path.suffix == '.zst':
        return None
    try:
        with path.open('rb') as stream:
            start = max(0, stream.seek(0, 2) - 64 * 1024)
            stream.seek(start)
            lines = stream.read(64 * 1024).splitlines()
    except OSError:
        return None
    if start:
        lines = lines[1:]  # 第一段可能从某条记录中间开始。
    latest = None
    for line in lines[-32:]:
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        stamp = row.get('timestamp') if isinstance(row, dict) else None
        instant = epoch(stamp, None)
        if instant is not None and instant >= since and (latest is None or instant > epoch(latest)):
            latest = iso(stamp)
    return latest


def project_activity_index(root):
    index = state_database(root)
    if index is None:
        return {}
    try:
        with database(index) as con:
            fields = {row[1] for row in con.execute('PRAGMA table_info(threads)')}
            if not {'id', 'rollout_path', 'updated_at'} <= fields:
                return {}
            stamp = 'updated_at * 1000'
            if 'updated_at_ms' in fields:
                stamp = f'COALESCE(updated_at_ms, {stamp})'
            rows = con.execute(f'SELECT id, rollout_path, {stamp} FROM threads')
            return {(sid, path): millis / 1000 for sid, path, millis in rows if isinstance(millis, (float, int))}
    except (sqlite3.Error, OSError):
        return {}


def project_sessions(ctx, since):
    if not ctx.sessions:
        return
    activity = project_activity_index(ctx.root)
    for session in ctx.sessions:
        source = session['source']
        path = Path(source)
        warnings = ctx.session_warnings[source]
        last = activity.get((session['id'], source))
        try:
            if last is None or last < path.stat().st_mtime:
                # 旧索引、未索引的会话和迁移副本都从原件提取时间，项目仍来自首行。
                last = max((epoch(row.get('timestamp')) for _, row in json_rows(path, warnings)), default=0)
        except (OSError, ValueError) as exc:
            warnings.append(f'session_metadata_unreadable: {path}; {type(exc).__name__}')
            last = None
        stamp = max(epoch(session['first']), last or 0)
        if not stamp and since:
            warnings.append(f'session_time_unknown: {path}; 无法按最近活动时间筛选')
        yield dict(session, last=iso(stamp) if stamp else None)


def recent_injection(ctx):
    cutoff = datetime.now(timezone.utc).timestamp() - 7 * 86400
    counts = {name: {'user': 0, 'automation': 0} for name in ('memories', 'memories_v2')}
    eligible = 0
    for session in ctx.sessions:
        if epoch(session['last']) < cutoff or session.get('thread_source') in ('subagent', 'guardian_review'):
            continue
        metadata = session.get('metadata', {})
        source = metadata.get('source')
        if isinstance(source, dict) and 'subagent' in source:
            continue
        eligible += 1
        kind = 'automation' if session.get('thread_source') == 'automation' else 'user'
        found = set()
        warnings = []
        rows = json_rows(Path(session['source']), warnings)
        try:
            for index, (_, row) in enumerate(rows):
                payload = row.get('payload')
                texts = []
                if row.get('type') == 'session_meta' and isinstance(payload, dict):
                    base = payload.get('base_instructions')
                    if isinstance(base, dict) and isinstance(base.get('text'), str):
                        texts.append(base['text'])
                if row.get('type') == 'response_item' and isinstance(payload, dict) and payload.get('type') == 'message':
                    if payload.get('role') not in ('developer', 'system', 'user'):
                        break
                    content = payload.get('content')
                    if isinstance(content, str):
                        texts.append(content)
                    elif isinstance(content, list):
                        texts.extend(b['text'] for b in content if isinstance(b, dict) and
                                     b.get('type') in ('text', 'input_text', 'output_text') and isinstance(b.get('text'), str))
                for text in texts:
                    if 'Automation memory:' in text or text.lstrip().startswith('Automation:'):
                        kind = 'automation'
                    # 只识别头部注入的库根；后续工具结果、普通助手正文不参与。
                    if row.get('type') != 'session_meta' and payload.get('role') not in ('developer', 'system'):
                        continue
                    header = text.split('========= MEMORY_SUMMARY BEGINS', 1)[0]
                    for name in counts:
                        if any(prefix + '/' in header for prefix in (str(ctx.root / name), '~/.codex/' + name, '$CODEX_HOME/' + name)):
                            found.add(name)
                if index >= 63:
                    break
        except (OSError, ValueError) as exc:
            warnings.append('session_metadata_unreadable: ' + session['source'] + '; ' + type(exc).__name__)
        finally:
            rows.close()
        ctx.session_warnings.setdefault(session['source'], []).extend(warnings)
        for name in found:
            counts[name][kind] += 1
    return {name: dict(values, days=7, checked_main_sessions=eligible) if eligible else None
            for name, values in counts.items()}


def locate(ctx):
    result = []
    injection = recent_injection(ctx) if getattr(ctx, 'include_recent_injection', False) else {}
    for name, layout in (('memories', 'codex-v1'), ('memories_v2', 'codex-v2')):
        path = ctx.root / name
        if path.is_dir():
            item = store(path, layout, 'global', _exclude=('automations', 'local') if name == 'memories' else ())
            item['recent_injection'] = injection.get(name)
            if getattr(ctx, 'include_recent_injection', False):
                item['_warnings'] = [w for warnings in ctx.session_warnings.values() for w in warnings]
            result.append(item)
    for name in ('automations', 'local'):
        path = ctx.root / 'memories' / name
        if path.is_dir():
            result.append(store(path, 'codex-v1', 'global', status='unofficial', _unofficial=True))
    for path in ctx.store_directories(ctx.root / 'automations', '*'):
        if ctx.file_only and not ctx.resolve_project:
            result.append(store(path, 'codex-automation', 'project', files=[path / 'memory.md']))
            continue
        config = {}
        warnings = []
        try:
            config = runtime.read_toml(path / 'automation.toml', keys=('cwds', 'name', 'rrule'))
        except (OSError, ValueError):
            warnings.append('automation_config_unreadable: ' + str(path / 'automation.toml'))
        cwds = config.get('cwds', [])
        if not isinstance(cwds, list) or any(not isinstance(p, str) for p in cwds):
            warnings.append('automation_cwds_invalid: ' + str(path))
            cwds = []
        result.append(store(path, 'codex-automation', 'project', cwds, 'automation_cwds',
                            files=[path / 'memory.md'], _warnings=warnings,
                            automation={key: config.get(key) for key in ('name', 'rrule')}))
    return result


def role(item, path):
    rel = path.relative_to(item['path']).as_posix()
    if item.get('_unofficial'):
        return 'process_log' if path.suffix == '.md' else 'unknown'
    if item['layout'] == 'codex-automation':
        return 'automation' if path.name == 'memory.md' else 'unknown'
    exact = {'memory_summary.md': 'index', 'MEMORY.md': 'consolidated', 'raw_memories.md': 'raw_extract'}
    if rel in exact:
        return exact[rel]
    for prefix, category in (('rollout_summaries/', 'session_summary'), ('extensions/skysight/resources/', 'activity'),
                             ('extensions/ad_hoc/notes/', 'note')):
        if rel.startswith(prefix):
            return category
    if rel.startswith('extensions/') and path.name == 'instructions.md':
        return 'instructions'
    if rel.startswith('skills/') and path.name == 'SKILL.md':
        return 'skill'
    return 'backup' if path.name.endswith('.bak') else 'unknown'


def annotate(ctx, item, entry, text):
    if entry['role'] != 'session_summary':
        return
    header = {}
    for line in text.splitlines()[:12]:
        match = re.fullmatch(r'(thread_id|cwd|rollout_path|updated_at):\s*(.*)', line)
        if match:
            header[match[1]] = match[2].strip()
    if header.get('thread_id'):
        entry['native_session'] = {'client': 'codex', 'id': header['thread_id'], 'from': 'thread_id'}
    if header.get('cwd'):
        entry['project'] = {'path': header['cwd'], 'basis': 'session_cwd'}
    if header.get('rollout_path'):
        entry['rollout_path'] = header['rollout_path']
