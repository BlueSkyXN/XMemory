"""显式的只读记忆来源。文件、提取行、整合基线分别计数，不把缺失一侧当作遗忘。"""
from collections import Counter, defaultdict
from pathlib import Path
import hashlib
import re
import sqlite3

from . import memory, portable
from .clients import codex
from .common import (PrivacyReport, ReaderError, columns, database, database_files, database_request, epoch,
                     iso, redact, scrub)
from .sessions import UUID_TEXT, match_start


V2_SECTIONS = {"## User Profile", "## User preferences", "## General Tips", "## What's in Memory"}

VERSIONS = {'v1': 'memories', 'v2': 'memories_v2'}
FIELDS = {'rollout_summary': 'session_summary', 'raw_memory': 'raw_extract'}
# rollout 文件名中的第二个 UUID 是物理分段。与独立 XMemory 包的 overview.mentions 保持一致。
THREAD_MENTION = re.compile(
    rf'rollout-(?:[a-z0-9_-]+-)?({UUID_TEXT})(?:_{UUID_TEXT})?\.jsonl(?:\.zst)?(?![a-z0-9_-]|\.[a-z0-9_])'
    r'|[a-z0-9_-]+', re.I | re.ASCII)


def latest_db(root, prefix):
    choices = [(int(p.stem[len(prefix):]), p) for p in root.glob(prefix + '*.sqlite')
               if p.stem[len(prefix):].isdigit() and p.is_file()]
    return max(choices, default=(None, None))[1]


def state_rows(root, warnings, thread=None, *, path=None, segment=False, include_title=False, routing_only=False):
    """只有显式归属查询或会话 SQL 查询使用。只取元数据，不读 preview、首句或正文。"""
    path = path or codex.state_database(root)
    if not path:
        warnings.append('state_unavailable: 无线程索引，归属及记忆资格未知')
        return {}
    with database(path) as db:
        names = columns(db, 'threads', ['id'])
        keys = ['id', 'title', 'cwd', 'rollout_path', 'git_branch', 'memory_mode', 'archived',
                'created_at_ms', 'updated_at_ms', 'created_at', 'updated_at', 'source']
        if 'memory_mode' not in names:
            warnings.append('memory_mode_unknown: 线程库缺少记忆资格')
        if not include_title:
            keys.remove('title')
        if routing_only:
            keys = ['id', 'cwd', 'memory_mode']
        sql = 'SELECT ' + ','.join(k for k in keys if k in names) + ' FROM threads'
        if segment and thread and 'rollout_path' in names:
            rows = db.execute(sql + ' WHERE id=? OR instr(rollout_path,?)>0', (thread, '_' + thread + '.jsonl'))
        else:
            rows = db.execute(sql + ' WHERE id=?', (thread,)) if thread else db.execute(sql)
        return {r['id']: dict(r) for r in rows}


def attach_state(item, index, *, routing_only=False):
    if index is None:
        return
    t = index.get(item.get('thread_id'), {})
    item['memory_mode'] = t.get('memory_mode') or 'unknown'
    if t.get('cwd'):
        item['project'] = {'path': t['cwd'], 'basis': 'thread_index'}
    if routing_only:
        return
    item.update(archived=t.get('archived'), rollout_path=t.get('rollout_path'), git_branch=t.get('git_branch'))
    stamp = t.get('updated_at_ms')
    stamp = stamp // 1000 if isinstance(stamp, (float, int)) else t.get('updated_at')
    item['thread_updated_at'] = iso(stamp)
    if item.get('source_updated_at') and stamp is not None:
        item['source_advanced'] = epoch(iso(stamp)) > epoch(item['source_updated_at'])


