"""从已预检的工具结果中截取可核实的小段回执。保留原文和偏移，不把自述当作执行。"""
import json
import re

# 只接受能在原件中精确定位的短格式。拒绝整行附带的任意指令、日志正文与参数。
_BOUNDARY = r'(?:^|\\n)[ \t]*'
_END = r'(?=[ \t]*(?:$|\\[nr]|\r?$))'
_TEST = (r'(?:={1,100} ?)?(?:\d+ (?:passed|failed|errors?|skipped|xfailed|xpassed|warnings?)'
         r'(?:, )?){1,10}(?: in [0-9.]+s)?[ =]*|Ran \d+ tests? in [0-9.]+s'
         r'|FAILED \((?:(?:failures|errors|skipped)=\d+[, ]*){1,4}\)'
         r'|Tests?\s+\d+ (?:passed|failed)(?: \| \d+ (?:passed|failed|skipped))*'
         r'(?: \(\d+\))?|\d+ 项(?:测试)?通过(?:[，、 ]*\d+ 项?(?:失败|跳过)){0,2}')
_STATE = (r'(?:build|deployment|release|migration|sync|verification|validation|'
          r'构建|部署|发布|迁移|同步|验证|回填|导入|写入)\s*[:：]?\s*'
          r'(?:succeeded|failed|completed|cancelled|成功|失败|完成|已取消)(?:[。.!])?'
          r'|(?:[\w.]+Error|fatal|error)[:：]\s*(?:permission denied|access denied|'
          r'connection refused|timed out|no such file or directory|disk full|database is locked)'
          r'|HTTP(?:/[\d.]+)? [45]\d\d(?: [A-Za-z ]{1,40})?'
          r'|(?:Process exited with code|exit (?:status|code)[: ]*)\s*-?[1-9]\d{0,4}')
_FIELDS = (r'"(?:conclusion|mergeStateStatus|state|status)"\s*:\s*'
           r'"(?:success|succeeded|completed|failure|failed|cancelled|merged|closed|rejected|timed_out|conflict)"'
           r'|"(?:passed|failed|errors|skipped|exit_?code|rows_affected|updated_rows|inserted_rows|deleted_rows)"'
           r'\s*:\s*-?\d{1,12}(?=\s*[,}])')
_PATTERNS = (
    ('tests', re.compile(_BOUNDARY + '(' + _TEST + ')' + _END, re.I | re.M)),
    ('result', re.compile(_BOUNDARY + '(' + _STATE + ')' + _END, re.I | re.M)),
)
_FIELD = re.compile(_FIELDS, re.I)
_HIDDEN = re.compile(r'<(?:/?(?:think|thinking|analysis|reasoning|encrypted_content|redacted_thinking))\b', re.I)


def _status(text):
    """只识别工具结果对象顶层的常用字段，跳过内容字符串和检索结果数组。"""
    if not text.startswith('{') or len(text) > 1024 * 1024:
        return []
    decoder = json.JSONDecoder()
    pos = 1
    keep = []
    try:
        while True:
            pos = re.compile(r'\s*').match(text, pos).end()
            if text[pos] == '}':
                return keep if not text[pos + 1:].strip() else []
            key, end = decoder.raw_decode(text, pos)
            if not isinstance(key, str):
                return []
            value_start = re.compile(r'\s*:\s*').match(text, end).end()
            _, end = decoder.raw_decode(text, value_start)
            match = _FIELD.match(text, pos)
            if match and match.end() == end:
                keep.append(('status', pos, end))
            pos = re.compile(r'\s*').match(text, end).end()
            if text[pos] == ',':
                pos += 1
            elif text[pos] != '}':
                return []
    except (AttributeError, IndexError, ValueError, RecursionError):
        return []


def select(text):
    """选取有原始位置的短回执。每类保留首尾，避免最后一次成功掩盖先前失败。"""
    if _HIDDEN.search(text):
        return []
    results = []
    for label, pattern in _PATTERNS:
        first = last = None
        for match in pattern.finditer(text):
            start, end = match.span(1)
            if 0 < end - start <= 300:
                last = (label, start, end)
                first = first or last
        if first:
            results.append(first)
            if first != last:
                results.append(last)
    fields = _status(text)
    if fields:
        results.append(fields[0])
        if len(fields) > 1:
            results.append(fields[-1])
    return sorted(results, key=lambda r: r[1])
