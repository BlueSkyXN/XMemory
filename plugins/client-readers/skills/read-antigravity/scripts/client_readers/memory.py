"""原生记忆的定位、元数据、字面检索与分段；不写任何来源。"""
import ast
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

from .common import PrivacyReport, ReaderError, iso, redact, scrub, is_notice
from .sessions import match_start, project_matches
from . import runtime

MAX_MEMORY_BYTES = 8 * 1024 * 1024

LAYOUTS = ('zcode-project', 'claude-project', 'codex-v1', 'codex-v2', 'codex-automation',
           'workbuddy-workspace', 'workbuddy-user', 'workbuddy-persona', 'qodercn-cli-project',
           'qodercn-desktop', 'qodercn-legacy')
STATUSES = ('ok', 'empty', 'orphan', 'ambiguous', 'unmounted', 'unofficial', 'unsupported')
BASES = ('zcode_path_hash', 'zcode_identity_hash', 'encoded_cwd', 'session_cwd',
         'automation_cwds', 'project_arg', 'workspace_path', 'none')
ROLES = ('index', 'topic', 'consolidated', 'session_summary', 'raw_extract', 'daily',
         'note', 'profile', 'persona', 'skill', 'automation', 'process_log', 'instructions',
         'activity', 'backup', 'unknown')


def scalar(value):
    value = value.strip()
    if not value:
        return ''
    if value.startswith(('"', "'", '[')):
        try:
            item = json.loads(value)
        except ValueError:
            try:
                item = ast.literal_eval(value)
            except (ValueError, SyntaxError):
                if value.startswith('[') and value.endswith(']') and not any(c in value[1:-1] for c in '[]{}'):
                    item = [scalar(x) for x in value[1:-1].split(',') if x.strip()]
                else:
                    raise ValueError('unsupported scalar')
        if isinstance(item, (str, int, float, bool)) or item is None:
            return item
        if isinstance(item, list) and all(isinstance(x, (str, int, float, bool)) or x is None for x in item):
            return item
        raise ValueError('unsupported nested value')
    if value in ('true', 'false', 'null', '~'):
        return {'true': True, 'false': False, 'null': None, '~': None}[value]
    if value.startswith(('|', '>', '{', '&', '*', '!')):
        raise ValueError('unsupported YAML construct')
    return value


def frontmatter(text, warnings=None, path='', partial=None):
    warnings = [] if warnings is None else warnings
    partial = [] if partial is None else partial
    if not text.startswith(('---\n', '---\r\n')):
        return {}
    lines = text.splitlines()
    try:
        end = lines.index('---', 1)
    except ValueError:
        partial.append('line:1')
        warnings.append('frontmatter_partial: ' + str(path) + '; missing_delimiter')
        return {}
    rows = []
    for number, line in enumerate(lines[1:end], 2):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        leading = line[:len(line) - len(line.lstrip(' \t'))]
        rows.append((number, len(leading.expandtabs(8)), line.strip(), '\t' in leading))
    invalid_lines = set()

    def reject(key, block):
        if key not in partial:
            partial.append(key)
        invalid_lines.update(row[0] for row in block)

    def mapping(block, indent, prefix='', depth=0):
        result, seen, position = {}, set(), 0
        while position < len(block):
            row = block[position]
            number, level, content, tab = row
            match = re.fullmatch(r'([\w.-]+):\s*(.*)', content)
            stop = position + 1
            while stop < len(block) and block[stop][1] > level:
                if (match and match[2] and block[stop][3] and
                        re.fullmatch(r'[\w.-]+:\s*.*', block[stop][2])):
                    break
                stop += 1
            children = block[position + 1:stop]
            key = prefix + match[1] if match else 'line:' + str(number)
            if not match or level != indent or tab:
                reject(key, block[position:stop])
            elif match[1] in seen:
                reject(key, block[position:stop])
            else:
                seen.add(match[1])
                try:
                    result[match[1]] = value_for(key, match[2], children, depth)
                except ValueError:
                    reject(key, block[position:stop])
            position = stop
        return result

    def value_for(key, value, children, depth):
        if value:
            parsed = scalar(value)
            if not children:
                return parsed
            if value.startswith(('"', "'", '[')) or any(row[3] or row[2].startswith('- ') for row in children):
                raise ValueError('unsupported continuation')
            return scalar(' '.join([value.strip(), *(row[2] for row in children)]))
        if not children:
            return ''
        level = children[0][1]
        if children[0][2].startswith('- '):
            values = []
            for _, indent, content, tab in children:
                if tab or indent != level or not content.startswith('- '):
                    raise ValueError('unsupported list indentation')
                raw = content[2:].strip()
                if not raw or raw.startswith('- ') or (not raw.startswith(('"', "'")) and re.search(r':(?:\s|$)', raw)):
                    raise ValueError('unsupported list mapping')
                parsed = scalar(raw)
                if isinstance(parsed, (list, dict)):
                    raise ValueError('unsupported nested list')
                values.append(parsed)
            return values
        if depth:
            raise ValueError('unsupported mapping depth')
        if not re.fullmatch(r'[\w.-]+:\s*.*', children[0][2]):
            raise ValueError('unsupported empty value block')
        return mapping(children, level, key + '.', depth + 1)

    result = mapping(rows, 0)
    if partial:
        warnings.append('frontmatter_partial: ' + str(path) + '; keys=' + ','.join(partial) +
                        '; lines=' + str(len(invalid_lines)))
    return result


