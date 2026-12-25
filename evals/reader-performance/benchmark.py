"""在临时 home 中比较两个源码目录。先核对完整 JSON，再报告包含进程启动的耗时中位数。"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter


ROOT = Path(__file__).resolve().parents[2]
MARKER = '北港月末复验'


def fixture(base, count):
    source = base / f'events-{count}.jsonl'
    native = base / f'sessions-{count}'
    native.mkdir()
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    with source.open('w', encoding='utf-8') as output, (native/'session_index.jsonl').open('w', encoding='utf-8') as index:
        for group in range(20):
            sid = f'00000000-0000-4000-8000-{group+1:012}'
            print(json.dumps(dict(id=sid, thread_name='Maple', updated_at=start.isoformat())), file=index)
            with (native/f'rollout-{sid}.jsonl').open('w', encoding='utf-8') as stream:
                meta = dict(id=sid, cwd='/demo/maple', timestamp=start.isoformat())
                print(json.dumps(dict(type='session_meta', payload=meta)), file=stream)
                for i in range(group*count//20, (group+1)*count//20):
                    stamp = (start+timedelta(seconds=i)).isoformat()
                    role, kind = ('assistant', 'output_text') if i%2 else ('user', 'input_text')
                    text = f'第{i:05}条，演示项目检查分页、时间和适用范围。只在周一复核本周汇总。'
                    if i == count-1:
                        text += MARKER
                    row = dict(client='codex', session_id=sid, seq=i, id=f'r{i:05}', timestamp=stamp,
                               project='/demo/maple', role=role, kind='message', text=text)
                    print(json.dumps(row, ensure_ascii=False), file=output)
                    message = dict(type='message', role=role, content=[dict(type=kind, text=text)])
                    print(json.dumps(dict(type='response_item', timestamp=stamp, payload=message),
                                     ensure_ascii=False), file=stream)
    return source, native


def measure(paths, rounds, env, command):
    timings = {label: [] for label in paths}
    expected = None
    for turn in range(rounds):
        for label in (reversed(paths) if turn%2 else paths):
            args = [sys.executable, '-I', '-B', paths[label]/command[0], *command[1:]]
            start = perf_counter()
            raw = subprocess.check_output(args, env=env, cwd=env['HOME'], timeout=120)
            timings[label].append((perf_counter()-start)*1000)
            result = json.loads(raw)
            if expected is not None and result != expected:
                raise ValueError('同一输入的输出发生变化，请核查来源、覆盖范围和结果。')
            expected = result
    if command[1] == 'collect':
        if not (expected['dry_run'] and expected['model_calls'] == 0 and expected['planned_calls'] == 20
                and not expected['errors'] and expected['scopes'][0]['tracked'] == 20):
            raise ValueError('预检未覆盖全部 20 个会话')
    elif not (expected['coverage']['scan_complete'] and expected['coverage']['examined_events'] == 6000
              and len(expected['items']) == 1 and MARKER in expected['items'][0]['text']):
        raise ValueError('未完整检索或未命中最后一条消息')
    return {label: round(median(samples), 1) for label, samples in timings.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, help='可选的可信基线源码目录')
    parser.add_argument('--rounds', type=int, default=3)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error('至少运行一轮')
    paths = {'baseline': args.baseline.resolve()} if args.baseline else {}
    paths['current'] = ROOT
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith(('XMEMORY_', 'CODEX_'))}
        env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home/'.codex'))
        data, native = fixture(home, 600)
        collect = ['plugins/xmemory/skills/xmemory/scripts/xmemory.py', 'collect', '--client', 'codex',
                   '--kind', 'sessions', '--dry-run']
        large, files = fixture(home, 6000)
        search = ['plugins/client-readers/skills/read-codex/scripts/read.py', 'sessions', 'search',
                  '--query', MARKER, '--view', 'dialogue']
        for cmd, option, path in [(collect, '--input', data), (collect, '--session-root', native),
                                  (search, '--input', large), (search, '--root', files)]:
            print(cmd[1], option, 'ms', measure(paths, args.rounds, env, [*cmd, option, path]))
        if (home/'.agents').exists() or (home/'.local/share/xmemory').exists():
            raise ValueError('预检或查询写入了记忆或进度')


if __name__ == '__main__':
    main()
