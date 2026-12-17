"""技能内只读脚本的维护源；由 sync_client_readers.py 分发，不安装统一 CLI。Python 3.9+ 标准库。"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
import subprocess
import sys

MAX_LINE = 8 * 1024 * 1024
TEXT_TYPES = {"text", "input_text", "output_text"}
CLIENTS = {"codex", "claude", "zcode", "qodercn", "workbuddy", "antigravity"}
SENSITIVE_KEYS = {"apikey", "accesstoken", "refreshtoken", "password", "authorization"}
SENSITIVE_SUFFIXES = ("密码", "口令", "密钥", "令牌")
SENSITIVE_FIELD = re.compile(
    r'''(?i)(?:(?<![\w-])["']?(?:api[ _-]?key|access[ _-]?token|refresh[ _-]?token|password|authorization)'''
    + '|(?:' + '|'.join(SENSITIVE_SUFFIXES) + r'''))["'”’`]?\*{0,2}[ \t]*[:：=][ \t]*''')
# 只从一段空白的起点尝试下一个字段，避免在大段缩进上反复回溯。
VALUE_END = re.compile(r'''[\r\n,;}\]，；。]|(?<![ \t])[ \t]+(?=[A-Za-z_][\w-]*[ \t]*[:=])''')
MEDIA_PLACEHOLDER = "[媒体已省略]"
MEDIA_TYPES = ("input_image", "output_image", "image", "input_audio", "output_audio", "audio")
MEDIA_URL = re.compile(r'''(?i)data:(?:image|audio)/[^\s<>"'\\)\]}`，。；、]*''')
MEDIA_FIELD = re.compile(r'''(?i)["']type["']\s*:\s*["'](?:''' + '|'.join(MEDIA_TYPES) + r'''|base64)["']''')
MEDIA_CONTINUATION = re.compile(r'[ \t]*\r?\n[ \t]*[A-Za-z0-9+/_-]{4,}={0,2}(?=[ \t]*[\r\n)\]]|$)')


def is_notice(warning):
    return warning.startswith('compressed_twin:')


class ReaderError(Exception):
    def __init__(self, message, warnings=None, *, candidates=None):
        super().__init__(message)
        self.warnings = warnings or []
        self.candidates = candidates or []


class PreflightError(ReaderError):
    def __init__(self):
        super().__init__('privacy_precheck_failed: 无法确定敏感值或媒体边界，已停止读取')


def _inline_media(match):
    header, _, data = match.group().partition(',')
    if not data:
        raise PreflightError()
    if ';base64' not in header.lower():
        return MEDIA_PLACEHOLDER
    payload = data.rstrip('.,;:!?')
    if not re.fullmatch(r'[A-Za-z0-9+/_-]+={0,2}', payload):
        raise PreflightError()
    # 数据 URL 被折行后，不能只清掉首行，把可能的编码尾段交给下游。
    if not payload.endswith('=') and MEDIA_CONTINUATION.match(match.string, match.end()):
        raise PreflightError()
    return MEDIA_PLACEHOLDER + data[len(payload):]


def redact(text):
    try:
        return _redact_text(text)
    except PreflightError:
        raise
    except Exception:
        # 不允许检查器的原始异常将正在处理的敏感文本带入日志。
        raise PreflightError() from None


def _redact_text(text):
    text = MEDIA_URL.sub(_inline_media, text)
    # 先按字段边界读取整个值；引号内的空格、转义及换行不能截断敏感值。
    pieces, cursor = [], 0
    while match := SENSITIVE_FIELD.search(text, cursor):
        begin = match.end()
        pieces.append(text[cursor:begin])
        if begin == len(text):
            cursor = begin
            continue
        if text.startswith("[REDACTED]", begin):
            pieces.append("[REDACTED]")
            cursor = begin + len("[REDACTED]")
            continue
        if text[begin] in "\r\n" or text.startswith(('|', '>'), begin):
            raise PreflightError()
        quote = {'"': '"', "'": "'", '“': '”', '‘': '’', '`': '`'}.get(text[begin])
        if quote:
            end = begin + 1
            while end < len(text):
                if text[end] == "\\":
                    end += 2
                elif text[end] == quote:
                    break
                else:
                    end += 1
            if end < len(text):
                pieces.append(text[begin] + "[REDACTED]" + quote)
                cursor = end + 1
                continue
            raise PreflightError()
        elif text[begin] in '[{':
            # Markdown 内的对象或列表可能含有多个值，不能在首个逗号处停止遮蔽。
            try:
                _, end = json.JSONDecoder().raw_decode(text, begin)
            except (ValueError, RecursionError):
                end = text.find('\n', begin)
                if end == -1:
                    end = len(text)
                if not text[begin:end].rstrip().endswith(']' if text[begin] == '[' else '}'):
                    raise PreflightError() from None
            pieces.append("[REDACTED]")
        else:
            # 无引号的字段以行、分隔符或下一个赋值字段为界，允许值内含空格。
            stop = VALUE_END.search(text, begin)
            end = stop.start() if stop else len(text)
            pieces.append("[REDACTED]")
        cursor = end
    pieces.append(text[cursor:])
    text = "".join(pieces)
    text = re.sub(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,})\b", "[REDACTED]", text)
    return re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [REDACTED]", text)


def scrub(value, *, tool=False):
    """递归处理输出字段。工具内容在序列化前剔除隐藏块、折叠媒体、遮蔽敏感值。"""
    if isinstance(value, str):
        if tool and MEDIA_FIELD.search(value):
            # 个别工具在结构化返回里又嵌了一层 JSON 字符串。
            try:
                embedded = json.loads(value)
            except ValueError:
                raise PreflightError() from None
            return json.dumps(scrub(embedded, tool=True), ensure_ascii=False)
        return redact(value)
    if isinstance(value, list):
        return [scrub(x, tool=tool) for x in value if not tool or not isinstance(x, dict)
                or x.get("type") not in ("reasoning", "thinking", "redacted_thinking")]
    if not isinstance(value, dict):
        return value

    source = value.get("source")
    media_source = tool and isinstance(source, dict) and source.get("type") == "base64"
    if tool and (value.get("type") in MEDIA_TYPES or (media_source and len(value) == 1) or
                 (value.get("type") == "base64" and str(value.get("media_type", "")).startswith(("image/", "audio/")))):
        return MEDIA_PLACEHOLDER
    result = {}
    for key, item in value.items():
        name = key.lower() if isinstance(key, str) else ""
        if tool and name in {"reasoning", "thinking", "encrypted_content", "signature"}:
            continue
        safe_key = redact(key) if isinstance(key, str) else key
        if re.sub(r"[ _-]", "", name) in SENSITIVE_KEYS or name.endswith(SENSITIVE_SUFFIXES):
            result[safe_key] = "[REDACTED]"
        elif media_source and key == "source":
            result[safe_key] = MEDIA_PLACEHOLDER
        else:
            result[safe_key] = scrub(item, tool=tool)
    return result


def visible_text(value):
    """白名单提取正文；永不递归展开 reasoning、providerData 或任意未知对象。"""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(visible_text(x) for x in value if isinstance(x, (str, dict)))
    if isinstance(value, dict) and value.get("type") in TEXT_TYPES:
        return str(value.get("text", ""))
    return ""


def tool_text(value):
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except ValueError:
            # 破损的媒体对象无法可靠区分普通字段与残留载荷。
            if MEDIA_FIELD.search(value):
                raise PreflightError() from None
            return redact(value)
        if isinstance(decoded, str) and MEDIA_FIELD.search(decoded):
            return scrub(decoded, tool=True)
        if not isinstance(decoded, (dict, list)):
            return redact(value)
        value = decoded
    return json.dumps(scrub(value, tool=True), ensure_ascii=False)


def iso(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000 if value > 100000000000 else value,
                                      timezone.utc).isoformat()
    return str(value)


ISO_PARTS = re.compile(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?)(?:[.,](\d+))?(?:([+-])(\d{2}):?(\d{2})?)?")


def parse_iso(value):
    """ISO 时间；Python 3.9/3.10 的 fromisoformat 不认 Z、非 3/6 位小数秒和 +0000，先规整成它认的写法。"""
    text = str(value).strip()
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    m = ISO_PARTS.fullmatch(text)
    if m:
        base, fraction, sign, hours, minutes = m.groups()
        text = base + ("." + (fraction + "00000")[:6] if fraction else "")
        text += f"{sign}{hours}:{minutes or '00'}" if sign else ""
    return datetime.fromisoformat(text)


def epoch(value, default=0):
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value / 1000 if value > 100000000000 else value
    try:
        d = parse_iso(value)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    except (ValueError, OverflowError, OSError):
        return default


def recent_activity(path, since, field):
    """仅在索引会排除较新原件时找续聊证据。改写时间与无法核实的尾部都不能证明命中。"""
    if path.suffix == '.zst':
        return None
    try:
        with path.open('rb') as stream:
            start = max(0, stream.seek(0, 2) - 64 * 1024)
            stream.seek(start)
            lines = stream.read(64 * 1024).splitlines()
    except OSError:
        return None
    if start:
        lines = lines[1:]  # 第一段可能从某条记录中间开始。
    latest = None
    for line in lines[-32:]:
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        stamp = row.get(field) if isinstance(row, dict) else None
        instant = epoch(stamp, None)
        if instant is not None and instant >= since and (latest is None or instant > epoch(latest)):
            latest = iso(stamp)
    return latest


def fingerprint(path):
    path = path.resolve()
    s = path.stat()
    return hashlib.sha256(f"{path}:{s.st_ino}:{s.st_size}:{s.st_mtime_ns}".encode()).hexdigest()[:24]


def database_files(path):
    """记录主库和旁文件的代次，识别读取期间的替换、恢复或写入。"""
    files = {}
    for source in (path, Path(str(path) + "-wal"), Path(str(path) + "-journal"), Path(str(path) + "-shm")):
        try:
            stat = source.stat()
        except FileNotFoundError:
            if source == path:
                raise
            continue
        except PermissionError as exc:
            if source == path:
                raise
            raise sqlite3.OperationalError(
                f'sqlite_sidecar_unavailable: 无法核对 {source.name}，请确认读取权限或稍后重试') from exc
        files[source] = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return files


def require_same_files(path, before):
    try:
        unchanged = database_files(path) == before
    except (FileNotFoundError, PermissionError, sqlite3.OperationalError):
        unchanged = False
    if not unchanged:
        raise sqlite3.OperationalError('source_changed_during_read: 数据库或日志已变化或无法复核，请重读')


def _wal_checksum(pairs, data, state=(0, 0)):
    first, second = state
    for a, b in pairs.iter_unpack(data):
        first = (first + a + second) & 0xffffffff
        second = (second + b + first) & 0xffffffff
    return first, second


def check_detached_wal(wal):
    """SQLite 遇到坏帧时只恢复有效前缀。离线归档按帧核对，避免把旧视图报为完整。"""
    with wal.open('rb') as stream:
        header = stream.read(32)
        if len(header) != 32:
            raise sqlite3.OperationalError('sqlite_wal_index_unavailable: 离线 WAL 文件头不完整')
        magic, version, size, sequence, salt1, salt2, c1, c2 = struct.unpack('>8I', header)
        pairs = struct.Struct('<II' if magic == 0x377f0682 else '>II')
        state = _wal_checksum(pairs, header[:24])
        if (magic not in (0x377f0682, 0x377f0683) or version != 3007000 or
                not 512 <= size <= 65536 or size & (size - 1) or state != (c1, c2)):
            raise sqlite3.OperationalError('sqlite_wal_index_unavailable: 离线 WAL 文件头校验失败')

        # WAL 在 RESTART 后可原地复用，文件尾可能仍是旧代帧。只验证当前代，
        # 完整的未提交帧也参与滚动校验，事务是否提交仍由 SQLite 判断。
        committed = False
        length = os.fstat(stream.fileno()).st_size
        for _ in range(32, length, size + 24):
            frame = stream.read(24)
            if len(frame) != 24:
                return '离线 WAL 帧头被截断'
            number, commit, s1, s2, c1, c2 = struct.unpack('>6I', frame)
            if (s1, s2) != (salt1, salt2):
                if committed and 0 < ((salt1 - s1) & 0xffffffff) <= sequence and s2 != salt2:
                    return
                return '离线 WAL 帧代次不匹配'
            page = stream.read(size)
            if len(page) != size:
                return '离线 WAL 页面被截断'
            state = _wal_checksum(pairs, frame[:8], state)
            state = _wal_checksum(pairs, page, state)
            if not number or state != (c1, c2):
                return '离线 WAL 帧校验失败或含回滚后残留的帧'
            if commit:
                committed = True


@contextmanager
def read_transaction(uri, *, detached_wal=False):
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as con:
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA query_only=ON')
        con.execute('PRAGMA temp_store=MEMORY')
        if detached_wal:
            con.execute('PRAGMA mmap_size=0')
        con.execute('BEGIN')
        # 在交给调用者前取得原生读锁和一致视图，失败时结果尚未交付。
        con.execute('PRAGMA schema_version').fetchone()
        if detached_wal and con.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
            raise sqlite3.OperationalError('sqlite_wal_index_unavailable: 主库未使用 WAL 模式')
        yield con


@contextmanager
def open_readonly_database(path, *, warnings=None):
    from . import readonly_vfs
    before = database_files(path)
    wal, shm = (Path(str(path) + suffix) for suffix in ('-wal', '-shm'))
    empty_wal = wal in before and shm not in before and before[wal][2] == 0
    detached_wal = wal in before and shm not in before and not empty_wal
    if detached_wal:
        issue = check_detached_wal(wal)
        if issue:
            message = f'sqlite_wal_incomplete: {wal}；{issue}，只使用 SQLite 可恢复的提交，请核对归档'
            if warnings is None:
                raise sqlite3.OperationalError(message)
            warnings.append(message)
    uri = path.as_uri() + '?mode=ro'
    verify_source = detached_wal
    active_wal = wal in before and not empty_wal
    with ExitStack() as stack:
        if os.name == 'nt' and active_wal and not detached_wal:
            # Windows 原生 VFS 的部分版本用 OPEN_ALWAYS 打开 SHM。在读事务期间保留
            # 一个已存在文件的只读句柄，避免文件消失后被映射入口重新创建。
            try:
                stack.enter_context(shm.open('rb'))
            except OSError as exc:
                raise sqlite3.OperationalError('sqlite_wal_index_unavailable: 无法打开已有的 -shm') from exc
        vfs = readonly_vfs.name(allow_wal=active_wal, detached_wal=detached_wal)
        probe = readonly_vfs.wal_open_denied.set(False)
        try:
            con = stack.enter_context(read_transaction(uri + '&readonly_shm=1&vfs=' + vfs, detached_wal=detached_wal))
        except sqlite3.OperationalError:
            # 已 checkpoint 的 WAL 模式主库（或 PERSIST_WAL 正常退出留下的 0 字节 -wal）
            # 首次 SELECT 仍会要求创建 WAL。仅在无未落盘日志时直接读取主库并校验前后代次。
            if not ((len(before) == 1 or (len(before) == 2 and empty_wal)) and readonly_vfs.wal_open_denied.get()):
                raise
            require_same_files(path, before)
            con = stack.enter_context(read_transaction(uri + '&immutable=1'))
            verify_source = True
        finally:
            readonly_vfs.wal_open_denied.reset(probe)
        if verify_source:
            require_same_files(path, before)
        yield con
    if verify_source:
        require_same_files(path, before)


_request_databases = ContextVar("client_reader_databases", default=None)


@contextmanager
def database_request(warnings=None):
    """同一检索命令可以逐个读取数百个会话，每个来源只打开一个读事务。"""
    with ExitStack() as stack:
        token = _request_databases.set((stack, {}, warnings))
        try:
            yield
        finally:
            _request_databases.reset(token)


@contextmanager
def database(path):
    path = path.resolve()
    request = _request_databases.get()
    if request is None:
        with open_readonly_database(path) as con:
            yield con
    else:
        stack, connections, warnings = request
        if path not in connections:
            connections[path] = stack.enter_context(open_readonly_database(path, warnings=warnings))
        yield connections[path]


def columns(con, table, required):
    names = {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}
    if not set(required) <= names:
        raise ReaderError(f"unsupported_schema: {table} 缺少必要字段")
    return names


def jsonl_stem(path):
    """Codex 冷会话会被改写为 .jsonl.zst；文件名身份按去掉两层后缀后的主干计算。"""
    name = path.name
    if name.lower().endswith(".zst"):
        name = name[:-4]
    if name.lower().endswith(".jsonl"):
        name = name[:-6]
    return name


def zstd_rows(path, warnings):
    """流式解压读取 .jsonl.zst；byte 偏移基于解压后字节流，重放需按序解压。"""
    from . import runtime
    if not runtime.backend():
        warnings.append(f"zstd_missing: {path}; " + runtime.REGISTRY['zstd']['missing'])
        return
    offset = 0
    try:
        with runtime.open_zstd(path) as stream:
            while True:
                raw = stream.readline(MAX_LINE + 1)
                if not raw:
                    break
                if len(raw) > MAX_LINE:
                    warnings.append(f"oversized_record: {path}#byte:{offset}")
                    while raw:
                        offset += len(raw)
                        if raw.endswith(b"\n"):
                            break
                        raw = stream.readline(MAX_LINE + 1)
                    continue
                try:
                    item = json.loads(raw)
                    if not isinstance(item, dict):
                        raise ValueError("not an object")
                except (ValueError, UnicodeDecodeError):
                    warnings.append(f"invalid_or_partial_record: {path}#byte:{offset}")
                    offset += len(raw)
                    continue
                yield offset, item
                offset += len(raw)
    except Exception as exc:
        # 后端有各自的解码异常类型；只报告类型与路径，不回显原始输入。
        warnings.append(f"zstd_stream_error: {path}; {type(exc).__name__}")


def metadata_rows(path, warnings, *, project_tail=False):
    """合计最多 32 行、64 KiB。按项目查普通文件时给尾部归属记录预留部分预算。"""
    from . import runtime
    tail_bytes = 16 * 1024 if project_tail and path.suffix != '.zst' else 0
    remaining = 64 * 1024 - tail_bytes
    try:
        with (runtime.open_zstd(path) if path.suffix == '.zst' else path.open('rb')) as stream:
            for _ in range(24 if tail_bytes else 32):
                if not remaining:
                    break
                line = stream.readline(remaining)
                if not line:
                    return
                remaining -= len(line)
                try:
                    row = json.loads(line)
                except (UnicodeError, ValueError):
                    if not remaining and not line.endswith(b"\n"):
                        break
                    warnings.append(f'invalid_header_record: {path}')
                    continue
                if isinstance(row, dict):
                    yield 'head', row
            warnings.append(f'file_header_limit: {path}; 可用 --catalog-metadata 核对完整记录')
            if tail_bytes:
                head_end = stream.tell()
                end = stream.seek(0, 2)
                if head_end >= end:
                    return
                stream.seek(max(0, end - tail_bytes))
                # 第一个片段可能从 JSON 字符串中间开始，永远不据它推断归属。
                tail = stream.read(tail_bytes).splitlines()[1:]
                for line in reversed(tail[-8:]):
                    try:
                        row = json.loads(line)
                    except (UnicodeError, ValueError):
                        continue
                    if isinstance(row, dict):
                        yield 'tail', row
    except Exception as exc:
        # 标准库和可选 zstd 后端的解码异常不同，只返回类型和来源。
        warnings.append(f'file_header_unavailable: {path}; {type(exc).__name__}')


def json_rows(path, warnings):
    """按打开时长度逐行读取；完整检查元数据，不缓存整段历史正文。"""
    if path.name.lower().endswith(".zst"):
        yield from zstd_rows(path, warnings)
        return
    start = path.stat()
    with path.open("rb") as stream:
        while stream.tell() < start.st_size:
            offset = stream.tell()
            raw = stream.readline(min(MAX_LINE + 1, start.st_size - offset))
            if not raw:
                break
            if len(raw) > MAX_LINE:
                warnings.append(f"oversized_record: {path}#byte:{offset}")
                while raw and not raw.endswith(b"\n") and stream.tell() < start.st_size:
                    raw = stream.readline(min(MAX_LINE + 1, start.st_size - stream.tell()))
                continue
            try:
                item = json.loads(raw)
                if not isinstance(item, dict):
                    raise ValueError("not an object")
            except (ValueError, UnicodeDecodeError):
                warnings.append(f"invalid_or_partial_record: {path}#byte:{offset}")
                continue
            yield offset, item
    finish = path.stat()
    if (start.st_size, start.st_mtime_ns) != (finish.st_size, finish.st_mtime_ns):
        warnings.append("source_changed_during_read")
