"""分层库的位置与读写。P1 放 sources/，P2 放 notes/，P3 放 MEMORY.md 与 memory_summary.md。"""
import hashlib
import json
from pathlib import Path
import re

from progress import private_path, write, write_text
from sources import Failure

SCHEMA = 'xmemory/library-v1'
GENERAL = '通用'
# 用户主目录及其常用子目录不是项目。在这些位置开的会话归入通用，由加工阶段按内容改归属。
COMMON = {'desktop', 'documents', 'downloads', 'tmp'}


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def project_name(path):
    """同一仓库的主目录、子目录和 Git 工作树归为一个项目。只读 .git 标记，不运行 Git。"""
    if not path:
        return GENERAL
    path = Path(path)
    home = Path.home()
    if path == home or path.name.casefold() in COMMON or len(path.parts) < 3:
        return GENERAL
    for folder in (path, *path.parents):
        if folder == home or len(folder.parts) < 3:
            break
        marker = folder / '.git'
        try:
            if marker.is_dir():
                return folder.name
            if marker.is_file():
                found = re.match(r'gitdir:\s*(.+?)[\\/]\.git[\\/]worktrees[\\/]', marker.read_text(encoding='utf-8'))
                return re.split(r'[\\/]', found.group(1))[-1] if found else folder.name
        except (OSError, UnicodeError):
            break
    return path.name


def slug(text, limit=40):
    text = re.sub(r'[\\/:*?"<>|#\[\]()`\s]+', '-', text).strip('-. ')
    return text[:limit].rstrip('-. ') or '记录'


class Library:
    def __init__(self, root):
        self.root = private_path(Path(root))
        self.path = self.root / 'sources/manifest.json'
        self.data = dict(schema=SCHEMA, sessions={}, natives={}, projects={}, packs={}, numbers={}, overview={})
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding='utf-8'))
                if data['schema'] != SCHEMA or not all(isinstance(v, dict) for k, v in data.items() if k != 'schema'):
                    raise ValueError
                self.data.update(data)
            except (OSError, ValueError, KeyError, TypeError):
                raise Failure('invalid_library', '来源清单不完整，请保留原文件并核查') from None
        elif self.root.is_dir() and any((self.root / name).exists() for name in ('MEMORY.md', 'memory_summary.md')):
            raise Failure('foreign_library', '该目录已有其他方式维护的记忆，请选择新目录')

    def __getattr__(self, name):
        if name in ('sessions', 'natives', 'projects', 'packs', 'numbers', 'overview'):
            return self.data[name]
        raise AttributeError(name)

    @staticmethod
    def keep(table, name, entry):
        """来源更新后沿用已有的加工记录，由指纹判断是否需要重做。"""
        old = table.get(name, {})
        table[name] = dict({k: old[k] for k in ('card', 'extracted') if k in old}, **entry)

    def number(self, note):
        """每篇笔记一个全库唯一的编号，确定后不变，正文和提示词都用它。"""
        return 'N%d' % self.numbers.setdefault(note, len(self.numbers) + 1)

    def file(self, relative):
        path = (self.root / relative).resolve()
        if self.root not in path.parents:
            raise Failure('invalid_library', '记录中的路径超出库目录')
        return path

    def save(self):
        write(self.path, self.data)

    def write_rows(self, relative, rows):
        write_text(self.file(relative), ''.join(
            json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n' for row in rows))

    def rows(self, relative):
        try:
            return [json.loads(line) for line in self.file(relative).read_text(encoding='utf-8').splitlines()]
        except (OSError, ValueError):
            raise Failure('invalid_library', '标准化会话缺失或损坏，请重新采集') from None

    def text(self, relative):
        path = self.file(relative)
        return path.read_text(encoding='utf-8') if path.is_file() else ''

    def write_text(self, relative, text):
        write_text(self.file(relative), text)