def outline(text):
    """字符偏移基于完整遮蔽后的文本；代码围栏内的 # 不算标题。"""
    result, offset, fence = [], 0, None
    for line in text.splitlines(keepends=True):
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)', line.rstrip('\r\n'))
        if marker:
            token, suffix = marker.groups()
            if fence is None and (token[0] == '~' or '`' not in suffix):
                fence = token
            elif fence and token.startswith(fence) and not suffix.strip(' \t'):
                fence = None
        elif fence is None:
            match = re.match(r'^ {0,3}(#{1,6})[ \t]+(.+?)\s*#*\s*$', line.rstrip('\r\n'))
            if match:
                result.append(dict(section=len(result), level=len(match[1]), title=match[2], text_offset=offset))
        offset += len(line)
    return result


def path_exists(path):
    path = Path(path)
    parts = path.parts
    if len(parts) >= 3 and parts[1] == 'Volumes' and not Path(*parts[:3]).exists():
        return 'unmounted'
    return path.exists()


def inode(path):
    try:
        value = Path(path).stat()
        return value.st_dev, value.st_ino
    except OSError:
        return None


def store(path, layout, scope, owners=(), basis='none', status=None, files=None, **extra):
    owners = sorted(set(str(x) for x in owners if x))
    project = dict(path=owners[0], basis=basis) if len(owners) == 1 else None
    if status is None:
        status = 'ambiguous' if len(owners) > 1 else ('orphan' if scope == 'project' and not owners else 'ok')
        if project and path_exists(project['path']) == 'unmounted':
            status = 'unmounted'
    return dict(path=str(path), layout=layout, scope=scope, project=project,
                candidates=owners if len(owners) > 1 else [], status=status, aliases=[],
                files=0, latest_mtime=None, near=[], recent_injection=None,
                _files=files, **extra)


def store_paths(item, warnings):
    root = Path(item['path'])
    paths = item['_files'] if item.get('_files') is not None else sorted(root.rglob('*'))
    excluded = item.get('_exclude', ())
    for path in paths:
        path = Path(path)
        if not path.is_file():
            continue
        try:
            relative = path.relative_to(root)
            if '.git' in relative.parts or '.DS_Store' in relative.parts or any(relative.parts[0] == x for x in excluded):
                continue
            if not path.resolve().is_relative_to(root.resolve()):
                warnings.append('outside_store_symlink: ' + str(path))
                continue
        except (OSError, ValueError):
            continue
        yield path


