"""Antigravity CLI 的逐会话 SQLite。只展开已核对的问答字段，不搜索二进制内的字符串。"""
import re
import sqlite3
from pathlib import Path

from ..common import MAX_LINE, ReaderError, columns, open_readonly_database
from ..sessions import event
from .antigravity import UUID, user_parts


def _integer(data, pos):
    value = 0
    for shift in range(0, 70, 7):
        byte = data[pos]
        pos += 1
        if shift == 63 and byte > 1:
            raise ValueError
        value |= (byte & 127) << shift
        if byte < 128:
            return value, pos
    raise ValueError


def _fields(data):
    """有界读取 protobuf 的直接子字段。只沿下面写明的固定路径进入消息。"""
    pos = 0
    count = 0
    while pos < len(data):
        count += 1
        tag, pos = _integer(data, pos)
        number, wire = divmod(tag, 8)
        if not 0 < number < 2**29 or count > 65536:
            raise ValueError
        if wire == 0:
            value, pos = _integer(data, pos)
        elif wire in (1, 2, 5):
            if wire == 2:
                size, pos = _integer(data, pos)
            else:
                size = 8 if wire == 1 else 4
            if size > len(data) - pos:
                raise ValueError
            value = data[pos:pos + size]
            pos += size
        else:
            raise ValueError
        yield number, wire, value


def _values(data, key, kind=2):
    for number, wire, value in _fields(data):
        if number == key:
            if wire != kind:
                raise ValueError
            yield value


def _one(data, key, kind=2, optional=False):
    found = _values(data, key, kind)
    value = next(found, None)
    if (value is None and not optional) or next(found, None) is not None:
        raise ValueError
    return value


def _request(payload):
    # 19.3 的文本块或命令块按原顺序拼接。命令只读名字，后面的技能说明不属于用户。
    pieces = []
    for block in _values(payload, 3):
        (number, wire, value), = _fields(block)
        if wire != 2 or number not in (1, 2):
            raise ValueError
        if number == 2:
            name = _one(_one(_one(value, 27), 1), 1)
            if not re.fullmatch(rb'[A-Za-z0-9_-]{1,80}', name):
                raise ValueError
            pieces.append(b'/' + bytes(name))
        else:
            pieces.append(value)
    text = b''.join(pieces)
    full = _one(payload, 2, optional=True)
    if not pieces or (full is not None and full != text):
        raise ValueError
    return text.decode('utf-8')


def _decode(raw, expected_type, status):
    data = memoryview(raw)
    if _one(data, 1, 0) != expected_type or _one(data, 4, 0) != status:
        raise ValueError
    stamp = _one(_one(data, 5), 1)
    seconds = _one(stamp, 1, 0)
    nanos = _one(stamp, 2, 0, optional=True) or 0
    if seconds > 99999999999 or nanos >= 1000000000:
        raise ValueError
    if expected_type == 14:
        if status not in (3, 5):
            raise ValueError
        return _request(_one(data, 19)), seconds, False
    if status not in (3, 5, 6, 7):
        raise ValueError
    response = _one(data, 20)
    # 20.1 是可见正文，20.8 在部分版本中保留相同文本。没有正文时不取其他字段补齐。
    text = _one(response, 1, optional=True)
    mirror = _one(response, 8, optional=True)
    if mirror is not None and mirror != text:
        raise ValueError
    calls = next(_values(response, 7), None) is not None
    return bytes(text or b'').decode('utf-8'), seconds, calls


def identity(db):
    columns(db, 'trajectory_meta', ['cascade_id'])
    columns(db, 'steps', ['idx', 'step_type', 'status', 'step_format', 'step_payload'])
    rows = db.execute('SELECT cascade_id FROM trajectory_meta LIMIT 2').fetchall()
    if len(rows) != 1 or not isinstance(rows[0][0], str) or not UUID.fullmatch(rows[0][0]):
        raise ReaderError('ambiguous_trajectory: 无法核实该库的唯一会话 ID')
    return rows[0][0]


def events(session, warnings):
    path = Path(session['source'])
    # 搜索多个会话时逐库关闭，避免为整批文件持有数百个连接。
    try:
        with open_readonly_database(path, warnings=warnings) as db:
            if identity(db) != session['session_id']:
                warnings.append('trajectory_mismatch: 步骤库与索引的会话 ID 不同')
                return
            sql = ('SELECT idx, step_type, status, step_format, CASE WHEN step_type IN (14,15) '
                   "AND typeof(step_payload)='blob' AND length(step_payload)<=? THEN step_payload END "
                   'FROM steps ORDER BY idx')
            count = 0
            for idx, typ, status, fmt, raw in db.execute(sql, (MAX_LINE,)):
                if type(idx) is not int or idx != count:
                    warnings.append('step_sequence_gap: 步骤序号有缺口或重复')
                    return
                count += 1
                loc = f'steps/{idx}'
                if fmt != 0 or typ not in (14, 15, 17, 23, 101, 132):
                    warnings.append('unsupported_step: ' + loc)
                    continue
                if typ not in (14, 15):
                    continue
                try:
                    text, stamp, calls = _decode(raw, typ, status)
                except (IndexError, TypeError, ValueError):
                    warnings.append('invalid_step_payload: ' + loc)
                    continue
                if not text:
                    continue
                parts = user_parts(text, loc, warnings) if typ == 14 else [('', 'assistant', 'message', text)]
                for suffix, author, kind, body in parts:
                    item = event(session, loc + suffix, author, body, kind=kind, record_id=str(idx),
                                 stamp=stamp, native_session_id=session['session_id'],
                                 project=session.get('project'), with_tool_call=calls)
                    if typ == 15 and status == 5 and not calls:
                        item['tool_link_unknown'] = True
                    yield item
            if session.get('step_count') is not None and session['step_count'] != count:
                warnings.append('step_count_mismatch: 步骤数量与索引不一致')
    except (ReaderError, OSError, sqlite3.Error) as exc:
        warnings.append('steps_unavailable: ' + type(exc).__name__)
