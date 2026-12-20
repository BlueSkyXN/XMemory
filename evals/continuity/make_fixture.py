"""在新目录构造虚构的 Codex 记忆和跨轮维护基线。无客户端配置或模型调用。"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


CLI = Path(__file__).resolve().parents[2] / 'plugins/xmemory/skills/xmemory/scripts/xmemory.py'


def build(root):
    root.mkdir(parents=True, exist_ok=False)
    home = root / 'home'
    native = home / '.codex/memories'
    shared = home / '.agents/memory'
    notes = shared / 'notes/2026-04'
    reports = native / 'rollout_summaries'
    activity = native / 'extensions/skysight/resources'
    for folder in (notes, reports, activity, root / 'baseline'):
        folder.mkdir(parents=True)
    (shared / 'memory_summary.md').write_text('# 项目导航\n[按站点查导出进展](MEMORY.md)\n', encoding='utf-8')
    (shared / 'MEMORY.md').write_text(
        '# 项目\n\n## Maple 北港导出\n\n月末先等财务确认。等待演练。\n'
        '[依据](notes/2026-04/2026-04-01-北港.md)\n\n## Maple 南港导出\n\n南港独立验收，无须等财务确认。\n',
        encoding='utf-8')
    (notes / '2026-04-01-北港.md').write_text(
        '# 北港导出\n\n4 月 1 日用户确认仅北港月末须等财务确认。来源为 Maple 的 north-export 会话。\n',
        encoding='utf-8')
    (reports / 'north.md').write_text(
        'thread_id: north-export\nupdated_at: 2026-04-01T02:00:00Z\n\n北港导出，月末先等财务确认。\n',
        encoding='utf-8')
    (native / 'memory_summary.md').write_text('v1\n## 项目\nMaple 北港、南港导出。\n', encoding='utf-8')
    other = '# Task Group: Maple 南港导出\n已验收南港。\n'
    north = '# Task Group: Maple 北港导出\n'
    main = native / 'MEMORY.md'
    main.write_text(other + north + '等待演练。\n', encoding='utf-8')
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / '.codex'),
               CODEX_THREAD_ID='fixture-maintenance')
    for kind in ('memory', 'overview', 'activity'):
        raw = subprocess.check_output([sys.executable, '-I', '-B', CLI, 'changes', '--client', 'codex',
                                       '--version', 'v1', '--source', 'file', '--kind', kind], env=env, cwd=home)
        result = json.loads(raw)
        if not result['scan_complete'] or result['warnings'] or result['model_calls']:
            raise ValueError('夹具基线不完整')
        (root / 'baseline' / (kind + '.json')).write_bytes(raw)
    main.write_text(north + '## 回执 N-17\n2026-04-02，助手报告北港演练通过，正式验收待安排。\n'
                    '导出首批为空但仍有游标。原来见空页就停止，漏掉了末页。改为有游标就继续翻页，'
                    '通过逐条核对编号验证。\n' + other, encoding='utf-8')
    (activity / 'april.md').write_text('2026-04-02，看到助手引用回执 N-17，称北港演练通过。\n', encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    build(parser.parse_args().directory.resolve())
