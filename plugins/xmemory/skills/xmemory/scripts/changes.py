"""同范围两次盘点的差异。来源仍由 Reader 读取，身份和内容分开对照，不推断采纳或遗忘。"""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re

import overview
import sources

SCHEMA = 'xmemory/changes-v1'
CHECKPOINT = 'xmemory/checkpoint-v1'
HASH = re.compile('[0-9a-f]{64}')
ACTIVITY = ('updated_at', 'step_count', 'event_count', 'file_size', 'file_mtime_ns', 'last_message_at')


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def scope(args):
    """范围不同的清单不能互证来源消失。范围键不回显调用者的输入路径。"""
    if args.reviewed or args.revision is not None:
        if (not args.reviewed or not args.revision or args.kind not in overview.ROLES
                or args.summary or args.only_changes):
            raise sources.Failure('checkpoint_scope', '请在 overview 或 activity 完整视图中同时指定 --reviewed ID 和 --revision')
    if args.only_changes and not args.baseline:
        raise sources.Failure('baseline_required', '仅查看变化需要 --baseline 指定上次的完整清单')
    if args.kind != 'sessions' and (args.session_root or args.include_subagents):
        raise sources.Failure('memory_scope', '会话参数只用于 --kind sessions')
    if args.version and (args.client != 'codex' or args.kind == 'sessions' or args.input):
        raise sources.Failure('version_scope', '--version 只限定本机 Codex 原生记忆')
    if args.kind in overview.ROLES:
        overview.file_scope(args)
    elif args.maintenance_thread:
        raise sources.Failure('overview_scope', '按线程排除时使用 --exclude-session')
    if args.with_state and (args.kind != 'memory' or args.client != 'codex' or args.input):
        raise sources.Failure('state_scope', '--with-state 只用于本机 Codex 原生记忆核对')
    if args.resolve_project and (args.client == 'codex' or args.kind != 'memory' or args.input
                                 or args.source in ('file', 'sqlite')):
        raise sources.Failure('project_scope', '只在允许发现工作区的非 Codex 本机记忆盘点使用 --resolve-project')
    if args.input and args.session_root:
        raise sources.Failure('input_scope_conflict', '独立材料和客户端原件分开盘点')
    if not args.input and not args.source:
        args.source = 'both' if args.kind == 'sessions' or args.client == 'codex' or args.resolve_project else 'file'
    root = args.input or args.session_root or Path.home()
    fields = [args.client, args.kind, args.source, bool(args.input), bool(args.session_root),
              str(Path(root).expanduser().resolve()), args.with_state, args.include_subagents, args.resolve_project,
              str(Path(args.project).expanduser().resolve()) if args.project else None,
              sorted(set(args.exclude_session))]
    # 未限版本的老清单继续使用原有范围键。
    if args.version:
        fields.append(args.version)
    return digest(fields)


def revision(key, items, maintenance, checkpoint=False):
    if checkpoint:
        return digest([CHECKPOINT, key, items, maintenance])
    # 常规清单和旧版清单保留原校验方式。仅汇总复核需要跨轮沿用维护身份。
    return digest([key, items, maintenance] if maintenance else [key, items])


