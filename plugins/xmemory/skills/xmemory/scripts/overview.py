"""Codex 汇总只作复核线索。盘点、直接点读和按变化取材使用同一套边界。"""
from collections import defaultdict
import hashlib
import os
import re

import sources
import status


ROLES = {'overview': ('consolidated', 'index'), 'activity': ('activity',)}
TASK = re.compile(r'^Task\s+(\d+)\b', re.I)
TASK_REF = re.compile(r'\[Task\s+(\d+)\]', re.I)
# 独立安装时不能导入 Reader。与 native_memory 一样，只取 rollout 文件名中的逻辑线程。
UUID_TEXT = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
THREAD_MENTION = re.compile(
    rf'rollout-(?:[a-z0-9_-]+-)?({UUID_TEXT})(?:_{UUID_TEXT})?\.jsonl(?:\.zst)?(?![a-z0-9_-]|\.[a-z0-9_])'
    r'|[a-z0-9_-]+', re.I | re.ASCII)


def file_scope(args):
    # 全局文件不能保证按单个项目或严格排除清单限定读取范围。
    if (args.client != 'codex' or args.source not in (None, 'file') or args.input or args.project
            or args.with_state or args.exclude_session):
        raise sources.Failure('overview_scope', '只支持本机 Codex 全局记忆文件。需限定项目或排除线程时，请按线程核对')
    args.source = 'file'


def maintenance_ids(args):
    ids = set(args.maintenance_thread)
    if os.environ.get('CODEX_THREAD_ID'):
        ids.add(os.environ['CODEX_THREAD_ID'])
    if not all(re.fullmatch(r'[A-Za-z0-9_-]+', sid) for sid in ids):
        raise sources.Failure('invalid_thread', '请提供维护会话的原生线程 ID')
    return ids


def mentions(text, ids):
    return bool(ids) and any((m[1] or m[0]) in ids for m in THREAD_MENTION.finditer(text))


def headings(text):
    try:
        return status.headings(text, strict=True)
    except status.IncompleteFence:
        raise sources.Failure('unclosed_fence', '整合记忆的代码围栏未闭合，请核对原件后重试') from None


def independent_tasks(body, ids):
    """只留边界明确的独立任务和仅引用它们的结论，无法归属的段落交给原件复核。"""
    lines = body.splitlines(keepends=True)
    tasks = {}
    for section in headings(body):
        match = TASK.match(section['title']) if section['level'] == 2 else None
        if not match:
            continue
        number = match[1]
        if number in tasks:
            return ''
        tasks[number] = (section['line'] - 1, section['end'])
    keep = {n for n, (start, end) in tasks.items() if not mentions(''.join(lines[start:end]), ids)}
    if not keep or len(keep) == len(tasks) or mentions(lines[0], ids):
        return ''
    visible = {0} if lines[0].lstrip().startswith('# ') else set()
    task_lines = set()
    for start, end in tasks.values():
        task_lines.update(range(start, end))
    for n in keep:
        visible.update(range(*tasks[n]))
    for line_number, line in status.unfenced_lines(body):
        i = line_number - 1
        if i in task_lines:
            continue
        refs = set(TASK_REF.findall(line))
        if refs and refs <= keep and not mentions(line, ids):
            visible.add(i)
    # 保留原始行号，避免把下一段的出处指向被移除的段落。
    return ''.join(line if i in visible else '\n' for i, line in enumerate(lines)).strip('\r\n')


def groups(text, ids, warnings):
    lines = text.splitlines(keepends=True)
    starts = [(s['line'] - 1, s['title']) for s in headings(text) if s['level'] == 1]
    if not starts or starts[0][0] > 0:
        starts.insert(0, (0, None))
    for n, (start, title) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        body = ''.join(lines[start:end]).rstrip('\r\n')
        if not body.strip():
            continue
        name = 'preamble' if title is None else '1\0' + title
        key = hashlib.sha256(name.encode()).hexdigest()
        partial = mentions(body, ids)
        if partial:
            warnings.add('maintenance_overlap')
            body = independent_tasks(body, ids)
        token = hashlib.sha256((key + '\0' + body).encode()).hexdigest() if body else None
        yield key, token, start + 1, body, partial


def group_slots(base, tokens, prior):
    """先沿用正文未变的旧位置，再把变更项分给空位。避免编辑一组引起同名组连续变动。"""
    free = set(prior.values())
    pending = []
    for token in sorted(tokens, key=lambda value: value or ''):
        if token in prior:
            free.discard(prior[token])
            yield prior[token], token
        else:
            pending.append(token)
    slots = sorted(free, reverse=True)
    used = set(prior.values())
    i = 0
    for token in pending:
        if slots:
            yield slots.pop(), token
            continue
        while True:
            name = base + (f':{i}' if i else '')
            i += 1
            if name not in used:
                yield name, token
                break