def sql_output(db, path, version, args, warnings, thread, field):
    required = ['thread_id', 'rollout_summary', 'source_updated_at']
    names = columns(db, 'stage1_outputs', required)
    metadata = ['generated_at', 'rollout_slug', 'usage_count', 'last_usage', 'selected_for_phase2',
                'selected_for_phase2_source_updated_at']
    missing = [k for k in metadata if k not in names]
    if version == 'v1' and 'raw_memory' not in names:
        missing.append('raw_memory')
    if missing:
        warnings.append('partial_schema: ' + version + '/' + ','.join(missing))
    fields = [k for k in FIELDS if k in names and (version == 'v1' or k != 'raw_memory')
              and (not args.role or FIELDS[k] in args.role) and (not field or field == k)]
    if not fields:
        return
    cols = ['thread_id', 'source_updated_at'] + [k for k in metadata if k in names]
    for key in fields:
        cols.append(f'length(CAST({key} AS BLOB)) AS {key}_size')
    sql = 'SELECT ' + ','.join(cols) + ' FROM stage1_outputs'
    params = ()
    if thread:
        sql += ' WHERE thread_id=?'
        params = (thread,)
    for row in db.execute(sql + ' ORDER BY thread_id', params):
        sid = row['thread_id']
        if not portable.identifier(sid):
            warnings.append('invalid_thread_id: ' + version)
            continue
        for key in fields:
            size = row[key + '_size']
            if not size:
                if key == 'rollout_summary':
                    warnings.append('empty_rollout_summary: ' + version)
                continue
            record = dict(path=str(path), backend='sqlite', version=version, field=key,
                          thread_id=sid, native_session={'client': 'codex', 'id': sid, 'from': 'thread_id'},
                          role=FIELDS[key], size=size, source_ref=f'sql:{version}:{sid}:{key}',
                          source_updated_at=iso(row['source_updated_at']), project=None)
            for k in metadata:
                v = row[k] if k in names else None
                record[k] = iso(v) if k in ('generated_at', 'last_usage', 'selected_for_phase2_source_updated_at') else v
            if record['selected_for_phase2']:
                record['same_as_selected_revision'] = (
                    record['selected_for_phase2_source_updated_at'] == record['source_updated_at'])
            if size > memory.MAX_MEMORY_BYTES:
                warnings.append(f'memory_file_too_large: {version}/{key}, bytes={size}')
            yield record


def job_rows(db, path, version, thread):
    fields = ['kind', 'job_key', 'status', 'started_at', 'finished_at', 'retry_at', 'lease_until',
              'retry_remaining', 'input_watermark', 'last_success_watermark']
    names = columns(db, 'jobs', ['kind', 'job_key', 'status'])
    select = [k for k in fields if k in names]
    if 'last_error' in names:
        select.append("last_error IS NOT NULL AS has_error")
    sql = 'SELECT ' + ','.join(select) + ' FROM jobs'
    params = ()
    if thread:
        sql += " WHERE kind='memory_stage1' AND job_key=?"
        params = (thread,)
    for row in db.execute(sql + ' ORDER BY kind, job_key', params):
        item = dict(row)
        for k in ('started_at', 'finished_at', 'retry_at', 'lease_until'):
            if k in item:
                item[k] = iso(item[k])
        # 不返回 ownership_token、原始错误内容或模型输入。
        yield dict(item, version=version, path=str(path), backend='sqlite',
                   thread_id=item['job_key'] if item['kind'] == 'memory_stage1' else None)


def sql_entries(ctx, args, versions, thread, field, status):
    for v in versions:
        p = latest_db(ctx.root, VERSIONS[v] + '_')
        if not p:
            ctx.warnings.append('memory_database_missing: ' + v)
            continue
        try:
            with database(p) as db:
                status[v]['database'] = p.name
                if args.action in ('jobs', 'check'):
                    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    try:
                        if 'consolidation_progress' in tables:
                            columns(db, 'consolidation_progress', ['singleton', 'max_thread_count'])
                            row = db.execute('SELECT max_thread_count FROM consolidation_progress WHERE singleton=1').fetchone()
                            count = row[0] if row else None
                            if type(count) is int and 0 <= count < 2**32:
                                status[v]['max_consolidated_threads'] = count
                            else:
                                ctx.warnings.append('progress_unavailable: ' + v)
                        else:
                            ctx.warnings.append('progress_unavailable: ' + v)
                        if 'jobs' in tables:
                            columns(db, 'jobs', ['kind', 'status'])
                            status[v]['job_counts'] = [dict(r) for r in db.execute(
                                'SELECT kind,status,count(*) AS count FROM jobs GROUP BY kind,status ORDER BY kind,status')]
                        else:
                            ctx.warnings.append('jobs_unavailable: ' + v)
                    except (ReaderError, sqlite3.Error):
                        ctx.warnings.append('progress_unavailable: ' + v)
                if args.action == 'jobs':
                    if 'jobs' in tables:
                        yield from job_rows(db, p, v, thread)
                else:
                    yield from sql_output(db, p, v, args, ctx.warnings, thread, field)
        except (ReaderError, sqlite3.Error, OSError) as exc:
            ctx.warnings.append(f'memory_database_unreadable: {v}/{type(exc).__name__}')


