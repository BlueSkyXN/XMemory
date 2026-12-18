"""单会话按窗口交付。每次仍先验证整个选定范围，内容变化时不复用先前的位置。"""
import hashlib
import json

from .common import ReaderError


def serialized(row):
    return json.dumps(row, ensure_ascii=False, sort_keys=True).encode('utf-8')


class DialogueWindow:
    def __init__(self, selected, capacity):
        self.selected = selected
        self.capacity = capacity
        self.current = 1
        self.used = self.returned = self.total = 0
        self.hash = hashlib.sha256()
        self.rows = []

    def add(self, row):
        raw = serialized(row)
        self.hash.update(len(raw).to_bytes(8, 'big'))
        self.hash.update(raw)
        self.total += 1
        if len(raw) <= self.capacity:
            self._store(row, len(raw))
            return
        # 一个预检后的超长消息仍可能因 JSON 转义超过一窗。切片均可用原偏移回查。
        text = row['text']
        piece = dict(row, window_fragment=True, text='')
        size = (self.capacity - len(serialized(piece)) - 32) // 6
        if size <= 0 or not text:
            raise ReaderError('dialogue_too_large: 单条记录元数据超过上限')
        for start in range(0, len(text), size):
            part = dict(piece, text=text[start:start + size], text_offset=row['text_offset'] + start)
            self._store(part, len(serialized(part)))

    def _store(self, row, length):
        if self.used + length > self.capacity:
            self.current += 1
            self.used = 0
        self.used += length
        if self.current == self.selected:
            self.rows.append(row)
            self.returned += length

    def finish(self):
        if self.selected > self.current:
            raise ReaderError('invalid_window: 可读窗口数为 ' + str(self.current))
        return dict(number=self.selected, count=self.current, total_events=self.total,
                    next_window=self.selected + 1 if self.selected < self.current else None,
                    digest=self.hash.hexdigest())