def entries(args, row, warnings, previous):
    role, ref, version = row.get('role'), row.get('source_ref'), row.get('version')
    if (row.get('backend') != 'file' or role not in ROLES[args.kind] or not isinstance(ref, str)
            or not ref or version not in ('v1', 'v2') or (args.version and version != args.version)):
        raise sources.Failure('invalid_inventory', sources.UPGRADE)
    token = row.get('content_sha256')
    item = dict(ref=ref, role=role, version=version, backend='file', digest=token)
    ids = maintenance_ids(args)
    if role != 'consolidated' or not token:
        if ids and token and type(row.get('mentions_thread')) is not bool:
            raise sources.Failure('reader_incompatible', '请使用支持 --mark-thread 的配套读取器')
        if row.get('mentions_thread'):
            warnings.add('maintenance_overlap')
            item = None
        yield 'file:' + ref, item
        return
    first, text = sources.file_text(args, ref)
    if first['sha256'] != token or first['role'] != role:
        raise sources.Failure('source_changed', '整合记忆在核对期间发生变化，请重新盘点')
    # 重名组以正文区分；同一标题、同一正文的副本只需读一次。
    buckets, partial = defaultdict(set), set()
    for key, token, _, _, mixed in groups(text, ids, warnings):
        buckets[key].add(token)
        if mixed:
            # 同名组可能互换位置，缺少一份完整正文时保留整组旧基线。
            partial.add(key)
    prior = defaultdict(dict)
    for name, records in previous.items():
        if name.startswith('group:' + ref + '#'):
            base = re.sub(r':\d+$', '', name)
            prior[base][records[0]['digest']] = name
    for key, tokens in buckets.items():
        base = 'group:' + ref + '#' + key
        group = dict(item, partial=True) if key in partial else item
        for name, token in group_slots(base, tokens, prior[base]):
            yield name, dict(group, digest=token) if token else None


def review_file(args, role, first, text):
    """同一路径的多个任务共用一次 Reader 预检。校验所有选择后才返回任何正文。"""
    ids, warnings = maintenance_ids(args), set()
    requested = list(dict.fromkeys(args.from_change or ()))
    if role == 'consolidated':
        parts = list(groups(text, ids, warnings))
        if requested:
            found = {token: (line, body) for _, token, line, body, _ in parts if token}
            if 'maintenance_overlap' in warnings and not found:
                raise sources.Failure('excluded_session', '没有能独立确认的非维护任务')
            if any(token not in found for token in requested):
                raise sources.Failure('source_changed', '任务组或维护范围已变，请重新盘点')
            selected = [(token, *found[token]) for token in requested]
        else:
            if warnings:
                text = '\n\n'.join(body for _, _, _, body, _ in parts if body)
                if not text:
                    raise sources.Failure('excluded_session', '该文件没有可独立读取的业务任务')
            selected = [(None, 1, text)]
    else:
        if mentions(text, ids):
            raise sources.Failure('excluded_session', '该线索涉及维护线程，请回到独立来源核对')
        if requested and requested != [first['sha256']]:
            raise sources.Failure('source_changed', '文件已变化，请重新盘点')
        selected = [(first['sha256'], 1, text)]
    rev = sources.revision(args, [first['source_ref'], first['sha256'], requested, sorted(ids)])
    width = sources.PAGE_CHARS
    part = args.part or 1
    count = max(1, max((len(body) + width - 1) // width for _, _, body in selected))
    if part > count:
        raise sources.Failure('invalid_part', '超出已有记忆范围', parts=count)
    coverage = dict(first['coverage'])
    if warnings:
        coverage['scan_complete'] = False
    result = dict(schema='xmemory/reuse-v1', client='codex', route='reuse', review_only=True, model_calls=0,
                  warnings=sorted(warnings), coverage=coverage, source_revision=rev, part=part, parts=count,
                  next_part=part + 1 if part < count else None)
    if not args.dry_run:
        offset = (part - 1) * width
        result['documents'] = []
        for token, line, body in selected:
            if offset and offset >= len(body):
                continue
            origin = dict(sources.reference(first), backend='file', start_line=line, digest=token)
            result['documents'].append(dict(text=body[offset:offset + width], text_offset=offset, sources=[origin]))
    return result


def reuse(args):
    if not args.from_change and not args.maintenance_thread:
        return sources.reuse(args, review=review_file)
    file_scope(args)
    if not args.path or any(not re.fullmatch('[0-9a-f]{64}', s) for s in args.from_change or ()):
        raise sources.Failure('invalid_change', '请提供原生文件 --path 和对应的 --from-change DIGEST')
    if args.part and args.part > 1 and not args.revision:
        raise sources.Failure('revision_required', '续读线索时请提供上一段的 --revision')
    first, text = sources.file_text(args, args.path)
    role = first['role']
    if role not in ('consolidated', 'index', 'activity') and not (role == 'raw_extract' and not args.from_change):
        raise sources.Failure('invalid_change', '只接受整合记忆、导航或活动摘要的线索')
    return review_file(args, role, first, text)
