"""显式提供的跨端材料。仅识别固定字段，不把任意数据库表或模型日志猜成记忆。"""
from pathlib import Path
import re

from .common import MAX_LINE, ReaderError, columns, database, epoch, iso, json_rows


FIELDS = {
    'reader_memory': ('client', 'id', 'thread_id', 'project', 'role', 'text'),
    'reader_events': ('client', 'session_id', 'id', 'seq', 'timestamp', 'project', 'role', 'kind', 'text'),
}


def input_path(args):
    path = Path(args.input).expanduser().resolve()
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


def _records(client, path, table, warnings, body, target):
    fields = FIELDS[table]
    key = 'id' if table == 'reader_memory' else 'session_id'
    if path.suffix.lower() == '.jsonl':
        for _, row in json_rows(path, warnings):
            if 'client' not in row:
                warnings.append('invalid_supplied_schema: ' + table)
                continue
            if row.get('client') == client and (target is None or row.get(key) == target):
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