def file_entries(ctx, args, versions):
    ctx.file_only = True
    ctx.resolve_project = args.resolve_project
    ctx.command = 'memory'
    stores = memory.deduplicate_stores(ctx.adapter.locate(ctx))
    found = set()
    for store in stores:
        v = {'codex-v1': 'v1', 'codex-v2': 'v2'}.get(store['layout'])
        if args.version and v not in versions:
            continue
        if v and not store.get('_unofficial'):
            found.add(v)
        for p in memory.store_paths(store, ctx.warnings):
            role = ctx.adapter.role(store, p)
            if role == 'unknown' or (role == 'backup' and not args.include_backups):
                continue
            if args.role and role not in args.role:
                continue
            if (args.thread or ctx.projects) and ctx.client == 'codex' and role != 'session_summary':
                continue
            try:
                item = memory.file_entry(ctx, store, p)
                if args.thread and v and role == 'session_summary':
                    first = memory.read_file_bytes(item, header_only=True)
                    match = re.fullmatch(rb'thread_id:\s*([A-Za-z0-9_.-]+)\s*', first)
                    if not match:
                        ctx.warnings.append('summary_identity_missing: ' + v)
                        continue
                    if match[1].decode('ascii') != args.thread:
                        continue
            except OSError:
                ctx.warnings.append('memory_read_error: ' + str(p))
                continue
            item.update(backend='file', version=v, source_ref=str(p), _file_store=store)
            yield item
    if ctx.client == 'codex':
        for v in versions:
            if v not in found:
                ctx.warnings.append('memory_directory_missing: ' + v)
    elif not stores:
        ctx.warnings.append('no_native_memory_store: ' + ctx.client)


def supplied(ctx, args):
    p, backend = portable.input_path(args)
    ctx.warnings.clear()  # 独立输入不要求本机已安装客户端。
    for row in portable.rows(ctx.client, p, 'reader_memory', ctx.warnings,
                             body=args.action in ('search', 'read') or args.fingerprints, target=args.ref):
        if row['role'] not in memory.ROLES or row['role'] in ('backup', 'unknown', 'process_log'):
            ctx.warnings.append('invalid_memory_role')
            continue
        yield dict(backend=backend, supplied=True, source_ref=row['id'], role=row['role'], path=str(p),
                   project={'path': row['project'], 'basis': 'supplied'} if row.get('project') else None,
                   thread_id=row.get('thread_id'), size=row['_size'], _body=row.get('text'))


