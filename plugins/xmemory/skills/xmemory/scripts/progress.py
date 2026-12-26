"""采集进度和候选保存在共享库之外。单写者，文件替换成功后才推进对应进度。"""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import uuid

from sources import Failure


def private_path(path):
    try:
        value = path.expanduser().resolve()
        library = (Path.home() / '.agents/memory').resolve()
        if value == library or library in value.parents:
            raise Failure('output_scope', '请将采集进度和候选保存在正式记忆目录之外')
        return value
    except (OSError, RuntimeError):
        raise Failure('invalid_output', '请检查私有输出目录') from None


def write_text(path, text):
    """先写同目录临时文件再替换，中断时保留原文件。"""
    if private_path(path) != path:
        raise Failure('invalid_output', '请将进度和候选写入私有目录内的普通文件')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n', dir=path.parent, delete=False) as f:
        try:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            Path(f.name).unlink()
            raise
    try:
        os.replace(f.name, path)
    except OSError:
        Path(f.name).unlink(missing_ok=True)
        raise


def write(path, data):
    write_text(path, json.dumps(data, ensure_ascii=False, separators=(',', ':')) + '\n')


@contextmanager
def directory(path, preview):
    root = private_path(path)
    if preview:
        yield root
        return
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = root / 'collect.lock'
    if lock.is_symlink():
        raise Failure('invalid_output', '锁文件不能是符号链接')
    # 进程退出后由系统释放，不依赖陈旧的 pid 文件。
    with lock.open('a+b') as f:
        try:
            if os.name == 'nt':
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Failure('collection_busy', '同一目录已有采集任务，请稍后再试') from None
        yield root


class Progress:
    """每个来源范围独立保存。调用前留下标记，未知结果必须显式选择重试。"""

    def __init__(self, root, scope, preview, sessions):
        self.root, self.scope, self.preview = root, scope, preview
        self.path = root / 'state' / (scope + '.json')
        self.data = dict(schema='xmemory/progress-v1', scope=scope, done={}, fragments={}, pending={})
        if self.path.parent.is_symlink() or self.path.is_symlink():
            raise Failure('invalid_state', '进度文件及其目录不支持符号链接')
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding='utf-8'))
                if (data['schema'] != self.data['schema'] or data['scope'] != scope
                        or not all(isinstance(data[k], dict) for k in ('done', 'fragments', 'pending'))
                        or not all(isinstance(v, dict) for v in data['fragments'].values())
                        or not isinstance(data.get('maintenance', []), list)
                        or not all(isinstance(v, str) for v in data.get('maintenance', []))):
                    raise ValueError
                from changes import HASH, valid_copy
                for value in data['done'].values():
                    if sessions:
                        if not HASH.fullmatch(value):
                            raise ValueError
                    elif not isinstance(value, list) or not value or not all(map(valid_copy, value)):
                        raise ValueError
                self.data = data
                for key, item in list(data['pending'].items()):
                    # 上次候选已写入、进度尚未更新时，仅补记进度。
                    path = self.root / item['file']
                    if (not path.resolve().is_relative_to(self.root / 'candidates')
                            or path.name != item['batch'] + '.jsonl'
                            or not isinstance(item['tokens'] if sessions else item['done'], dict)):
                        raise ValueError
                    if path.is_file():
                        record = json.loads(path.read_text(encoding='utf-8'))
                        if (record['schema'] != 'xmemory/intake-v1'
                                or (record['scope'], record['id'], record['batch']) != (scope, key, item['batch'])):
                            raise ValueError
                        self.finish(key)
            except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
                raise Failure('invalid_state', '采集进度或中断回执不完整，保留原文件并核查') from None

    def save(self):
        if not self.preview:
            write(self.path, self.data)

    def begin(self, key, tokens=None, done=None):
        if self.preview:
            return
        now = datetime.now(timezone.utc)
        batch = uuid.uuid4().hex
        dest = Path('candidates') / now.date().isoformat() / (batch + '.jsonl')
        path = self.root / dest
        if not path.resolve().is_relative_to(self.root) or path.exists():
            raise Failure('invalid_output', '候选文件已存在或目标目录越界')
        self.data['pending'][key] = dict(batch=batch, file=str(dest), tokens=tokens, done=done,
                                         started_at=now.isoformat())
        self.save()

    def finish(self, key):
        item = self.data['pending'].pop(key)
        if item['tokens']:
            self.data['fragments'].setdefault(key, {}).update(item['tokens'])
        if item['done'] is not None:
            self.data['done'].update(item['done'])
        self.save()

    def emit(self, key, **payload):
        if self.preview:
            return
        item = self.data['pending'][key]
        record = dict(schema='xmemory/intake-v1', scope=self.scope, id=key, batch=item['batch'],
                      collected_at=datetime.now(timezone.utc).isoformat(), **payload)
        write(self.root / item['file'], record)
        self.finish(key)