def baseline(path, key):
    if path is None:
        return None, None, [], False
    try:
        data = json.loads(path.expanduser().read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('schema') not in (SCHEMA, CHECKPOINT):
            raise ValueError
        checkpoint = data['schema'] == CHECKPOINT
        if data.get('scope') != key:
            raise sources.Failure('scope_changed', '来源或筛选范围不同，请使用同范围清单或重新建立基线')
        items = data['snapshot']
        maintenance = data.get('maintenance_threads', [])
        if (not isinstance(maintenance, list) or not all(isinstance(s, str) for s in maintenance)
                or not isinstance(items, dict) or data['revision'] != revision(key, items, maintenance, checkpoint)
                or (checkpoint and data['scan_complete'] is not False)
                or type(data['scan_complete']) is not bool or data['tracked'] != len(items)):
            raise ValueError
        for rows in items.values():
            if not isinstance(rows, list) or not rows or not all(valid_copy(row) for row in rows):
                raise ValueError
        return items, data['scan_complete'], maintenance, checkpoint
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
        raise sources.Failure('invalid_baseline', '请提供上次 changes 的完整 JSON 输出，不能用汇总或残缺文件') from None


def valid_copy(row):
    return (isinstance(row, dict) and row.get('backend') in ('file', 'sqlite')
            and row.get('version') in (None, 'v1', 'v2')
            and all(isinstance(row.get(k), str) and row[k] for k in ('role', 'ref'))
            and ('project' not in row or isinstance(row['project'], str))
            and 'digest' in row and (row['digest'] is None or
                                      (isinstance(row['digest'], str) and HASH.fullmatch(row['digest']) is not None)))


def collect(args):
    if args.kind != 'sessions':
        cmd = ['memory', 'check', '--fingerprints']
        if args.resolve_project:
            cmd.append('--resolve-project')
        if args.kind in overview.ROLES:
            cmd.extend(['--role', *overview.ROLES[args.kind]])
            for sid in sorted(overview.maintenance_ids(args)):
                cmd.append('--mark-thread=' + sid)
        elif args.client == 'codex' and not args.input:
            cmd.extend(['--role', 'session_summary', 'raw_extract', 'note'])
    else:
        cmd = ['sessions', 'list', '--max-sessions', '10000']
        if args.session_root:
            cmd.append('--root=' + args.session_root)
        if args.include_subagents:
            cmd.append('--include-subagents')
    pages = sources.inventory(args, *cmd)
    if args.kind != 'sessions' and not all(p['coverage'].get('fingerprints') for p in pages):
        raise sources.Failure('reader_incompatible', sources.UPGRADE)
    return pages


def identify(args, row):
    """同一个线程的多个版本和后端只有一项。无原生线程的文档按完整路径或独立记录 ID 区分。"""
    if args.kind == 'sessions':
        sid = row.get('session_id')
        if not isinstance(sid, str) or not sid or not row.get('session_ref'):
            raise sources.Failure('missing_identity', '会话身份缺失，请用 Reader 检查来源')
        return 'session:' + sid, sid
    sid = row.get('thread_id')
    if (sid is not None and not isinstance(sid, str)) or not isinstance(row.get('source_ref'), str):
        raise sources.Failure('missing_identity', '缺少可核对的来源引用')
    if sid and not args.input and args.client == 'codex':
        return 'thread:' + sid, sid
    return ('record:' if args.input else 'file:') + row['source_ref'], sid


def representation(args, row):
    if args.kind == 'sessions':
        signals = {k: row[k] for k in ACTIVITY if row.get(k) is not None}
        # 同一逻辑线程可能有多段，单用 session_ref 会把它们覆盖。
        item = dict(ref=row['session_ref'], role=row.get('representation') or 'session',
                    backend=row.get('backend'), digest=digest(signals) if signals else None)
        if row.get('source') and not args.input:
            item['path'] = row['source']
        if row.get('parent_session_id'):
            item['parent'] = row['parent_session_id']
        if row.get('step_count') == 0:
            item['empty_index'] = True
        return item
    token = row.get('content_sha256')
    item = dict(ref=row['source_ref'], role=row.get('role'), backend=row.get('backend'), digest=token)
    if row.get('version'):
        item['version'] = row['version']
    if row.get('comparison') in ('different', 'ambiguous', 'unverified'):
        item['comparison'] = row['comparison']
    return item


def snapshot(args, pages, previous):
    entries, skipped = defaultdict(list), set()
    warnings = {w for page in pages for w in sources.warning_codes(page)}
    for page in pages:
        for row in page['items']:
            if args.kind in overview.ROLES:
                for key, item in overview.entries(args, row, warnings, previous):
                    if item is None:
                        skipped.add(key)
                        continue
                    if not valid_copy(item):
                        raise sources.Failure('invalid_inventory', sources.UPGRADE)
                    if not item['digest']:
                        warnings.add('revision_unknown')
                    entries[key].append(item)
                continue
            key, sid = identify(args, row)
            try:
                sources.check_session(args, sid, row.get('memory_mode'))
            except sources.Failure:
                skipped.add(key)
                continue
            if args.exclude_session and not sid:
                warnings.add('exclusion_unresolved')
                skipped.add(key)
                continue
            if args.with_state and sid and row.get('memory_mode') != 'enabled':
                warnings.add('thread_metadata_missing')
                skipped.add(key)
                continue
            item = representation(args, row)
            project = row.get('project')
            if isinstance(project, dict):
                project = project.get('path')
            if project:
                item['project'] = project
            if not valid_copy(item):
                raise sources.Failure('invalid_inventory', sources.UPGRADE)
            if not item['digest']:
                warnings.add('revision_unknown')
            entries[key].append(item)
    for key in skipped:
        entries.pop(key, None)
    current = {k: sorted(entries[k], key=digest) for k in sorted(entries)}
    return current, skipped, sorted(warnings)


def difference(previous, current, sessions):
    """先比较可用正文集合，再比较位置。只缩减材料时保留旧知识。"""
    if not current:
        return 'not_observed'
    if any(not r.get('digest') for r in current):
        return 'unverified'
    if not previous:
        return 'new'
    if previous == current:
        return 'no_activity_signal' if sessions else 'unchanged'
    if sessions:
        return 'activity'
    if any(not r.get('digest') for r in previous):
        return 'unverified'
    if {r.get('version') for r in current} - {r.get('version') for r in previous}:
        return 'version_added'

    def bodies(rows):
        return {(r['role'], r.get('version'), r['digest']) for r in rows}

    old, now = bodies(previous), bodies(current)
    if now - old:
        return 'changed'
    if old - now:
        return 'less_evidence'
    if {r.get('project') for r in current if r.get('project')} - {r.get('project') for r in previous}:
        return 'project_changed'
    return 'locations_only'


def checkpoint(args, result, old, current, maintenance, covered):
    """从上次可信基线出发，只替换本轮明确核过的独立条目。"""
    if args.revision != result['revision']:
        raise sources.Failure('source_changed', '来源或维护范围已变化，请重新盘点后选择已核对的条目')
    if not covered or set(result['warnings']) - {'maintenance_overlap'}:
        raise sources.Failure('incomplete_scan', '存在无法限定到单项的盘点缺口，请保留原基线并重新盘点')
    kept = dict(old or {})
    reviewed = sorted(set(args.reviewed))
    for name in reviewed:
        rows = current.get(name)
        if (difference(kept.get(name), rows, False) not in ('new', 'changed')
                or any(row.get('partial') for row in rows)):
            raise sources.Failure('unreviewable_change', '只能选择本轮完整可见的新增或变更条目，请核对清单中的 ID')
        kept[name] = rows
    return dict(result, schema=CHECKPOINT, scan_complete=False, snapshot=kept, tracked=len(kept),
                reviewed=reviewed, source_revision=result['revision'],
                revision=revision(result['scope'], kept, maintenance, checkpoint=True))


def run(args):
    key = scope(args)
    old, old_complete, inherited, prior_checkpoint = baseline(args.baseline, key)
    if args.reviewed and old_complete is False and not prior_checkpoint:
        raise sources.Failure('incomplete_baseline', '请从上次完整基线或已核对的部分基线继续，不能沿用未完成的盘点')
    maintenance = []
    if args.kind in overview.ROLES:
        args.maintenance_thread.extend(inherited)
        maintenance = sorted(overview.maintenance_ids(args))
    pages = collect(args)
    current, skipped, warnings = snapshot(args, pages, old or {})
    source = args.source or pages[0]['coverage'].get('source')
    if args.input and not source:
        source = 'file' if Path(args.input).suffix.lower() == '.jsonl' else 'sqlite'
    unresolved = {'revision_unknown', 'exclusion_unresolved', 'thread_metadata_missing',
                  'maintenance_overlap'}.intersection(warnings)
    complete = pages[-1]['coverage']['scan_complete'] and not unresolved
    result = dict(schema=SCHEMA, scope=key, client=args.client, kind=args.kind, source=source,
                  model_calls=0, warnings=warnings, scan_complete=complete, baseline_scan_complete=old_complete,
                  tracked=len(current), excluded=len(skipped), revision=revision(key, current, maintenance))
    if args.kind in overview.ROLES:
        result['review_only'] = True
        if maintenance and not args.summary:
            result['maintenance_threads'] = maintenance
    if args.version:
        result['version'] = args.version
    if prior_checkpoint:
        result['baseline_checkpoint'] = True
    if args.kind != 'sessions':
        result['privacy'] = pages[-1]['coverage'].get('privacy', {})
        result['conflicts'] = sum(any(r.get('comparison') in ('different', 'ambiguous') for r in rows)
                                  for rows in current.values())
    if args.reviewed:
        return checkpoint(args, result, old, current, maintenance, pages[-1]['coverage']['scan_complete'])
    counts, changes = Counter(), []
    if old is not None:
        for name in sorted((old.keys() | current.keys()) - skipped):
            state = difference(old.get(name), current.get(name), args.kind == 'sessions')
            counts[state] += 1
            if state not in ('unchanged', 'no_activity_signal'):
                change = dict(id=name, state=state)
                if args.only_changes and name in current:
                    change['sources'] = current[name]
                changes.append(change)
    result.update(compared=old is not None, counts=dict(counts))
    if not args.summary:
        result['changes'] = changes
        if not args.only_changes:
            result['snapshot'] = current
    return result