def body(item, privacy, location, warnings):
    if item['size'] > memory.MAX_MEMORY_BYTES:
        warnings.append('memory_file_too_large: ' + location)
        return None
    try:
        if item.get('supplied'):
            data = item['_body']
        elif item['backend'] == 'file':
            data = memory.read_file_bytes(item).decode('utf-8')
        else:
            key = item['field']
            with database(Path(item['path'])) as db:
                row = db.execute(f'SELECT {portable.bounded(key)} FROM stage1_outputs WHERE thread_id=?',
                                 (item['thread_id'],)).fetchone()
                data = row[0] if row else None
        if item.get('version') == 'v2' and item['role'] == 'index' and isinstance(data, str):
            lines = data.splitlines()
            item['valid_v2_summary'] = bool(lines and lines[0] == 'v1' and item['size'] < 10000 and
                                            V2_SECTIONS.issubset(line.strip() for line in lines))
        if not isinstance(data, str):
            warnings.append('invalid_body: ' + location)
            return None
        text = privacy.check(data, location, redact)
        if text is None:
            return None
        item['sha256'] = hashlib.sha256(data.encode()).hexdigest()
        if item['role'] == 'session_summary' and '_file_store' in item and item.get('version'):
            codex.annotate(None, item['_file_store'], item, text.partition('\n\n')[0])
            sid = (item.get('native_session') or {}).get('id')
            if not portable.identifier(sid):
                warnings.append('summary_identity_missing: ' + location)
            else:
                item['thread_id'] = sid
            _, separator, payload = data.partition('\n\n')
            if separator and payload.endswith('\n'):
                item['_payload'] = hashlib.sha256(payload[:-1].encode()).hexdigest()
        return text
    except (OSError, UnicodeError, sqlite3.Error) as exc:
        warnings.append(f'memory_read_error: {location}/{type(exc).__name__}')
        return None


def reconcile(records, warnings):
    """同一来源线程可有多个版本、正文或提取字段。只把可核对的一致正文标为相同。"""
    groups = defaultdict(list)
    for row in records:
        if row.get('thread_id'):
            groups[row['thread_id']].append(row)
    stats = Counter()
    for rows in groups.values():
        stats['threads'] += 1
        versions = {r.get('version') for r in rows}
        if {'v1', 'v2'} <= versions:
            stats['both_versions'] += 1
        files = [r for r in rows if r['backend'] == 'file' and r.get('version')]
        sql = [r for r in rows if r['backend'] == 'sqlite' and r['role'] == 'session_summary']
        if not files and sql:
            stats['sqlite_only_threads'] += 1
        if not sql and files:
            stats['file_only_threads'] += 1
        if len(versions) == 2:
            # 用同一侧的已核对正文作跨版比较。两版内容不同也只算一次原始工作。
            for side, key in ((sql, 'sha256'), (files, '_payload')):
                if len(side) == 2 and len({r['version'] for r in side}) == 2 and all(r.get(key) for r in side):
                    stats['cross_version_same' if side[0][key] == side[1][key] else 'cross_version_different'] += 1
                    break
        for r in rows:
            r['same_session_as'] = [other['source_ref'] for other in rows if other is not r]
        for v in versions:
            md = [r for r in files if r['version'] == v]
            extracts = [r for r in sql if r.get('version') == v]
            if not md and not extracts:
                continue
            if len(md) > 1 or len(extracts) > 1:
                result = 'ambiguous'
            elif not md:
                result = 'sqlite_only'
            elif not extracts:
                result = 'file_only'
            elif not md[0].get('_payload') or not extracts[0].get('sha256'):
                result = 'unverified'
            elif md[0]['_payload'] != extracts[0]['sha256']:
                result = 'different'
            else:
                result = 'matched'
            stats[str(v) + '_' + result] += 1
            for row in md + extracts:
                row['comparison'] = result
            if result in ('ambiguous', 'different', 'unverified'):
                warnings.append('summary_' + result + ': ' + str(v))
    return dict(stats)


