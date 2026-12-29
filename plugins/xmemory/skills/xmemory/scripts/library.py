"""分层库的位置与读写。P1 放 sources/，P2 放 notes/，P3 放 MEMORY.md 与 memory_summary.md。"""
import hashlib
import json
from pathlib import Path
import re

from progress import private_path, write_text
from sources import Failure

SCHEMA = 'xmemory/library-v1'
GENERAL = '通用'
# 用户主目录及其常用子目录不是项目。在这些位置开的会话归入通用，避免凭模型猜测更换项目。
COMMON = {'desktop', 'documents', 'downloads', 'tmp'}
SOURCE_LINE = re.compile(r'^- (S\d+) (.*?) <!-- (.+?) -->$', re.M)


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def source_id(key):
    """旧笔记的身份可能是带空格的绝对路径。新笔记只存稳定编号，原件位置留在私有清单。"""
    return 'ref-' + digest(key) if key.startswith(('s:', 'n:')) else key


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
        self.path = self.file('sources/manifest.json')
        self.unavailable = set()
        self.session_roots = {}  # 只在本轮盘点和选材之间传递，不写入清单。
        self._sources = None
        self._saved = None
        self.data = dict(schema=SCHEMA, sessions={}, natives={}, projects={}, packs={}, numbers={}, overview={}, ineligible={})
        if self.path.is_file():
            try:
                self._saved = self.path.read_text(encoding='utf-8')
                data = json.loads(self._saved)
                if data['schema'] != SCHEMA or not all(isinstance(v, dict) for k, v in data.items() if k != 'schema'):
                    raise ValueError
                for name in ('sessions', 'natives'):
                    for entry in data.get(name, {}).values():
                        if (not isinstance(entry, dict) or not isinstance(entry.get('client'), str)
                                or not isinstance(entry.get('project'), str) or
                                (not entry.get('skip') and not isinstance(entry.get('file'), str))):
                            raise ValueError
                for entry in data.get('projects', {}).values():
                    if not isinstance(entry, dict) or not all(isinstance(entry.get(k), dict) for k in ('notes', 'composed')):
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

    def select(self, allowed):
        """只把选中的来源交给模型阶段。记录仍指向完整清单，保存进度不删除其他项目。"""
        self._sources = {}
        self._known = set()
        for kind, name in (('s', 'sessions'), ('n', 'natives')):
            visible = {}
            for key, entry in self.data[name].items():
                marker = source_id(kind + ':' + key)
                self._known.add(marker)
                if entry.get('skip') or not allowed(kind, key, entry):
                    continue
                visible[key] = entry
                self._sources[marker] = entry
            setattr(self, name, visible)

    def source(self, marker):
        if self._sources is None:
            self.select(lambda *_: True)
        return self._sources.get(source_id(marker))

    def note_allowed(self, path, project, text=None):
        """一篇旧笔记可能合并了多次采集。每份依据都在本轮范围内才可回送全文。"""
        if path not in self.projects.get(project.casefold(), {}).get('notes', {}):
            return False
        body, _, tail = (self.text(path) if text is None else text).partition('\n## 来源\n')
        sources = list(SOURCE_LINE.finditer(tail))
        ids = {row[1] for row in sources}
        used = set(re.findall(r'\[(S\d+)\]', body))
        if (not used or used - ids or len(ids) != len(sources)
                or len(sources) != sum(bool(line.strip()) for line in tail.split('\n'))):
            raise Failure('invalid_library', '请核对笔记的来源表及正文编号')
        for row in sources:
            entry = self.source(row[3])
            if entry is None:
                if source_id(row[3]) in self._known:
                    return False
                raise Failure('invalid_library', '笔记的来源未登记，请检查清单')
            if entry['project'].casefold() != project.casefold():
                raise Failure('source_reassigned', '旧笔记的依据已归入其他项目，请核对原章节、入口和新更正')
            allowed = {entry['file']}
            sid = entry.get('session_id')
            if sid and entry['file'].startswith('sources/native/'):
                thread = entry['client'] + ':' + sid
                talk = self.sessions.get(thread)
                if talk and talk['project'].casefold() == project.casefold():
                    allowed.add(talk.get('file'))
                elif entry['client'] == 'codex' and thread in self.data['sessions'] and entry.get('has_summary', True):
                    # 旧版曾把原话合进摘要，却只登记原生链接。缺少关联会话时也不能回送旧笔记。
                    return False
                elif '](../../sources/sessions/' in row[2]:
                    return False
            links = re.findall(r'\]\(\.\./\.\./([^)]+)\)', row[2])
            if entry['file'].startswith('sources/sessions/'):
                card = entry['file'].replace('sources/sessions/', 'sources/cards/', 1)
                if card in links and (entry.get('card') == card or self._historical_card(entry, card)):
                    allowed.add(card)
            if (not links or len(links) != row[2].count('](')
                    or any(link not in allowed or not self.file(link).is_file() for link in links)):
                raise Failure('invalid_library', '笔记引用了缺失的文件或其他来源的路径')
        return True

    def _historical_card(self, entry, path):
        """整段重提后可能只剩 skip。旧笔记可链接原卡片，但不能再拿它归纳当前会话。"""
        cards = self.rows(path)
        if len(cards) != 1:
            return False
        card = cards[0]
        return (all(card.get(k) == entry.get(k) for k in ('client', 'session_id'))
                and isinstance(card.get('project'), str) and card['project'].casefold() == entry['project'].casefold()
                and bool(card.get('events')) and card.get('checksum') == digest({k: v for k, v in card.items() if k != 'checksum'}))

    @staticmethod
    def keep(table, name, entry):
        """来源更新后沿用已有的加工记录，由指纹判断是否需要重做。"""
        old = table.get(name, {})
        table[name] = dict({k: old[k] for k in ('card', 'extracted') if k in old}, **entry)

    def number(self, note):
        """每篇笔记一个全库唯一的编号，确定后不变，正文和提示词都用它。"""
        return 'N%d' % self.numbers.setdefault(note, len(self.numbers) + 1)

    def file(self, relative):
        try:
            path = (self.root / relative).resolve()
        except (OSError, RuntimeError, TypeError, ValueError):
            raise Failure('invalid_library', '请检查记录中的相对路径') from None
        if self.root not in path.parents:
            raise Failure('invalid_library', '记录中的路径超出库目录')
        return path

    def save(self):
        raw = json.dumps(self.data, ensure_ascii=False, separators=(',', ':')) + '\n'
        if raw != self._saved or not self.path.is_file():
            write_text(self.path, raw)
            self._saved = raw

    def finish_note(self, *, write, recovering=True):
        """先登记已核对的目标和正文，再替换文件。中断后只补尚未完成的一步。"""
        pending = self.data.get('pending_note')
        if pending is None:
            return
        path, text, project = (pending.get(key) for key in ('path', 'text', 'project'))
        if (not all(isinstance(v, str) and v for v in (path, text, project))
                or not re.fullmatch(r'notes/[^/]+/[^/]+\.md', path)
                or self.projects.get(project.casefold(), {}).get('notes', {}).get(path) != digest(text)):
            raise Failure('invalid_library', '请核对清单中的待写笔记及目标路径')
        current = self.text(path) if self.file(path).is_file() else None
        if current != text:
            if not write or (recovering and not self.note_allowed(path, project, text)):
                raise Failure('pending_note', '上轮有一篇笔记尚未写完，请用原来源范围运行 P2')
            if (None if current is None else digest(current)) != pending.get('before'):
                raise Failure('pending_note', '待写笔记已被修改，请先保留人工内容并核对清单中的待写版本')
            self.write_text(path, text)
        if write:
            del self.data['pending_note']
            self.save()

    def write_rows(self, relative, rows):
        write_text(self.file(relative), ''.join(
            json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n' for row in rows))

    def rows(self, relative):
        try:
            # JSON 字符串内的 U+2028 等字符合法，只有物理换行才分隔 JSONL 记录。
            with self.file(relative).open(encoding='utf-8') as stream:
                rows = [json.loads(line) for line in stream]
            if not all(isinstance(row, dict) for row in rows):
                raise ValueError
            return rows
        except (OSError, ValueError):
            raise Failure('invalid_library', '标准化会话缺失或损坏，请重新采集') from None

    def text(self, relative):
        path = self.file(relative)
        try:
            return path.read_text(encoding='utf-8') if path.is_file() else ''
        except (OSError, UnicodeError):
            raise Failure('invalid_library', '无法读取 Markdown，请核对文件权限和 UTF-8 编码') from None

    def write_text(self, relative, text):
        write_text(self.file(relative), text)
