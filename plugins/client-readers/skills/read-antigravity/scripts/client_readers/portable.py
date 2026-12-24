"""显式提供的跨端材料。仅识别固定字段，不把任意数据库表或模型日志猜成记忆。"""
from array import array
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import re

from .common import MAX_LINE, ReaderError, columns, database, epoch, iso, json_rows


FIELDS = {
    'reader_memory': ('client', 'id', 'thread_id', 'project', 'role', 'text'),
    'reader_events': ('client', 'session_id', 'id', 'seq', 'timestamp', 'project', 'role', 'kind', 'text'),
}
_event_index = ContextVar('client_reader_event_index', default=None)


def input_path(args):
    path = Path(args.input).expanduser().resolve()
    index = _event_index.get()
    if index is not None and index.path is not None and index.path != path:
        raise ReaderError('source_changed_during_read: 目标文件已变化，请重新读取')
    if not path.is_file():
        raise ReaderError('source_unavailable: 请指定已有的输入文件')
    source = {'.sqlite': 'sqlite', '.db': 'sqlite', '.jsonl': 'file'}.get(path.suffix.lower())
    if not source or (args.source and args.source != source):
        raise ReaderError('source_mismatch: --input 单独读取一个 .jsonl、.sqlite 或 .db，不混入本机目录')
    return path, source


def identifier(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[a-zA-Z0-9_.-]{1,192}', value))


def bounded(column):
    # 列名仅来自程序内固定白名单。禁止 SQLite 驱动先把超限正文交给 Python。
    return (f"CASE WHEN typeof({column})='text' AND length(CAST({column} AS BLOB))"
            f" <= {MAX_LINE} THEN {column} END AS {column}")


def _generation(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _json_records(client, path, table, warnings, target):
    key = 'id' if table == 'reader_memory' else 'session_id'
    for offset, row in json_rows(path, warnings):
        if 'client' not in row:
            warnings.append('invalid_supplied_schema: ' + table)
            continue
        if row['client'] == client and (target is None or row.get(key) == target):
            yield offset, row


class _EventIndex:
    """同一轮只保存一份独立 JSONL 的行首位置，不缓存对话正文。"""

    def __init__(self):
        self.path = self.stream = None
        self.offsets = {}
        self.notices = []

    def check(self):
        if self.path is None:
            return
        try:
            current = _generation(self.path.stat())
            if self.stream and _generation(os.fstat(self.stream.fileno())) != current:
                current = None
        except OSError:
            current = None
        if current != self.generation:
            raise ReaderError('source_changed_during_read: 独立会话文件已变化，请重新读取')

    def close(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None

    def records(self, client, path, target, warnings, body):
        if self.path is None:
            self.generation = _generation(path.stat())
            self.path, self.client, self.target = path, client, target
            pending = []
            for offset, row in _json_records(client, path, 'reader_events', pending, target):
                if pending:
                    warnings.extend(pending)
                    self.notices.extend(pending)
                    pending.clear()
                sid = row.get('session_id')
                if identifier(sid):
                    if sid not in self.offsets:
                        self.offsets[sid] = array('Q')
                    self.offsets[sid].append(offset)
                yield row
            warnings.extend(pending)
            self.notices.extend(pending)
            self.check()
            return

        if (client != self.client or path != self.path or target is None or
                (self.target is not None and self.target != target)):
            raise ReaderError('input_scope_conflict: 请按原客户端、文件和会话范围读取')
        # 批量点读时，每个新请求先编目。搜索同一文件的多个会话时不重复添加全局告警。
        if not body:
            warnings.extend(self.notices)
        if self.stream is None:
            self.stream = path.open('rb')
        self.check()
        for offset in self.offsets.get(target, ()):
            self.stream.seek(offset)
            raw = self.stream.readline(MAX_LINE + 1)
            try:
                row = json.loads(raw) if len(raw) <= MAX_LINE else None
            except ValueError:
                row = None
            if not isinstance(row, dict) or row.get('client') != client or row.get('session_id') != target:
                raise ReaderError('source_changed_during_read: 会话定位已失效，请重新读取')
            yield row


@contextmanager
def event_request(enabled=True, *, batch=False):
    """单条命令在退出时释放位置表。批量调用由外层管理，逐条复核文件。"""
    index = _event_index.get()
    if index is not None:
        try:
            index.check()
            yield
            index.check()
        finally:
            # Windows 的文件句柄可能阻止替换原件，等待外部提取程序时只保留位置表。
            if os.name == 'nt':
                index.close()
    elif not enabled:
        yield
    else:
        index = _EventIndex()
        token = _event_index.set(index)
        try:
            yield
            if not batch:
                index.check()
        finally:
            _event_index.reset(token)
            index.close()


def _records(client, path, table, warnings, body, target):
    fields = FIELDS[table]
    key = 'id' if table == 'reader_memory' else 'session_id'
    if path.suffix.lower() == '.jsonl':
        index = _event_index.get() if table == 'reader_events' else None
        if index is not None:
            yield from index.records(client, path, target, warnings, body)
            return
        for _, row in _json_records(client, path, table, warnings, target):
            yield row
        return
    with database(path) as db:
        columns(db, table, fields)
        projected = list(fields[:-1]) + ['length(CAST(text AS BLOB)) AS _size']
        if body:
            projected.append(bounded('text'))
        order = 'id' if key == 'id' else 'session_id, seq, id'
        query = f"SELECT {','.join(projected)} FROM {table} WHERE client=?"
        params = [client]
        if target is not None:
            query += f' AND {key}=?'
            params.append(target)
        for row in db.execute(query + ' ORDER BY ' + order, params):
            yield dict(row)


def valid_timestamp(stamp):
    if stamp is None:
        return True
    if type(stamp) not in (str, int, float):
        return False
    try:
        return epoch(iso(stamp), None) is not None
    except (OverflowError, ValueError, OSError):
        return False


def rows(client, path, table, warnings, *, body=True, target=None):
    seen = set()
    for index, row in enumerate(_records(client, path, table, warnings, body, target), 1):
        sid = row.get('session_id') if table == 'reader_events' else row.get('thread_id')
        if not identifier(row.get('id')) or (sid is not None and not identifier(sid)) or (
                row.get('project') is not None and not isinstance(row['project'], str)):
            warnings.append(f'invalid_input_identity: {table}/{index}')
            continue
        if table == 'reader_events' and (not sid or type(row.get('seq')) is not int
                                         or row['seq'] < 0 or not isinstance(row.get('kind'), str)
                                         or not valid_timestamp(row.get('timestamp'))):
            warnings.append(f'invalid_event: {table}/{index}')
            continue
        key = (sid if table == 'reader_events' else None, row['id'])
        if key in seen:
            raise ReaderError('ambiguous_input: 同一来源出现重复记录 ID')
        seen.add(key)
        if path.suffix.lower() == '.jsonl':
            row['_size'] = len(row['text'].encode()) if isinstance(row.get('text'), str) else None
        if not isinstance(row.get('role'), str) or row.get('_size') is None:
            warnings.append(f'invalid_input: {table}/{index}')
            continue
        if body and (row['_size'] > MAX_LINE or not isinstance(row.get('text'), str)):
            warnings.append(f'oversized_or_invalid_record: {table}/{index}')
            continue
        if not body:
            row.pop('text', None)
        yield row