def deduplicate_stores(stores):
    result, seen = [], {}
    for item in stores:
        key = inode(item['path'])
        if key is not None and key in seen:
            original = seen[key]
            if item['path'] != original['path']:
                original['aliases'].append(item['path'])
            original['aliases'].extend(item['aliases'])
        else:
            result.append(item)
            if key is not None:
                seen[key] = item
    return result


def links(text, root, index):
    targets = []
    for raw in re.findall(r'\[[^\]]*\]\(([^\s)]+)(?:\s+"[^"]*")?\)', text):
        try:
            parsed = urlsplit(raw)
        except ValueError:
            continue
        if parsed.scheme or parsed.netloc or not parsed.path:
            continue
        targets.append(index.parent / unquote(parsed.path))
    for raw in re.findall(r'\[\[([^\]]+)\]\]', text):
        name = raw.split('|', 1)[0].split('#', 1)[0]
        if name:
            path = Path(name)
            targets.append(index.parent / (name if path.suffix else name + '.md'))
    return {str(p.resolve()) for p in targets if p.resolve().is_relative_to(root.resolve())}


def file_version(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


class FileChanged(OSError):
    pass


class MemoryFileTooLarge(OSError):
    def __init__(self, size):
        super().__init__(f'memory_file_too_large: size={size}; limit={MAX_MEMORY_BYTES}')


def read_warning(path, exc):
    if isinstance(exc, MemoryFileTooLarge):
        return f'{exc}; {path}'
    reason = 'source_changed_during_read' if isinstance(exc, FileChanged) else 'memory_read_error'
    return reason + ': ' + str(path)


def read_file_bytes(entry, *, header_only=False):
    path = Path(entry['path'])
    root = Path(entry['_store']).resolve()
    with path.open('rb') as stream:
        opened = os.fstat(stream.fileno())
        if file_version(opened) != entry['_version'] or not path.resolve().is_relative_to(root):
            raise FileChanged()
        if opened.st_size > MAX_MEMORY_BYTES:
            raise MemoryFileTooLarge(opened.st_size)
        # 不能只靠打开前的大小判断。多读一个字节也能识别读取中增长的文件。
        if header_only:
            data = stream.readline(512)
        else:
            data = stream.read(opened.st_size + 1)
        if ((not header_only and len(data) != opened.st_size) or file_version(os.fstat(stream.fileno())) != entry['_version'] or
                file_version(path.stat()) != entry['_version'] or not path.resolve().is_relative_to(root)):
            raise FileChanged()
    return data


def file_entry(ctx, item, path):
    stat = path.stat()
    entry = dict(path=str(path), rel=path.relative_to(item['path']).as_posix(),
                role=ctx.adapter.role(item, path), size=stat.st_size, mtime=iso(stat.st_mtime),
                sha256=None, frontmatter={}, frontmatter_partial=[], native_session=None,
                project=item['project'], indexed=None, duplicate_of=[], same_session_as=[], migrated=None,
                _store=item['path'], _version=file_version(stat),
                _warnings=list(item.get('_session_warnings', [])))
    if item['candidates']:
        entry.update(candidates=item['candidates'], store_status=item['status'])
        # Codex 自动化可显式配置多个工作区，其他项目目录的多个候选表示归属未定。
        if ctx.projects and item['layout'] != 'codex-automation' and getattr(ctx, 'command', None) == 'memory':
            entry['_ambiguous'] = True
            entry['_warnings'].append('ambiguous_project: ' + item['path'] + '；请核对候选目录后按原件读取')
    return entry


def describe_file(ctx, item, entry, raw, include_outline, privacy, location):
    entry['sha256'] = hashlib.sha256(raw).hexdigest()
    text = ''
    if Path(entry['path']).suffix.lower() == '.md' or entry['role'] == 'backup':
        text = privacy.check(raw.decode('utf-8'), location, redact)
        if text is None:
            return None
        meta = entry['frontmatter'] = frontmatter(text, entry['_warnings'], entry['path'], entry['frontmatter_partial'])
        nested = meta.get('metadata')
        native = nested.get('originSessionId') if isinstance(nested, dict) else None
        field = 'metadata.originSessionId'
        if not native:
            native, field = meta.get('originSessionId'), 'originSessionId'
        if isinstance(native, str) and native:
            entry['native_session'] = dict(client=ctx.client, id=native, **{'from': field})
    if hasattr(ctx.adapter, 'annotate'):
        ctx.adapter.annotate(ctx, item, entry, text)
    if include_outline:
        entry['outline'] = outline(text)
    return text


def catalogue(ctx, include_outline=False, include_backups=False):
    stores = deduplicate_stores(ctx.adapter.locate(ctx))
    entries, hashes, sessions = [], defaultdict(list), defaultdict(list)
    for item in stores:
        own, indexed, indexes = [], set(), []
        item.setdefault('_warnings', [])
        paths = list(store_paths(item, item['_warnings']))
        for path in paths:
            try:
                entry = file_entry(ctx, item, path)
                text = ''
                if not entry.get('_ambiguous') and (path.suffix.lower() == '.md' or
                                                   (entry['role'] == 'backup' and include_backups)):
                    report = PrivacyReport()
                    text = describe_file(ctx, item, entry, read_file_bytes(entry), include_outline, report,
                                         f'file:{len(entries) + 1}')
                    if getattr(ctx, 'memory_action', None) not in ('read', 'search'):
                        entry['_warnings'].extend(report.warnings)
                    if text is None:
                        text = ''
                if entry['role'] == 'index':
                    targets = links(text, Path(item['path']), path)
                    indexes.append((entry, targets))
                    indexed.update(targets)
                if entry['sha256']:
                    hashes[entry['sha256']].append(entry)
                if entry['native_session']:
                    native = entry['native_session']
                    sessions[(native['client'], native['id'])].append(entry)
                entries.append(entry)
                own.append(entry)
            except (OSError, UnicodeError, ValueError) as exc:
                warning = read_warning(path, exc)
                item['_warnings'].append(warning)
                item.setdefault('_failed_files', []).append(dict(
                    path=str(path), rel=path.relative_to(item['path']).as_posix(), role=ctx.adapter.role(item, path),
                    _unreadable=True, _warnings=[warning]))
        if indexes:
            actual = {str(Path(e['path']).resolve()) for e in own}
            for entry in own:
                entry['indexed'] = str(Path(entry['path']).resolve()) in indexed
            for index, targets in indexes:
                index['_warnings'].extend('missing_index_target: ' + missing for missing in sorted(targets - actual))
        item['_file_warnings'] = [warning for entry in own for warning in entry['_warnings']]
        item['files'] = sum(e['role'] != 'backup' for e in own)
        item['latest_mtime'] = max((e['mtime'] for e in own if e['role'] != 'backup'), default=None)
        if item['layout'] in ('codex-v1', 'codex-v2'):
            item['last_written'] = item['latest_mtime']
        if not item['files'] and item['status'] == 'ok':
            item['status'] = 'empty'
    for group in hashes.values():
        for entry in group:
            entry['duplicate_of'] = sorted(set(e['path'] for e in group if e['path'] != entry['path']))
    for group in sessions.values():
        for entry in group:
            entry['same_session_as'] = sorted(e['path'] for e in group if e is not entry and e['role'] == 'session_summary')
    ctx._memory_warnings = {warning for item in stores for warning in
                            item['_warnings'] + item['_file_warnings']}
    return stores, entries


def public(item):
    return {key: value for key, value in item.items() if not key.startswith('_')}


def selected_project(item, projects):
    if not projects:
        return True
    candidates = ([item['project']['path']] if item.get('project') else []) + item.get('candidates', [])
    return any(project_contains(path, wanted) for path in candidates for wanted in projects)


def project_contains(path, wanted):
    if project_matches(path, wanted):
        return True
    target = inode(Path(wanted).expanduser())
    actual = Path(path).expanduser()
    return target is not None and any(inode(parent) == target for parent in (actual, *actual.parents))


def envelope(ctx, action, items, offset=0, limit=40, schema='memory', *, total_items=None):
    if total_items is None:
        total_items = len(items)
        page = items[offset:offset + limit]
    else:
        page = items
    more = offset + len(page) < total_items
    local = {warning for item in page for warning in item.get('_warnings', []) +
             (item.get('_file_warnings', []) if action == 'locate' else [])}
    warnings = list(dict.fromkeys([*ctx.warnings, *sorted(local)]))
    outside = getattr(ctx, '_memory_warnings', set()) - local - set(ctx.warnings)
    result = dict(schema='client-readers/' + schema + '-v1', client=ctx.client, action=action,
                data_root=str(ctx.root), warnings=warnings,
                warnings_outside_filter=sum(not is_notice(w) for w in outside), runtime=runtime.describe(),
                coverage=dict(scan_complete=not any(not is_notice(w) for w in warnings) and not more, total_items=total_items),
                has_more=more, next_offset=offset + len(page) if more else None,
                items=[])
    if schema == 'memory':
        result['object_type'] = 'memory'
    if ctx.file_only:
        result['metadata_scope'] = 'store' if getattr(ctx, 'resolve_project', False) else 'file'
    if action == 'locate':
        summary = {}
        for item in items:
            counts = summary.setdefault(item['layout'], {})
            counts[item['status']] = counts.get(item['status'], 0) + 1
        result['summary'] = summary
    if hasattr(ctx, 'known_non_memory'):
        result['known_non_memory'] = ctx.known_non_memory
    result = scrub(result)
    for entry in page:
        fields = public(entry)
        # 正文先按完整文件脱敏再分页。不能把跨页的半个引号当成预检失败。
        text = fields.pop('text', None)
        item = scrub(fields)
        if text is not None:
            item['text'] = text
        result['items'].append(item)
    return result


def path_in_store(item, requested):
    """仅校验已知 store 中选定的文件，不打开同目录正文。"""
    root = Path(item['path'])
    resolved = root.resolve()
    if requested.is_relative_to(resolved):
        rel = requested.relative_to(resolved)
    else:
        # APFS 大小写别名/同一已知目录的其他拼法；从已认证的目录重建相对路径。
        root_id = inode(resolved)
        alias = next((p for p in requested.parents if root_id and inode(p) == root_id), None)
        if alias is None:
            return None
        rel = requested.relative_to(alias)
    if not rel.parts:
        return None
    if '.git' in rel.parts or '.DS_Store' in rel.parts or rel.parts[0] in item.get('_exclude', ()):
        return None
    path = root / rel
    allowed = item['_files']
    if allowed is not None and not any(p.resolve() == path.resolve() for p in allowed):
        return None
    return path if path.is_file() else None


def read_files(ctx, args):
    stores = [s for s in deduplicate_stores(ctx.adapter.locate(ctx)) if not s.get('_ownership_skipped')]
    ctx._memory_warnings = {w for s in stores for w in s.get('_warnings', [])}
    if args.store:
        root = Path(args.store).expanduser().resolve()
        stores = [s for s in stores if Path(s['path']).resolve() == root or
                  (inode(root) is not None and inode(s['path']) == inode(root))]
        if not stores:
            raise ReaderError('not_in_store: 未知的客户端存储位置')
    if args.action == 'read':
        matched_entries = []
        for target in ctx.memory_targets:
            found = None
            for item in stores:
                path = path_in_store(item, target)
                if path is None:
                    continue
                entry = file_entry(ctx, item, path)
                if entry['role'] == 'unknown' or (entry['role'] != 'backup' and path.suffix.lower() != '.md'):
                    raise ReaderError('unsupported_memory_file')
                if entry['role'] == 'backup' and not args.include_backups:
                    raise ReaderError('backup_skipped: 显式 --include-backups 才读取正文')
                # Codex 的会话摘要在文件头声明 cwd，需在该页打开后校验。
                file_project = ctx.client == 'codex' and entry['role'] == 'session_summary' and ctx.projects
                if (not file_project and not selected_project(item, ctx.projects)) or (args.role and entry['role'] not in args.role):
                    continue
                entry['_file_store'] = item
                found = entry
                break
            if found is None:
                raise ReaderError('not_in_store: 文件不在本客户端已知 store 中')
            matched_entries.append(found)
            ctx._memory_warnings.update(found['_warnings'])
        return render_files(ctx, args, matched_entries)
    entries = []
    for item in stores:
        if not selected_project(item, ctx.projects):
            continue
        store_warnings = list(item.get('_warnings', []))
        before_count = len(entries)
        for path in store_paths(item, store_warnings):
            role = ctx.adapter.role(item, path)
            if role == 'unknown' or (args.role and role not in args.role):
                continue
            if not (path.suffix.lower() == '.md' or (args.include_backups and role == 'backup')):
                continue
            try:
                if args.action == 'search':
                    entry = file_entry(ctx, item, path)
                    entry['_file_store'] = item
                    entries.append(entry)
                else:
                    stat = path.stat()
                    entries.append(dict(path=str(path), store=item['path'], role=role,
                                        size=stat.st_size, mtime=iso(stat.st_mtime),
                                        project=item['project'], candidates=item['candidates'],
                                        store_status=item['status'], _warnings=store_warnings))
            except OSError as exc:
                ctx.warnings.append('memory_read_error: ' + str(path) + '; ' + type(exc).__name__)
        ctx._memory_warnings.update(store_warnings)
        if len(entries) == before_count and store_warnings:
            ctx.warnings.extend(store_warnings)
    if args.action == 'search':
        return render_files(ctx, args, entries)
    if getattr(args, 'format', 'json') == 'jsonl':
        return inventory_pages(ctx, entries, args.offset, args.limit)
    return envelope(ctx, args.action, entries, args.offset, args.limit)


def inventory_pages(ctx, entries, offset, limit):
    """同一清单沿用一次定位和归属解析结果。空清单也输出一页，保留告警。"""
    while offset is not None:
        page = envelope(ctx, 'files', entries, offset, limit)
        yield page
        offset = page['next_offset']


def _normalized_paths(raw):
    values = [raw] if isinstance(raw, str) else list(raw or ())
    return [Path(p).expanduser().resolve() for p in values]


def run(ctx, args):
    ctx.command = 'memory'
    ctx.memory_action = args.action
    ctx.memory_version = getattr(args, 'version', None)
    if ctx.memory_version and ctx.client != 'codex':
        raise ReaderError('version_requires_codex')
    if getattr(args, 'source', None) == 'file' and (args.catalog_metadata or args.resolve_project):
        raise ReaderError('file_only: 编目或外部归属解析可能打开数据库')
    if not args.path and (args.action in ('check', 'jobs') or any(
            getattr(args, k, None) for k in ('source', 'input', 'ref', 'thread', 'with_state'))):
        from . import native_memory
        return native_memory.run(ctx, args)
    ctx.file_only = (args.action == 'files' or (not args.catalog_metadata and
                     (args.action == 'read' or (args.action == 'search' and (not ctx.projects or ctx.client != 'codex')))))
    if args.action == 'files' and ctx.projects and ctx.client == 'codex':
        raise ReaderError('project_metadata_required: Codex 全局记忆按文件头部归属项目，请用 memory list --project')
    ctx.resolve_project = (ctx.file_only and getattr(args, 'source', None) != 'file' and
                           (bool(getattr(args, 'resolve_project', False)) or
                            (bool(ctx.projects) and ctx.client != 'workbuddy')))
    ctx.include_recent_injection = args.action == 'locate'
    ctx.memory_targets = _normalized_paths(args.path) if args.action == 'read' else []
    if getattr(args, 'format', 'json') == 'jsonl' and args.action != 'files' and len(ctx.memory_targets) != 1:
        raise ReaderError('single_path_required: JSONL 支持 memory files 或 memory read --path 单个文件')
    if args.action == 'read':
        if len(ctx.memory_targets) > 1 and (args.section is not None or args.text_offset):
            raise ReaderError('single_path_required: --section 与 --text-offset 仅用于单文件展开')
        for target in ctx.memory_targets:
            if target.suffix.lower() not in ('.md', '.bak'):
                raise ReaderError('unsupported_memory_file: memory 读取原生记忆文件。会话原件用 sessions read')
        ctx.memory_target = (ctx.memory_targets[0] if len(ctx.memory_targets) == 1
                             else (Path(args.store).expanduser().resolve() if args.store else None))
    else:
        ctx.memory_target = Path(args.store).expanduser().resolve() if args.store else None
    if ctx.file_only:
        return read_files(ctx, args)
    stores, files = catalogue(ctx, args.outline, args.include_backups)
    selected_stores = [s for s in stores if not s.get('_ownership_skipped')]
    if args.store:
        requested = Path(args.store).expanduser().resolve()
        selected_stores = [s for s in stores if Path(s['path']).resolve() == requested or
                           (inode(requested) is not None and inode(s['path']) == inode(requested))]
        if not selected_stores:
            raise ReaderError('not_in_store: 未知的客户端存储位置')
    # 编目失败的文件没有正文，无法进入命中页。按本次范围保留缺口，不能据此断言无匹配。
    failed = []
    for item in selected_stores:
        for entry in item.get('_failed_files', ()):
            if args.role and entry['role'] not in args.role:
                continue
            # Codex 摘要要读到文件头才能排除其他项目。
            if not selected_project(item, ctx.projects) and not (ctx.client == 'codex' and entry['role'] == 'session_summary'):
                continue
            if args.action == 'read':
                failed.append(entry)
            elif args.action in ('list', 'search') or (args.action == 'locate' and ctx.projects and ctx.client == 'codex'):
                ctx.warnings.extend(entry['_warnings'])
    selected_stores = [s for s in selected_stores if selected_project(s, ctx.projects) or
                       (ctx.client == 'codex' and s['layout'] in ('codex-v1', 'codex-v2') and
                        any(e['_store'] == s['path'] and selected_project(e, ctx.projects) for e in files))]
    allowed = {s['path'] for s in selected_stores}
    selected = [e for e in files if e['_store'] in allowed and (not args.role or e['role'] in args.role)]
    if ctx.client == 'codex' and ctx.projects:
        selected = [e for e in selected if selected_project(e, ctx.projects)]
    if args.action == 'locate':
        return envelope(ctx, args.action, selected_stores, args.offset, args.limit)
    if args.action == 'list':
        return envelope(ctx, args.action, selected, args.offset, args.limit)
    if args.action == 'read':
        matched_entries = []
        for requested in ctx.memory_targets:
            matches = [e for e in selected if Path(e['path']).resolve() == requested]
            if not matches:
                matches = [e for e in failed if Path(e['path']).resolve() == requested]
            if not matches and inode(requested) is not None:
                matches = [e for e in selected if inode(e['path']) == inode(requested) and
                           project_contains(str(requested), str(Path(e['_store']).resolve()))]
            if not matches:
                raise ReaderError('not_in_store: 文件不在本客户端已知 store 中')
            if matches[0]['role'] == 'unknown':
                raise ReaderError('unsupported_memory_file')
            if matches[0]['role'] == 'backup' and not args.include_backups:
                raise ReaderError('backup_skipped: 显式 --include-backups 才读取正文')
            matched_entries.append(matches[0])
        selected = matched_entries
    return render_files(ctx, args, selected)


def render_files(ctx, args, selected):
    # 已知路径的范围和顺序已经确定。搜索需要检查正文，以实际命中数分页。
    reading = args.action == 'read'
    total = len(selected) if reading else None
    page = selected[args.offset:args.offset + args.limit] if reading else selected
    results = []
    text = ''
    privacy = PrivacyReport()
    for number, entry in enumerate(page, args.offset + 1 if reading else 1):
        location = f'file:{number}'
        if entry.get('_ambiguous') or entry.get('_unreadable'):
            if reading:
                results.append(entry)
            else:
                ctx.warnings.extend(entry['_warnings'])
            continue
        if entry['role'] == 'backup' and not args.include_backups:
            continue
        if entry['role'] == 'unknown':
            if args.action == 'read':
                raise ReaderError('unsupported_memory_file')
            continue
        try:
            raw = read_file_bytes(entry)
            if ctx.file_only:
                text = describe_file(ctx, entry['_file_store'], entry, raw, args.outline, privacy, location)
            else:
                if hashlib.sha256(raw).hexdigest() != entry['sha256']:
                    raise FileChanged()
                text = privacy.check(raw.decode('utf-8'), location, redact)
            if text is None:
                if reading:
                    results.append({k: entry[k] for k in ('path', 'rel', 'role', '_warnings')})
                continue
            if reading and ctx.file_only and ctx.projects and ctx.client == 'codex' and not selected_project(entry, ctx.projects):
                raise ReaderError('not_in_store: 记忆文件未归属所选项目')
            ctx._memory_warnings.update(entry['_warnings'])
        except (OSError, UnicodeError) as exc:
            warning = read_warning(entry['path'], exc)
            if args.action == 'search':
                ctx.warnings.append(warning)
            else:
                entry['_warnings'].append(warning)
                ctx._memory_warnings.add(warning)
                if isinstance(exc, FileChanged):
                    # 编目时的项目、同源关系和目录不能用于替换后的文件。
                    results.append({k: entry[k] for k in ('path', 'rel', 'role', '_warnings')})
                else:
                    results.append(dict(entry))
            continue
        start, end = args.text_offset, len(text)
        if args.action == 'search':
            pos = match_start(text, args.query.casefold())
            if pos < 0:
                continue
            start = max(0, pos - args.max_chars // 3)
        if args.section is not None:
            headings = entry['outline'] if ctx.file_only and args.outline else outline(text)
            if args.section >= len(headings):
                raise ReaderError('section_not_found')
            start = headings[args.section]['text_offset']
            if args.section + 1 < len(headings):
                end = headings[args.section + 1]['text_offset']
        stop = min(end, start + args.max_chars)
        result = dict(entry, source_ref=entry['path'], text=text[start:stop], text_offset=start,
                      text_chars=len(text), truncated=start > 0 or stop < len(text),
                      next_text_offset=stop if stop < end else None, section_end=end)
        results.append(result)
    ctx.warnings.extend(privacy.warnings)
    output = envelope(ctx, args.action, results, args.offset, args.limit, total_items=total)
    output['coverage']['privacy'] = privacy.counts
    if getattr(args, 'format', 'json') == 'jsonl':
        return text_pages(output, text, args.max_chars)
    return output


def text_pages(first, text, width):
    """从同一次校验、脱敏后的单文件读取中逐页输出，沿用第一页的来源与章节边界。"""
    yield first
    if not first['items']:
        return
    item = first['items'][0]
    start = item.get('next_text_offset')
    if start is None:
        return
    # 保留每页的原件身份和偏移。目录、文件头、查重关系只随第一页传输。
    source = {key: item[key] for key in ('path', 'role', 'source_ref', 'sha256', 'text_chars', 'section_end')}
    while start is not None:
        end = item['section_end']
        stop = min(start + width, end)
        following = stop if stop < end else None
        page = dict(source, text=text[start:stop], text_offset=start, next_text_offset=following, truncated=True)
        yield dict(first, items=[page])
        start = following