def _run(ctx, args, *, routing=None):
    if args.action == 'files' and not args.input and (args.thread or (ctx.projects and ctx.client == 'codex')) and args.source != 'sqlite':
        raise ReaderError('file_metadata_only: 按线程或项目核对文件头请用 check')
    if args.thread and not args.input and ctx.client != 'codex':
        raise ReaderError('thread_filter_unavailable: 本机记忆按线程定位只适用于 Codex')
    if args.input and (args.version or args.with_state or args.action == 'jobs'):
        raise ReaderError('input_scope_conflict: 独立材料不与本机状态联查')
    if ctx.client != 'codex' and (args.version or args.with_state or args.action == 'jobs'):
        raise ReaderError('codex_only: 版本、线程状态和任务只适用于 Codex')
    if args.resolve_project and (not args.fingerprints or args.input or ctx.client == 'codex'
                                 or args.source in ('file', 'sqlite')):
        raise ReaderError('source_scope_conflict: 工作区发现只用于允许查询归属的本机文件清单')
    if args.store or args.catalog_metadata or args.action == 'locate':
        raise ReaderError('source_scope_conflict: 原生目录编目请用默认 memory locate/list')
    if args.format == 'jsonl' and args.action not in ('files', 'read', 'check'):
        raise ReaderError('jsonl_requires_files_check_or_read')
    if args.action == 'jobs' and (args.source == 'file' or args.role):
        raise ReaderError('jobs_requires_sqlite')
    if ctx.projects and ctx.client == 'codex' and not args.input and args.source != 'file' and not args.with_state:
        raise ReaderError('project_metadata_required: SQL 项目筛选请显式允许 --with-state')
    versions = [args.version] if args.version else list(VERSIONS)
    thread, field = args.thread, None
    source = args.source or ('sqlite' if args.ref or args.action == 'jobs' else 'both')
    if args.ref and not args.input:
        m = re.fullmatch(r'sql:(v1|v2):([a-zA-Z0-9_.-]+):(raw_memory|rollout_summary)', args.ref)
        if not m or m[1] not in versions or (thread and thread != m[2]) or source == 'file':
            raise ReaderError('invalid_source_ref')
        versions, thread, field = [m[1]], m[2], m[3]
        source = 'sqlite'
    status = {v: {} for v in versions} if ctx.client == 'codex' and not args.input else {}
    index = routing
    if args.with_state and index is None:
        try:
            index = state_rows(ctx.root, ctx.warnings, thread)
        except (ReaderError, OSError, sqlite3.Error):
            ctx.warnings.append('state_unreadable')
            index = {}
    if index is not None and thread and thread not in index:
        ctx.warnings.append('thread_metadata_missing')

    def entries():
        if args.input:
            yield from supplied(ctx, args)
            return
        if source in ('file', 'both'):
            yield from file_entries(ctx, args, versions)
        if source in ('sqlite', 'both'):
            if ctx.client == 'codex':
                yield from sql_entries(ctx, args, versions, thread, field, status)
            elif source == 'sqlite':
                ctx.warnings.append('native_sqlite_memory_unavailable: ' + ctx.client)

    privacy = PrivacyReport()
    records = []
    full_text = None
    check = args.action == 'check'
    checked = 0
    include_text = getattr(args, 'include_text', False)
    fingerprints = getattr(args, 'fingerprints', False)
    marked = set(getattr(args, 'mark_thread', ()))
    total_bytes = 0
    for n, row in enumerate(entries(), 1):
        if args.role and row['role'] not in args.role:
            continue
        if row.get('_ambiguous'):
            ctx.warnings.extend(row['_warnings'])
            continue
        file_summary = row.get('version') and row.get('_file_store') and row['role'] == 'session_summary'
        v2_summary = check and row.get('version') == 'v2' and row.get('role') == 'index'
        need_text = fingerprints or include_text or v2_summary or args.action in ('search', 'read') or (
            file_summary and (args.action in ('check', 'list') or thread or ctx.projects)) or (
            args.action == 'check' and row.get('field') == 'rollout_summary')
        if row['backend'] == 'sqlite' and not args.input:
            attach_state(row, index, routing_only=routing is not None)
        if not file_summary and (not memory.selected_project(row, ctx.projects) or
                                 (thread and thread != row.get('thread_id'))):
            continue
        text = body(row, privacy, f'record:{n}', ctx.warnings) if need_text else None
        if file_summary and need_text:
            if (thread and thread != row.get('thread_id')) or not memory.selected_project(row, ctx.projects):
                continue
            if index is not None:
                row['memory_mode'] = index.get(row.get('thread_id'), {}).get('memory_mode') or 'unknown'
        checked += int(text is not None)
        if fingerprints:
            if marked and text is not None:
                row['mentions_thread'] = any((m[1] or m[0]) in marked for m in THREAD_MENTION.finditer(text))
            # 文件头和最后一个换行由 Codex 写入。只在能确认该封装时和 SQL 正文比较。
            row['content_sha256'] = row.get('_payload' if file_summary else 'sha256')
            if text is not None and not row['content_sha256']:
                ctx.warnings.append(f'summary_unverified: record:{n}')
        if include_text and text is not None:
            total_bytes += len(text.encode('utf-8'))
            if total_bytes > memory.MAX_MEMORY_BYTES:
                raise ReaderError('memory_bundle_too_large: 本线程材料超过 8 MiB，请按版本、角色或原件分别读取')
            row['text'] = text
        if v2_summary:
            status['v2']['valid_summary'] = row.get('valid_v2_summary', False)
            status['v2']['summary_bytes'] = row['size']
        if args.action in ('search', 'read'):
            if text is None:
                continue
            start, end = args.text_offset, len(text)
            if args.action == 'search':
                pos = match_start(text, args.query.casefold())
                if pos < 0:
                    continue
                start = max(0, pos - args.max_chars // 3)
            if args.section is not None or args.outline:
                row['outline'] = memory.outline(text)
            if args.section is not None:
                if args.section >= len(row['outline']):
                    raise ReaderError('section_not_found')
                start = row['outline'][args.section]['text_offset']
                if args.section + 1 < len(row['outline']):
                    end = row['outline'][args.section + 1]['text_offset']
            stop = min(end, start + args.max_chars)
            row.update(text=text[start:stop], text_offset=start, text_chars=len(text), section_end=end,
                       next_text_offset=stop if stop < end else None, truncated=start > 0 or stop < len(text))
            if args.action == 'read':
                full_text = text
        records.append(row)
    ctx.warnings.extend(privacy.warnings)
    if args.action == 'read' and not records and not ctx.warnings:
        raise ReaderError('record_not_found')
    if check:
        for v, details in status.items():
            local = [r for r in records if r.get('version') == v]
            sql = [r for r in local if r.get('field') == 'rollout_summary']
            if source != 'file':
                details.update(extracted=len(sql), selected=sum(bool(r['selected_for_phase2']) for r in sql),
                               updated_since_selection=sum(r.get('same_as_selected_revision') is False for r in sql))
                if index is not None:
                    details['thread_modes'] = dict(Counter(r['memory_mode'] for r in sql))
            if source != 'sqlite':
                details['summary_files'] = sum(r['backend'] == 'file' and r['role'] == 'session_summary' for r in local)
            if v == 'v2' and source == 'both' and not (args.role or ctx.projects or thread):
                # 仅估算官方默认阈值。不推测桌面灰度、用户设置或已加载的线程。
                legacy = (ctx.root / 'memories').exists()
                count = details.get('max_consolidated_threads')
                ready = None
                if count is not None:
                    ready = not legacy or (count >= 20 and details.get('valid_summary', False))
                details['default_v2_ready'] = ready
    groups = reconcile(records, ctx.warnings) if check and not args.input and ctx.client == 'codex' and source == 'both' else {}
    counts = Counter(r['backend'] + '/' + r.get('role', 'job') for r in records)
    report = dict(source=source if not args.input else portable.input_path(args)[1],
                  checked_bodies=checked, record_count=len(records),
                  supplied=bool(args.input), counts=dict(counts), versions=status, comparison=groups,
                  native_memory_sqlite=ctx.client == 'codex', privacy=privacy.counts)
    if args.with_state and thread:
        report['thread_memory_mode'] = index.get(thread, {}).get('memory_mode', 'unknown')
    if include_text:
        report['includes_text'] = True
    if fingerprints:
        report['fingerprints'] = True
    if index is not None and check:
        scope = {sid: t for sid, t in index.items()
                 if not ctx.projects or (t.get('cwd') and memory.selected_project({'project': {'path': t['cwd']}}, ctx.projects))}
        report['indexed_modes'] = dict(Counter(t.get('memory_mode') or 'unknown' for t in scope.values()))
        for v, details in status.items():
            ids = {r['thread_id'] for r in records if r.get('version') == v and r.get('field') == 'rollout_summary'}
            if details.get('database') and not args.role and not any(
                    w.startswith('memory_database_unreadable: ' + v) for w in ctx.warnings):
                details['indexed_without_extract'] = len(scope.keys() - ids)
                details['extract_without_index'] = len(ids - scope.keys())
    if ctx.client == 'qodercn' and check and not args.input and source != 'file':
        # 迁移表只有导入记录，绝不从记录中的路径打开文件或推断正文。
        from .clients.qodercn import migration
        ledger = ctx.home / 'Library/Application Support/com.qodercn.app.stable/memoryMigration.sqlite'
        if ledger.is_file():
            targets = migration(ctx)
            report['migration'] = dict(targets=len(targets), representation='index_only',
                                       listed_files=sum(str(Path(r['path']).resolve()) in targets for r in records))
    if args.summary:
        records = []

    def page(offset):
        result = memory.envelope(ctx, args.action, records, offset, args.limit)
        result['coverage'].update(scrub(report))
        if args.summary:
            result['coverage']['total_items'] = report['record_count']
        if args.input:
            result['data_root'] = scrub(str(portable.input_path(args)[0]))
        result['metadata_scope'] = 'supplied' if args.input else 'selected_sources'
        return result
    first = page(args.offset)
    if args.format != 'jsonl':
        return first
    if args.action == 'read':
        return memory.text_pages(first, full_text, args.max_chars)

    def pages():
        result = first
        while True:
            yield result
            if not result['has_more']:
                break
            result = page(result['next_offset'])
    return pages()


def _snapshot(root, args):
    # 仅针对建库核查复核两侧的代次，常规文件点读不探测相邻数据库。
    snapshot = {}
    for v, name in VERSIONS.items():
        if args.version and args.version != v:
            continue
        if args.source != 'file':
            db = latest_db(root, name + '_')
            if db:
                snapshot.update(database_files(db))
        if args.source != 'sqlite':
            directory = root / name
            if not directory.is_dir():
                continue
            # 与 file_entries 使用相同的角色。目录 mtime 会受无关文件影响。
            snapshot[directory] = memory.file_version(directory.stat())[:2]
            store = dict(path=directory, layout='codex-' + v,
                         _exclude=('automations', 'local') if v == 'v1' else ())
            roles = {'session_summary'} if args.thread or args.project else args.role
            for p in memory.store_paths(store, []):
                role = codex.role(store, p)
                if ((roles and role not in roles) or role == 'unknown'
                        or (role == 'backup' and not args.include_backups)):
                    continue
                try:
                    snapshot[p] = memory.file_version(p.stat())
                except OSError:
                    raise ReaderError('source_changed_during_read: 核对期间文件已变化') from None
    if args.with_state and not args.fingerprints:
        db = codex.state_database(root)
        if db:
            snapshot.update(database_files(db))
    return snapshot


def _routing(ctx, args):
    # 活跃客户端会持续更新线程时间和 journal。清单只使用工作区与资格，
    # 分两次短事务核对这两个字段，记忆文件和提取库仍按完整代次核对。
    try:
        return state_rows(ctx.root, ctx.warnings, args.thread, routing_only=True)
    except (ReaderError, OSError, sqlite3.Error):
        ctx.warnings.append('state_unreadable')
        return {}


def run(ctx, args):
    if args.source == 'file' and args.with_state:
        raise ReaderError('file_only: --with-state 会打开线程库')
    verify = ctx.client == 'codex' and args.action == 'check' and not args.input
    before = _snapshot(ctx.root, args) if verify else None
    routing = _routing(ctx, args) if verify and args.with_state and args.fingerprints else None
    with database_request(ctx.warnings):
        output = _run(ctx, args, routing=routing)
    if routing is not None and routing != _routing(ctx, args):
        raise ReaderError('source_changed_during_read: 线程归属或记忆资格已变，请重新核对')
    if verify and before != _snapshot(ctx.root, args):
        raise ReaderError('source_changed_during_read: 核查期间来源发生变化，请重新执行 check')
    return output
