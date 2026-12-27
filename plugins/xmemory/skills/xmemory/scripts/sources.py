"""通过独立 Reader 的标准输出取材。仅核对来源和身份，不根据新旧或顺序判断知识。"""
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


CLIENTS = ('codex', 'claude', 'zcode', 'qodercn', 'workbuddy', 'antigravity')
PAGE_CHARS = 24000
READER_TIMEOUT = 180
READER_VERSION = '0.11.0'
UPGRADE = f'请核对 Client Readers {READER_VERSION} 或兼容版本及对应技能路径'


class Failure(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.details = details


def reader_script(client, explicit=None):
    name = 'read-' + client
    skills = Path(__file__).resolve().parents[2]
    if explicit is None:
        # 同一发行包或同一市场的配套版本。不要按目录时间猜测最新版。
        locations = [skills]
        standalone = Path(__file__).resolve().parent / 'readers'
        if standalone.is_dir():
            locations = [standalone]
        if skills.parent.name == 'xmemory' and skills.parent.parent.name == 'plugins':
            locations.append(skills.parent.parent / 'client-readers' / 'skills')
        plugin = skills.parent
        if (plugin.parent.name == 'xmemory' and plugin.parent.parent.name == 'xmemory-marketplace'
                and plugin.parent.parent.parent.name == 'cache'):
            locations.append(plugin.parent.parent / 'client-readers' / READER_VERSION / 'skills')
        scripts = [folder / name / 'scripts/read.py' for folder in locations]
    else:
        scripts = [explicit.expanduser().absolute()]
    for path in scripts:
        if tuple(path.parts[-3:]) == (name, 'scripts', 'read.py') and path.is_file():
            return path
    if explicit is not None:
        raise Failure('reader_unavailable', f'请将 --reader 指向 {name}/scripts/read.py')
    raise Failure('reader_unavailable', f'请安装 Client Readers {READER_VERSION}，独立安装时将 {name}/ 与 xmemory/ 放在同一技能目录下')


def session_reader_revision(args):
    """独立技能可以原位换版。Claude 插话的可见性取决于实际运行的读取器，不能只看原件时间。"""
    if args.client != 'claude' or args.input or args.source == 'sqlite':
        return None
    try:
        script = reader_script(args.client, args.reader).resolve()
        runtime = script.parent / 'client_readers'
        # 两版 read.py 启动脚本相同。每个采集范围只核对一次，不把安装路径写入进度。
        revision = hashlib.sha256()
        for path in (script, runtime / 'sessions.py', runtime / 'clients/claude.py'):
            if path.is_file():
                revision.update(hashlib.sha256(path.read_bytes()).digest())
        return revision.hexdigest()
    except OSError:
        raise Failure('reader_unavailable', UPGRADE) from None


def queued_prompt_ref(row):
    """读取器输出中的 record_ref 在标准化会话里保存为 source_ref。"""
    ref = row.get('record_ref') or row.get('source_ref') or ''
    if row.get('role') == 'user' and '/attachment:queued_command/prompt/' in ref:
        return ref
    return None


def read(args, *command):
    return _request(args, command, pages=False)[0]


def file_text(args, path):
    """一次预检后拼接同一文件的连续正文页。清单分页和正文偏移是两套边界。"""
    cmd = ('memory', 'read', '--path=' + path, '--format', 'jsonl', '--max-chars', '100000')
    pages = _request(args, cmd, pages=True)
    pieces, offset, first = [], 0, None
    expected = str(Path(path).expanduser().resolve())
    for n, page in enumerate(pages):
        coverage = page['coverage']
        if (page['warnings'] or coverage.get('scan_complete') is not True or page.get('has_more') is not False
                or len(page['items']) != 1 or not isinstance(page['items'][0], dict)):
            raise Failure('incomplete_text', '文件预检或分页不完整，请用 Reader 核查来源', warnings=warning_codes(page))
        row = page['items'][0]
        if first is None:
            first = dict(row, coverage=coverage)
        text = row.get('text')
        if (not isinstance(text, str) or not isinstance(row.get('sha256'), str)
                or row.get('source_ref') != expected
                or not row.get('role') or row.get('text_offset') != offset
                or any(row.get(k) != first.get(k) for k in ('role', 'sha256', 'text_chars'))):
            raise Failure('incomplete_text', '文件身份、修订或偏移不一致，请重新读取')
        offset += len(text)
        more = n + 1 < len(pages)
        if ('next_text_offset' not in row or row['next_text_offset'] != (offset if more else None)
                or (more and not text) or (not more and row.get('text_chars') != offset)):
            raise Failure('incomplete_text', '正文页缺失或超出范围，请重新读取')
        pieces.append(text)
    return first, ''.join(pieces)


def inventory(args, *command):
    """消费一次完整的 JSONL 枚举。末页缺失、页码不连续或后段报错均不可当作清单。"""
    pages = _request(args, (*command, '--limit', '200', '--format', 'jsonl'), pages=True)
    count = 0
    total = pages[0]['coverage'].get('total_items')
    for n, page in enumerate(pages, 1):
        count += len(page['items'])
        more = n < len(pages)
        if (page.get('has_more') is not more or page['coverage'].get('total_items') != total
                or type(page['coverage'].get('scan_complete')) is not bool
                or any(not isinstance(row, dict) for row in page['items'])
                or page.get('next_offset') != (count if more else None)
                or (more and not page['items']) or 'next_offset' not in page):
            raise Failure('incomplete_inventory', UPGRADE)
    if type(total) is not int or count != total:
        raise Failure('incomplete_inventory', UPGRADE)
    return pages


class _SessionBatch:
    """每个采集范围共用一个隔离子进程。每次只发送一项，保持调用限额和失败边界。"""

    def __init__(self, script):
        from concurrent.futures import ThreadPoolExecutor
        self.proc = subprocess.Popen([sys.executable, '-I', '-B', str(script), '--session-batch-v1'],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.number = 0
        self.failed = False
        self.io = ThreadPoolExecutor(max_workers=1)

    def _exchange(self, request):
        self.proc.stdin.write(request)
        self.proc.stdin.flush()
        return self.proc.stdout.readline()

    def request(self, argv, pages):
        from concurrent.futures import TimeoutError
        self.number += 1
        raw = json.dumps([self.number, argv]).encode('utf-8') + b'\n'
        try:
            # Windows 的匿名管道不能用 select。限制单次读写时间，等待模型时不计时。
            reply = self.io.submit(self._exchange, raw).result(timeout=READER_TIMEOUT)
            number, code, results = json.loads(reply)
            if (not reply.endswith(b'\n') or type(number) is not int or number != self.number
                    or type(code) is not int or code not in (0, 2)
                    or not isinstance(results, list) or not results or (not pages and len(results) != 1)):
                raise ValueError
            return code, results
        except TimeoutError:
            self.failed = True
            self.proc.kill()
            raise Failure('reader_timeout', '读取超时，请缩小范围或定位到单个原件') from None
        except (OSError, ValueError, TypeError, RecursionError):
            self.failed = True
            self.proc.kill()
            raise Failure('reader_unavailable', UPGRADE) from None

    def close(self):
        with suppress(OSError):
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.io.shutdown()
        self.proc.stdout.close()


def open_session_batch(args):
    script = reader_script(args.client, args.reader)
    # 显式指定的旧版或独立脚本仍走原有的单次调用。已开始的请求不自动重发。
    if not (script.parent / 'client_readers/batch.py').is_file():
        return None
    try:
        return _SessionBatch(script)
    except OSError:
        raise Failure('reader_unavailable', UPGRADE) from None


def _request(args, command, pages):
    argv = list(command)
    for option in ('source', 'project', 'input', 'version', 'since', 'until'):
        value = getattr(args, option, None)
        if value is not None:
            argv.append('--' + option + '=' + value)
    if args.with_state:
        argv.append('--with-state')
    batch = getattr(args, 'reader_batch', None)
    if batch is not None:
        code, results = batch.request(argv, pages)
    else:
        script = reader_script(args.client, args.reader)
        code, results = _one_shot(script, argv, pages)
    if not results:
        raise Failure('incomplete_inventory', UPGRADE)
    for result in results:
        _validate(args, command, result, code, pages)
    return results


def _one_shot(script, argv, pages):
    cmd = [sys.executable, '-I', '-B', str(script), *argv]
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=READER_TIMEOUT)
        if pages:
            # 后一页的预检失败可能出现在已输出的正常页之后，只使用错误回执。
            lines = proc.stdout.splitlines()
            results = [json.loads(line) for line in (lines[-1:] if proc.returncode else lines)]
        else:
            results = [json.loads(proc.stdout)]
    except subprocess.TimeoutExpired:
        raise Failure('reader_timeout', '读取超时，请缩小范围或定位到单个原件') from None
    except (ValueError, OSError, RecursionError):
        raise Failure('reader_unavailable', UPGRADE) from None
    return proc.returncode, results


def _validate(args, command, result, code, pages):
    if not isinstance(result, dict) or result.get('client') != args.client:
        raise Failure('unexpected_reader', UPGRADE)
    if code or result.get('error'):
        code = str(result.get('error', '')).split(':', 1)[0]
        if not re.fullmatch('[a-z][a-z0-9_]{0,63}', code):
            code = 'reader_failed'
        hint = {'privacy_precheck_failed': '预检无法确定边界，停止处理。不要绕过 Reader 读取原件',
                'source_changed_during_read': '读取期间来源变化，请重新核对',
                'ambiguous_session': '用 sessions list 查明来源后，指定完整引用或单份原件',
                'dialogue_too_large': '问答超过 8 MiB，请从 --window 1 开始预览，或缩小时间范围',
                'memory_bundle_too_large': '线程材料超过 8 MiB，请限定版本或逐份点读'}
        raise Failure(code, hint.get(code, '读取失败，请用对应 Reader 核对所选来源、参数和覆盖范围'))
    expected = 'memory' if command[0] == 'memory' else 'session'
    if (result.get('object_type') != expected or result.get('action') != command[1]
            or not isinstance(result.get('coverage'), dict) or not isinstance(result.get('items'), list)
            or not isinstance(result.get('warnings'), list) or (not pages and result.get('has_more') is not False)):
        raise Failure('incomplete_reader_result', UPGRADE + '，并缩小所选范围')


def check_session(args, sid, mode=None):
    excluded = set(args.exclude_session)
    if args.client == 'codex':
        excluded.add(os.environ.get('CODEX_THREAD_ID', ''))
    if sid and any(sid == value or (value.startswith(args.client + ':') and value.split(':')[-1] == sid)
                   for value in excluded):
        raise Failure('excluded_session', '该线程属于维护或排除范围，未提供候选')
    if mode in ('disabled', 'polluted'):
        raise Failure('memory_ineligible', '该线程已禁用记忆或被标记为受污染，跳过提取')


def warning_codes(report):
    return sorted({w.partition(':')[0] for w in report['warnings'] if isinstance(w, str)})


def revision(args, value):
    """比对上轮来源，不在盘上保留处理状态。"""
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    current = hashlib.sha256(data).hexdigest()[:16]
    if args.revision is not None and args.revision != current:
        raise Failure('source_changed', '材料或分段条件已变，请重新预览')
    return current


def dialogue(args):
    check_session(args, args.session.split(':')[-1])
    cmd = ['sessions', 'read', '--session=' + args.session, '--view', args.context, '--complete']
    if args.window is not None:
        cmd.extend(['--window', str(args.window)])
    if args.session_root:
        cmd.append('--root=' + args.session_root)
    report = read(args, *cmd)
    session = report.get('session')
    coverage = report['coverage']
    if (not isinstance(session, dict) or not session.get('session_id')
            or not coverage.get('single_pass') or coverage.get('view') != args.context
            or coverage.get('checked_sessions') != 1
            or coverage.get('tools_included') is not (args.context == 'evidence')):
        raise Failure('invalid_dialogue', UPGRADE)
    if args.window is not None:
        window = coverage.get('window')
        if (not isinstance(window, dict) or window.get('number') != args.window or
                not re.fullmatch('[0-9a-f]{64}', str(window.get('digest', '')))):
            raise Failure('invalid_window', UPGRADE)
    check_session(args, session['session_id'], session.get('memory_mode'))
    for row in report['items']:
        pair = (row.get('role'), row.get('kind'))
        receipt = (args.context == 'evidence' and pair == ('tool', 'tool_result')
                   and row.get('receipt') in ('tests', 'result', 'status') and row.get('excerpt') is True)
        if (row.get('session_ref') != session.get('session_ref') or row.get('session_id') != session['session_id']
                or (pair not in (('user', 'message'), ('user', 'user_command'), ('assistant', 'message')) and not receipt)
                or not isinstance(row.get('text'), str) or row.get('truncated') is not False
                or not row.get('record_ref') or not row.get('source_ref')):
            raise Failure('invalid_dialogue', '角色、记录范围或会话身份不完整，请核对原件')
        if getattr(args, 'stream_input', False):
            # 标准输入的临时文件名不属于来源身份。预览与执行需能校验同一份输入。
            row['source_ref'] = 'stdin#' + row['record_ref']
    return report


def reference(row):
    keep = ('backend', 'version', 'field', 'source_ref', 'path', 'project', 'thread_id', 'role',
            'native_session', 'source_updated_at', 'generated_at', 'selected_for_phase2',
            'same_as_selected_revision', 'source_advanced', 'memory_mode', 'comparison')
    return {k: row[k] for k in keep if row.get(k) is not None}


def documents(args, report):
    # 仅合并 Reader 已核对一致的同版摘要。跨版、独有字段和不一致的材料留给 P2。
    merged = {}
    docs = []
    for row in report['items']:
        sid = row.get('thread_id') or (row.get('native_session') or {}).get('id')
        check_session(args, sid, row.get('memory_mode'))
        if args.exclude_session and not sid:
            raise Failure('exclusion_unresolved', '材料无可核对的会话身份，请先缩小来源')
        if args.thread and sid != args.thread:
            raise Failure('source_mismatch', '记忆和指定线程不一致')
        text = row.get('text')
        if text is None:
            continue
        if not isinstance(text, str):
            raise Failure('invalid_memory', UPGRADE)
        if row.get('comparison') == 'matched' and sid and row.get('role') == 'session_summary':
            key = (row.get('version'), sid)
            if key not in merged:
                merged[key] = dict(text=text, sources=[])
                docs.append(merged[key])
            if row.get('backend') == 'sqlite':
                merged[key]['text'] = text
            merged[key]['sources'].append(reference(row))
        else:
            docs.append(dict(text=text, sources=[reference(row)]))
    return docs


def reuse(args, *, review=None):
    selected = args.thread or args.path or args.ref
    if not selected and (args.part or args.revision):
        raise Failure('part_requires_source', '指定 --thread、--path 或 --ref 后才能选择分段')
    if args.thread:
        check_session(args, args.thread)
        cmd = ['memory', 'check', '--thread=' + args.thread, '--include-text', '--limit', '200']
    elif args.path or args.ref:
        if args.path:
            if args.source not in (None, 'file') or args.with_state or args.input:
                raise Failure('path_scope', '--path 只点读记忆文件，不联查数据库或独立材料')
            args.source = 'file'
        cmd = ['memory', 'read', ('--path=' + args.path) if args.path else ('--ref=' + args.ref),
               '--max-chars', str(PAGE_CHARS), '--text-offset', str(((args.part or 1) - 1) * PAGE_CHARS)]
    else:
        cmd = ['memory', 'check', '--summary']
    report = read(args, *cmd)
    coverage = report['coverage']
    result = dict(schema='xmemory/reuse-v1', client=args.client, route='reuse' if selected else 'inventory',
                  coverage=coverage, warnings=warning_codes(report), model_calls=0)
    if not selected:
        return result
    if args.thread:
        if not coverage.get('includes_text'):
            raise Failure('reader_incompatible', UPGRADE)
        check_session(args, args.thread, coverage.get('thread_memory_mode'))
    docs = documents(args, report)
    if args.client == 'codex' and args.path and report['items'] and review:
        role = report['items'][0].get('role')
        if role in ('consolidated', 'index', 'activity', 'raw_extract'):
            # 单页已有完整预检结果。长文必须在切页前检查其他段的维护引用。
            row = report['items'][0]
            if row.get('text_offset') == 0 and row.get('text') and row.get('next_text_offset') is None:
                first, text = dict(row, coverage=coverage), row['text']
            else:
                first, text = file_text(args, args.path)
            if first['role'] != role or first['sha256'] != report['items'][0].get('sha256'):
                raise Failure('source_changed', '文件在预检期间发生变化，请重新读取')
            return review(args, role, first, text)
    result['source_revision'] = revision(args, [
        (row.get('source_ref'), row.get('sha256'), row.get('memory_mode'), row.get('comparison'))
        for row in report['items']])
    part = args.part or 1
    if args.thread:
        count = sum(max(1, (len(d['text']) + PAGE_CHARS - 1) // PAGE_CHARS) for d in docs)
        # 一个线程一般仅几份短正文，一页能放下时一起给 Agent。
        if sum(len(d['text']) for d in docs) <= PAGE_CHARS:
            count = int(bool(docs))
        elif docs:
            pieces = (dict(sources=d['sources'], text=d['text'][i:i + PAGE_CHARS], text_offset=i)
                      for d in docs for i in range(0, max(1, len(d['text'])), PAGE_CHARS))
            docs = [piece for n, piece in enumerate(pieces, 1) if n == part]
    else:
        count = 0
        if docs:
            row = report['items'][0]
            count = max(1, (row['text_chars'] + PAGE_CHARS - 1) // PAGE_CHARS)
            docs[0]['text_offset'] = row['text_offset']
    if part > max(count, 1):
        raise Failure('invalid_part', '超出已有记忆范围', parts=count)
    result.update(parts=count, part=part if count else None, next_part=part + 1 if part < count else None)
    if not count:
        result['route'] = 'no_material'
    if not args.dry_run:
        result['documents'] = docs
    return result
