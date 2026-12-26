"""P1 分段与续跑。按原消息验证前缀，断点只保存指纹、片段终点和已核对的结果。"""
from extraction import QUOTED
from library import digest
from sources import Failure


def path(entry, folder):
    prefix = 'sources/sessions/'
    if not entry['file'].startswith(prefix):
        raise Failure('invalid_library', '请核对会话记录的位置')
    return 'sources/%s/%s' % (folder, entry['file'][len(prefix):])


def checkpoint(rows, card, model):
    record = dict(keys=[row['_key'] for row in rows], offset=rows[-1].get('_end', 0), card=card, model=model)
    return dict(record, checksum=digest(record))


def quoted(row):
    if '_quoted' in row:
        return row['_quoted']
    return row['role'] == 'user' and ('pasted' in row.get('flags', ()) or bool(QUOTED.search(row['text'])))


def tail(row, end=None):
    speaker = '转贴' if quoted(row) else dict(user='用户', assistant='助手', tool='回执')[row['role']]
    end = len(row['text']) if end is None else end
    return speaker + '：' + row['text'][max(0, end - 150):end]


def resume(library, entry, rows):
    """只重用连续匹配的部分。改过的消息即使只动了结尾，也从该条开头重做。"""
    saved = path(entry, 'checkpoints')
    history = library.rows(saved) if library.file(saved).is_file() else []
    prepared = []
    for row in rows:
        key = digest([entry['client'], entry['session_id'], entry['project'], row['id'], row['role'],
                      row.get('timestamp'), row.get('flags'), row['text']])
        prepared.append(dict(row, _key=key, _quoted=quoted(row)))
    done, index, offset = [], 0, 0
    for part in history:
        if not isinstance(part, dict) or part.get('checksum') != digest({k: v for k, v in part.items() if k != 'checksum'}):
            raise Failure('invalid_library', '会话断点损坏，请核对 sources/checkpoints 下的分段记录')
        start = index
        for key in part['keys']:
            if index == len(prepared) or prepared[index]['_key'] != key:
                break
            index += 1
        if index - start < len(part['keys']):
            # 修订落在包内时，旧小结和跨过修订点的事件也必须失效。
            if index > start:
                stable = prepared[start:index]
                refs = {r['id'] for r in stable}
                if any(refs.intersection(e['refs']) and not refs.issuperset(e['refs']) for e in part['card']['events']):
                    # 一条合并事件同时引用了修订点前后的消息，不能连同未变的依据一起丢掉。
                    index = start
                    break
                events = [e for e in part['card']['events'] if refs.issuperset(e['refs'])]
                if events or index < len(prepared):
                    done.append(checkpoint(stable, dict(events=events), part['model']))
                    offset = 0
                else:
                    index = start
            break
        done.append(part)
        offset = part['offset']
        if offset:
            index -= 1
    previous = ''
    if offset:
        row = prepared[index]
        previous = tail(row, offset)
        prepared[index] = dict(row, text=row['text'][offset:], _start=offset)
    elif index:
        previous = tail(prepared[index - 1])
    return done, prepared[index:], previous


def size(row):
    # 消息编号、作者、时间、转贴及旧记忆标记。切开长消息时每段都要重新标注。
    return len(row['text'].encode('utf-8')) + overhead(row)


def overhead(row):
    return 80 + len(str(row.get('timestamp') or '').encode('utf-8'))


def pieces(rows, capacity):
    """按消息边界分段。超长单条沿 UTF-8 字符边界切开，每片仍引用同一个原始消息编号。"""
    group, used = [], 0
    for row in rows:
        length = size(row)
        if group and used + length > capacity:
            yield group
            group, used = [], 0
        if length > capacity:
            raw, start, offset = row['text'].encode('utf-8'), 0, row.get('_start', 0)
            space = capacity - overhead(row)
            if space <= 0:
                raise Failure('invalid_budget', '预算不足以容纳一条消息')
            while len(raw) - start > space:
                fragment = raw[start:start + space].decode('utf-8', errors='ignore')
                if not fragment:
                    raise Failure('invalid_budget', '预算不足以容纳一条消息')
                offset += len(fragment)
                yield [dict(row, text=fragment, _end=offset)]
                start += len(fragment.encode('utf-8'))
            row = dict(row, text=raw[start:].decode('utf-8'), _start=offset)
            length = size(row)
        group.append(row)
        used += length
    if group:
        yield group


def context(history, previous, names, limit):
    """只给上一条末尾、最近的小结和事件，不把旧编号放进本段引用表。"""
    lines = ['前面各段已提取（仅供衔接，不可引用）。只返回本段新增事件，摘要更新至本段。']
    if previous:
        lines.append('上一条末尾：' + previous)
    for part in reversed(history):
        card = part['card']
        if card.get('summary'):
            lines.append('摘要：' + card['summary'][:limit // 12])
            break
    lines.append('最近事件（从新到旧）：')
    for part in reversed(history):
        for event in reversed(part['card']['events']):
            lines.append('- %s：%s' % (names[event['type']], event['text']))
            if len(lines) >= 14:
                break
        if len(lines) >= 14:
            break
    return '\n'.join(lines).encode('utf-8')[:limit].decode('utf-8', errors='ignore')
