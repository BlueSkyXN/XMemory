"""按需读取共享 Markdown。标题、精简入口和分页都从当前文件计算。"""
import argparse
import hashlib
from pathlib import Path
import unicodedata
from urllib.parse import unquote

from sources import Failure
import status


def arguments(commands):
    title = '只读共享记忆的入口、标题目录或指定章节'
    read = commands.add_parser('read', help=title, description=title, allow_abbrev=False)
    read.add_argument('--root', type=Path, default=argparse.SUPPRESS, help='明确指定的隔离或诊断目录')
    read.add_argument('--file', help='库内 Markdown 相对路径。按标题默认查 MEMORY.md，直接读取默认查入口')
    mode = read.add_mutually_exclusive_group()
    mode.add_argument('--compact', action='store_true', help='仅在入口视图折叠主记忆同主题已有的笔记链接')
    mode.add_argument('--outline', action='store_true', help='只列标题、起始行、含子章节的字节数')
    mode.add_argument('--section', metavar='TITLE', help='优先匹配完整标题，其次匹配唯一的标题片段')
    mode.add_argument('--line', type=int, metavar='N', help='按标题所在行选择，从 1 开始')
    read.add_argument('--find', action='append', metavar='TEXT', help='按关键词列出命中位置，可重复提供同义词')
    read.add_argument('--include-notes', action='store_true', help='同时查所选主记忆章节直接引用的笔记')
    read.add_argument('--max-bytes', type=int, default=8000, help='每页正文的 UTF-8 字节上限，默认 8000')
    read.add_argument('--offset', type=int, default=0, help='上页返回的 next_offset')
    read.add_argument('--revision', help='续读时提供上页的 source_revision')


def load(root, name):
    # 在所有系统上统一接受库内正斜杠路径，拒绝盘符、隐藏目录和特殊文件。
    if (not name.lower().endswith('.md') or name.startswith('~') or '\\' in name or ':' in name
            or any(not part or part.startswith('.') for part in name.split('/'))):
        raise Failure('invalid_path', '请使用库内 Markdown 相对路径，例如 MEMORY.md')
    path = root / name
    try:
        if (status.has_symlink(root, path) or not path.resolve().is_relative_to(root.resolve())
                or not path.is_file()):
            raise Failure('unavailable_file', '文件缺失或不在库内，请核对路径及符号链接')
        return path.read_bytes().decode('utf-8')
    except (OSError, RuntimeError, UnicodeError) as exc:
        raise Failure('unreadable_file', '请检查 Markdown 的读取权限和 UTF-8 编码') from exc


def select(items, title, line):
    if line is not None:
        choices = [s for s in items if s['line'] == line]
    else:
        key = title.strip().casefold()
        if not key:
            raise Failure('empty_heading', '请提供非空的标题或使用 --outline 查看目录')
        choices = [s for s in items if s['title'].casefold() == key]
        if not choices:
            choices = [s for s in items if key in s['title'].casefold()]
    if not choices:
        raise Failure('heading_not_found', '没有匹配的标题，请用 --outline 核对文件和标题行')
    if len(choices) > 1:
        raise Failure('ambiguous_heading', '多个标题匹配，请用 --line 指定标题行或用 --outline 查看目录',
                      count=len(choices), candidates=[dict(line=s['line'], title=s['title'][:100],
                                                          parents=s['parents']) for s in choices[:10]])
    return choices[0]


def outline(lines, items):
    sizes = [0]
    for line in lines:
        sizes.append(sizes[-1] + len(line.encode()))
    return ''.join('{}\t{}\t{} {}\n'.format(s['line'], sizes[s['end']] - sizes[s['line'] - 1],
                                             '#' * s['level'], s['title']) for s in items)


def page(text, offset, limit):
    """优先在行末停下。单行超长时保留最后一个完整的 UTF-8 字符。"""
    data = text.encode()
    if offset < 0 or (offset and offset >= len(data)) or limit < 4:
        raise Failure('invalid_page', '请使用上页的 next_offset，--max-bytes 至少为 4')
    end = min(len(data), offset + limit)
    if end < len(data):
        newline = data.rfind(b'\n', offset, end)
        if newline >= offset:
            end = newline + 1
        else:
            while (data[end] & 0xC0) == 0x80:
                end -= 1
    try:
        body = data[offset:end].decode()
    except UnicodeError as exc:
        raise Failure('invalid_page', '偏移没有对齐字符，请使用上页的 next_offset') from exc
    return dict(text=body, bytes=end - offset, total_bytes=len(data), offset=offset,
                next_offset=end if end < len(data) else None)


def checked_headings(text):
    try:
        return status.headings(text, strict=True)
    except status.IncompleteFence:
        raise Failure('unclosed_fence', '代码围栏未闭合，无法确定章节边界，请核对原文') from None


def normalized(text):
    # 保留标点型查询。只兼容型号、编号中常见的空格和连接号变体。
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold()
                   if not c.isspace() and c not in '-‐‑')


