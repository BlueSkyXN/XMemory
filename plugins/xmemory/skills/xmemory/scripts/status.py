"""只读盘点 Markdown 记忆；不读取原生客户端或维护处理状态。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import string
import unicodedata
from urllib.parse import unquote

OPEN_BRACKET = re.compile(r'(?<!\\)\[')
REFERENCE = re.compile(r'^ {0,3}\[((?:\\.|[^\]\\\n])+)\]:[ \t]*(.*)$', re.M)
CODE_SPAN = re.compile(r'(?<![\\`])(`+)(?!`)(.*?)(?<!`)\1(?!`)', re.S)
ESCAPE = re.compile(r'\\([' + re.escape(string.punctuation) + r'])')
TITLE = r'''(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|\((?:\\.|[^)\\\n])*\))'''
INLINE_END = re.compile(r'\s*(?:' + TITLE + r'\s*)?\)')
HEADING = re.compile(r'^ {0,3}(#{1,6})(?:[ \t]+(.*))?$')
NAV_LINK = re.compile(r'^( {0,3}[-*+][ \t]+)\[([^\[\]]+)\]\((notes/[^\\()#?%\s]+\.md)\)')
# 正文里单个斜杠词可能是命令。普通绝对路径需有下一级或文件扩展名，链接另查。
LOCAL_PATH = re.compile(
    r'(?<![a-z0-9_./:\\=])(?:file:/|[a-z]:[\\/]|~[\\/]|\\\\[^\\\s]+\\|'
    r'/(?:Users|Volumes|home|root|mnt|media|work(?:space)?|opt|srv|tmp)/)'
    r"""|(?:^|[\s"'`（(【\[<：])/(?!/)[^/\s`"'，、。；（）()<>]*(?:/|\.\w)""", re.I)
WINDOWS_NAME = re.compile(r'[<>:"\\|?*\x00-\x1f]|[. ](?:/|$)|'
                          r'(?:^|/)(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:[./]|$)', re.I)


class IncompleteFence(ValueError):
    """不能可靠判定后续标题的范围。"""


def unfenced_lines(text, *, strict=False):
    """保留原行号。路径常在行内代码中，只有检查导航时才跳过行内代码。"""
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        match = re.match(r'^\s{0,3}(`{3,}|~{3,})', line)
        if match:
            token = match[1]
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not line[match.end():].strip():
                fence = None
            continue
        if fence is None:
            yield number, line
    if strict and fence is not None:
        raise IncompleteFence()


def markdown_body(text):
    body = '\n'.join(line for _, line in unfenced_lines(text))
    return CODE_SPAN.sub(lambda match: re.sub(r'[^\n]', ' ', match[0]), body)


def headings(text, *, strict=False):
    """返回每个 ATX 标题和子树的起止行（从 1 开始，含尾行）。"""
    result, parents = [], []
    last = len(text.splitlines())
    for number, line in unfenced_lines(text, strict=strict):
        match = HEADING.match(line)
        if not match:
            continue
        level = len(match[1])
        title = (match[2] or '').strip()
        before_hashes = title.rstrip('#')
        if not before_hashes or before_hashes.endswith((' ', '\t')):
            title = before_hashes.rstrip()
        while parents and parents[-1]['level'] >= level:
            parents.pop()['end'] = number - 1
        item = dict(line=number, end=last, level=level, title=title,
                    parents=[p['title'] for p in parents])
        result.append(item)
        parents.append(item)
    return result


def link_destination(text, start):
    """读取目标部分，保留转义并配对路径中的括号。"""
    index = start
    angled = text[index:index + 1] == '<'
    if angled:
        index += 1
        start = index
    depth = 0
    while index < len(text):
        char = text[index]
        if char == '\\' and index + 1 < len(text):
            index += 2
            continue
        if angled:
            if char == '>':
                return text[start:index], index + 1
            if char in '<\n\r':
                return None, index
        elif char.isspace() or char == ')' and depth == 0:
            break
        elif char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
        index += 1
    if angled or depth:
        return None, index
    return text[start:index], index


def reference_key(label):
    return ' '.join(ESCAPE.sub(r'\1', label).split()).casefold()


def bracketed_label(text, start):
    """读取从 start 开始的平衡方括号文本，不跨行，未闭合返回 (None, start + 1)。"""
    depth = 0
    index = start
    while index < len(text) and text[index] not in '\r\n':
        char = text[index]
        if char == '\\' and index + 1 < len(text):
            index += 2
            continue
        if char == '[':
            depth += 1
        elif char == ']':
            depth -= 1
            if depth == 0:
                return text[start + 1:index], index + 1
        index += 1
    return None, start + 1


def markdown_links(text, *, document=None, unresolved=None):
    """只提取所选文字的链接。引用定义以整份文档中首次有效的定义为准。"""
    definitions = {}

    def definition(match):
        raw, end = link_destination(match[2], 0)
        if raw is None or not re.fullmatch(r'[ \t]*(?:' + TITLE + r'[ \t]*)?', match[2][end:]):
            return match[0]
        definitions.setdefault(reference_key(match[1]), raw)
        return ' ' * len(match[0])

    if document is not None:
        for match in REFERENCE.finditer(markdown_body(document)):
            definition(match)
    body = REFERENCE.sub(definition, markdown_body(text))
    position = 0
    while True:
        found = OPEN_BRACKET.search(body, position)
        if found is None:
            return
        start = found.start()
        label_text, end = bracketed_label(body, start)
        if label_text is None:
            position = start + 1
            continue
        if body[end:end + 1] == '(':
            dest_start = end + 1
            while dest_start < len(body) and body[dest_start].isspace():
                dest_start += 1
            raw, dest_end = link_destination(body, dest_start)
            closing = INLINE_END.match(body, dest_end) if raw is not None else None
            if closing:
                yield ESCAPE.sub(r'\1', raw)
                position = closing.end()
                continue
        ref_text, ref_end = bracketed_label(body, end) if body[end:end + 1] == '[' else (None, end)
        if body[end:end + 1] == '[' and ref_text is not None:
            key = ref_text or label_text
            raw = definitions.get(reference_key(key))
            if raw is not None:
                yield ESCAPE.sub(r'\1', raw)
                position = ref_end
                continue
            if unresolved is not None:
                unresolved.add(reference_key(key))
        else:
            raw = definitions.get(reference_key(label_text))
            if raw is not None:
                yield ESCAPE.sub(r'\1', raw)
                position = end
                continue
        position = start + 1


def compact_entry(entry, main):
    """只折叠主记忆同名章节中已有的笔记链接，保留标题、提示与所有例外。"""
    if not main or not any(link.partition('#')[0] == 'MEMORY.md' for link in markdown_links(entry)):
        return entry, 0
    lines = main.splitlines(keepends=True)
    sections = headings(main)
    targets = {}
    for index, section in enumerate(sections):
        title = section['title']
        # 到下一标题为止，不把子主题的引用误记到父级。重名时保留原链接。
        stop = sections[index + 1]['line'] - 1 if index + 1 < len(sections) else len(lines)
        body = ''.join(lines[section['line']:stop])
        targets[title] = set() if title in targets else set(markdown_links(body))

    lines = entry.splitlines(keepends=True)
    protected = set()
    for section in headings(entry):
        if section['title'].startswith(('待处理', '整理约束')):
            protected.update(range(section['line'], section['end'] + 1))
    count = 0
    for number, line in unfenced_lines(entry):
        match = NAV_LINK.match(line)
        if not match or number in protected:
            continue
        prefix, title, link = match.groups()
        if link not in targets.get(title, ()) or any(p.startswith('.') for p in link.split('/')):
            continue
        lines[number - 1] = prefix + title + lines[number - 1][match.end():]
        count += 1
    return ''.join(lines), count


def layer_sizes(files, entry, main):
    compact, count = compact_entry(entry, main)
    sizes = dict(entry_bytes=len(entry.encode()), compact_entry_bytes=len(compact.encode()),
                 repeated_links=count, main_bytes=len(main.encode()), topics_bytes=0, notes_bytes=0,
                 other_bytes=0)
    for item in files:
        path = item['path']
        if path not in ('MEMORY.md', 'memory_summary.md'):
            folder = path.partition('/')[0]
            sizes[(folder if folder in ('topics', 'notes') else 'other') + '_bytes'] += item['bytes']
    return sizes


def is_inside(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def local_target(root, source, raw):
    """External provenance links are not probed, including escaped relative paths."""
    raw = raw.strip('<>')
    if re.match(r'^[A-Za-z][A-Za-z0-9+.-]*:', raw):
        return None
    decoded = unquote(re.split(r'[?#]', raw, maxsplit=1)[0])
    if not decoded or decoded.startswith(('/', '~', '\\')) or re.match(r'^[A-Za-z]:', decoded):
        return None
    target = Path(os.path.abspath(str(source.parent / decoded)))
    return target if is_inside(target, root) else None


def has_symlink(root, path):
    current = root
    for part in path.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def needs_link_review(raw, target):
    """正文已按行提示的绝对路径不重复列出。另查转义、越界和分隔符。"""
    if not raw or raw.startswith(('#', '?', '//')) or LOCAL_PATH.match(raw):
        return False
    if re.match(r'^[a-z][a-z0-9+.-]+:', raw, re.I) and not raw.lower().startswith('file:'):
        return False
    return target is None or '\\' in unquote(re.split(r'[?#]', raw, maxsplit=1)[0])


def portable_names(paths, links):
    """用清单的真实拼写核对链接，避免当前卷忽略大小写而漏报。"""
    def key(path):
        return unicodedata.normalize('NFC', path).casefold()

    names = {}
    for path in sorted(paths):
        if WINDOWS_NAME.search(path):
            yield 'Windows 不兼容的名称：' + path
        other = names.setdefault(key(path), path)
        if other != path:
            yield '忽略大小写或规范化后重名：' + other + ' 与 ' + path
    for source, target in sorted(links):
        if target not in paths and key(target) in names:
            yield '链接拼写与文件名不一致：' + source + ' → ' + names[key(target)]


def inspect(root, *, portable=False, layers=False):
    root = Path(os.path.abspath(str(Path(root).expanduser())))
    report = {'root': str(root), 'ok': True, 'files': [], 'issues': [], 'entry': False, 'memory': False}
    entry = main = ''
    if portable:
        report['portability'] = []
        links = set()
    if root.is_symlink() or not root.is_dir():
        report['ok'] = False
        report['issues'].append('记忆根不存在、不可读或是符号链接；请检查指定目录。')
        return report

    def unreadable(error):
        report['ok'] = False
        report['issues'].append('目录无法读取：' + str(error.filename))

    for folder, directories, names in os.walk(str(root), followlinks=False, onerror=unreadable):
        current = Path(folder)
        for name in list(directories):
            path = current / name
            if path.is_symlink():
                directories.remove(name)
                report['issues'].append('跳过符号链接：' + path.relative_to(root).as_posix())
            elif name.startswith('.'):
                directories.remove(name)
        for name in sorted(names):
            path = current / name
            relative = path.relative_to(root).as_posix()
            if name.startswith('.'):
                continue
            if path.is_symlink():
                report['issues'].append('跳过符号链接：' + relative)
                continue
            if path.suffix.lower() != '.md':
                continue
            try:
                data = path.read_bytes()
                text = data.decode('utf-8')
            except (OSError, UnicodeError):
                report['ok'] = False
                report['issues'].append('Markdown 无法读取：' + relative)
                continue
            report['files'].append({'path': relative, 'bytes': len(data)})
            if relative == 'memory_summary.md':
                report['entry'] = True
                if layers:
                    entry = text
                if len(data) >= 10000:
                    report['issues'].append('入口达到 10,000 字节，建议检查重复导航，无需按长度截断：' + relative)
            elif relative == 'MEMORY.md':
                report['memory'] = True
                if layers:
                    main = text
            check_links = False
            if portable:
                lines = [str(n) for n, line in unfenced_lines(text) if LOCAL_PATH.search(line)]
                if lines:
                    report['portability'].append('核对设备路径：' + relative + ' 第 ' + '、'.join(lines) + ' 行')
            for raw in markdown_links(text):
                target = local_target(root, path, raw)
                if portable:
                    if target is not None:
                        links.add((relative, target.relative_to(root).as_posix()))
                    check_links = check_links or needs_link_review(raw, target)
                if target is None:
                    continue
                if has_symlink(root, target):
                    report['issues'].append('链接经过符号链接，未读取：' + relative)
                elif not target.is_file():
                    report['issues'].append('内部链接目标缺失：' + relative + ' → ' + target.relative_to(root).as_posix())
            if check_links:
                report['portability'].append('核对库外链接或反斜杠路径：' + relative)
    report['files'].sort(key=lambda item: item['path'])
    if layers:
        report['layers'] = layer_sizes(report['files'], entry, main)
    if portable:
        report['portability'].extend(portable_names({item['path'] for item in report['files']}, links))
    return report


def escaped(value):
    return str(value).replace('\n', ' ').replace('\r', ' ').replace('|', '\\|')


def render(report, summary=False):
    lines = ['# XMemory 只读检查', '', '- 目录：' + escaped(report['root']),
             '- 入口：' + ('存在' if report['entry'] else '未创建'),
             '- 主记忆：' + ('存在' if report['memory'] else '未创建'),
             '- Markdown：{} 个，共 {} 字节'.format(len(report['files']), sum(item['bytes'] for item in report['files']))]
    if 'layers' in report:
        sizes = report['layers']
        lines += ['', '## 分层用量（UTF-8 字节）', '',
                  '- 入口 {entry_bytes}，折叠 {repeated_links} 处重复链接后 {compact_entry_bytes}'.format(**sizes),
                  '- 主记忆 {main_bytes}，独立主题 {topics_bytes}，笔记 {notes_bytes}，其他 {other_bytes}'.format(**sizes)]
    if not summary and report['files']:
        lines += ['', '| 文件 | 字节 |', '|---|---:|']
        lines += ['| {} | {} |'.format(escaped(item['path']), item['bytes']) for item in report['files']]
    lines += ['', '## 检查结果', '']
    lines += ['- ' + escaped(issue) for issue in report['issues']] or ['未发现内部文件结构问题。']
    if 'portability' in report:
        lines += ['', '## 换机提示', '']
        lines += ['- ' + escaped(item) for item in report['portability']]
        if not report['ok']:
            lines.append('检查不完整，请先处理上面的读取问题。')
        elif not report['portability']:
            lines.append('本次未发现需核对的路径。')
        else:
            lines += ['', '历史位置可以保留。请按当前设备确认工作区，库内导航使用相对路径。']
        lines += ['', '未检查外部路径是否存在，未校验标题锚点或记忆内容。']
    else:
        lines += ['', '本报告仅盘点文件和内部链接的文件目标，不校验标题锚点，不判断记忆正确性、来源覆盖或整理完成情况。']
    return '\n'.join(lines) + '\n'


def arguments(parser):
    parser.add_argument('--root', type=Path, help='仅用于明确的测试或诊断根')
    sub = parser.add_subparsers(dest='command', required=True)
    status = sub.add_parser('status', help='只读检查共享记忆，不创建任何文件')
    status.add_argument('--root', type=Path, default=argparse.SUPPRESS, help='仅用于明确的测试或诊断根')
    status.add_argument('--summary', action='store_true', help='省略逐文件清单')
    status.add_argument('--portable', action='store_true', help='提示换机时需核对的本机路径、链接和文件名')
    status.add_argument('--layers', action='store_true', help='统计各层字节数和可折叠的重复导航')
    status.add_argument('--json', action='store_true', help='输出 JSON，便于检查结构和内部链接')
    return sub


def show(args):
    root = args.root if args.root is not None else Path.home() / '.agents' / 'memory'
    report = inspect(root, portable=args.portable, layers=args.layers)
    if args.json:
        report['file_count'] = len(report['files'])
        report['bytes'] = sum(item['bytes'] for item in report['files'])
        if args.summary:
            del report['files']
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(render(report, args.summary), end='')
    return 0 if report['ok'] else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description='XMemory Markdown 记忆的可选只读检查')
    arguments(parser)
    return show(parser.parse_args(argv))


if __name__ == '__main__':
    raise SystemExit(main())