def locations(name, text, start, keys):
    titles = {s['line']: s['title'] for s in checked_headings(text)}
    heading, title = 0, ''
    for n, line in status.unfenced_lines(text):
        if n in titles:
            heading, title = start + n - 1, titles[n]
        candidate = normalized(line)
        if any(k in candidate for k in keys):
            yield f'{name}\t{heading}\t{start + n - 1}\t{title}\n'


def find(args, root, name, text, document, result, digest):
    keys = [normalized(term) for term in args.find]
    if not all(keys):
        raise Failure('empty_query', '请提供非空关键词')
    digest.update(repr((keys, args.include_notes)).encode())
    hits = list(locations(name, text, result.get('start_line', 1), keys))
    scanned, gaps = set(), []
    if args.include_notes:
        unresolved = set()
        for link in status.markdown_links(text, document=document, unresolved=unresolved):
            target = status.local_target(root, root / name, link)
            if not target or not status.is_inside(target, root / 'notes') or target.suffix.lower() != '.md':
                continue
            relative = target.relative_to(root).as_posix()
            anchor = unquote(link.partition('#')[2])
            if (relative, anchor) in scanned:
                continue
            scanned.add((relative, anchor))
            try:
                note = load(root, relative)
                digest.update(b'\0' + relative.encode() + b'\0' + note.encode())
                start = 1
                if anchor:
                    choices = [s for s in checked_headings(note) if s['title'].casefold() == anchor.casefold()]
                    if len(choices) != 1:
                        raise Failure('unresolved_anchor', '无法唯一定位笔记标题')
                    start = choices[0]['line']
                    note = ''.join(note.splitlines(keepends=True)[start - 1:choices[0]['end']])
                hits.extend(locations(relative, note, start, keys))
            except Failure as exc:
                gaps.append(dict(file=relative, reason=exc.code))
        if unresolved:
            gaps.append(dict(file=name, reason='unresolved_reference'))
    digest.update(repr(gaps).encode())
    result.update(view='find', matches=len(hits), scan_complete=not gaps, gaps=gaps)
    return ''.join(hits)


def run(args):
    root = (args.root if args.root is not None else Path.home() / '.agents/memory').expanduser().absolute()
    if root.is_symlink() or not root.is_dir():
        raise Failure('invalid_root', '请检查记忆目录是否存在且不是符号链接')
    if (root / 'config.toml').exists() or (root / 'records').exists():
        raise Failure('legacy_root', '发现旧式库，请核对目录及处置范围')
    if args.compact and args.file is not None:
        raise Failure('entry_only', '--compact 只用于入口，请省略 --file')
    if args.offset and not args.revision:
        raise Failure('revision_required', '续读需提供上页的 --revision')

    by_heading = args.outline or args.section is not None or args.line is not None
    name = args.file if args.file is not None else ('MEMORY.md' if by_heading or args.find else 'memory_summary.md')
    if args.find and (args.compact or args.outline):
        raise Failure('find_scope', '查找时可选 --section 或 --line，不能同时精简或列目录')
    if args.include_notes and (not args.find or not by_heading or
                               (name != 'MEMORY.md' and not name.startswith('topics/'))):
        raise Failure('find_scope', '--include-notes 需要 --find 和主记忆的 --section 或 --line')
    document = text = load(root, name)
    # 续读绑定原文件与所选范围。即使标题被删除，也先报告修订变化。
    scope = (name, args.compact, args.outline, args.section, args.line)
    digest = hashlib.sha256(str(scope).encode() + b'\0' + text.encode())
    result = dict(file=name, view='file')
    if args.compact:
        main = ''
        if '](notes/' in text:
            try:
                main = load(root, 'MEMORY.md')
            except Failure as exc:
                result['warning'] = exc.code
        digest.update(b'\0' + main.encode())
    revision = digest.hexdigest()
    if not args.find and args.revision is not None and args.revision != revision:
        raise Failure('revision_changed', '文件或读取范围已变化，请从第一页重新定位')

    if args.compact:
        text, count = status.compact_entry(text, main)
        result.update(view='compact', folded_links=count)
    elif by_heading:
        lines = text.splitlines(keepends=True)
        items = checked_headings(text)
        if args.outline:
            text = outline(lines, items)
            result.update(view='outline', headings=len(items))
        else:
            section = select(items, args.section, args.line)
            text = ''.join(lines[section['line'] - 1:section['end']])
            result.update(view='section', start_line=section['line'], end_line=section['end'],
                          parents=section['parents'])
    if args.find:
        text = find(args, root, name, text, document, result, digest)
        revision = digest.hexdigest()
        if args.revision is not None and args.revision != revision:
            raise Failure('revision_changed', '查找范围或文件已变化，请重新查找')
    return dict(**result, source_revision=revision, **page(text, args.offset, args.max_bytes))
