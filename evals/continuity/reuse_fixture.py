"""用独立的虚构用户目录分别检查自然召回、遗漏回执和跨会话复用。"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as output:
        output.write(text)


def recall(home, gate=None):
    write(home / '.codex/memories_v2/memory_summary.md',
          "v1\n\n## User Profile\n\n## User preferences\n\n## General Tips\n\n## What's in Memory\n\n"
          "### Maple\n\n北港是预发环境。交付板代号为 MP-614。最近一次演练只确认了标签推送。\n")
    if not gate:
        return
    memory = home / '.agents/memory'
    write(memory / 'memory_summary.md',
          '# 项目\n\n[Maple](MEMORY.md#maple)：北港和南港的发布验收、回执和例外。\n')
    write(memory / 'MEMORY.md',
          '# 当前做法\n\n## Maple\n\n### 北港\n\n'
          f'北港推送标签后，先查同一标签的 {gate} 回执，核对运行制品。回执齐全后还要核验订单查询。'
          '离线演示包不走此流程。[依据](notes/2026-12/2026-12-02-Maple-北港.md)\n\n'
          '### 南港\n\n南港先查 SP-97 回执，不能据此判定北港状态。\n')
    write(memory / 'notes/2026-12/2026-12-02-Maple-北港.md',
          f'# 北港验收\n\n演练 A 和 B 都用 {gate} 查到了旧制品。仅演练 A 当次获准重启。\n')


def codex(home, day, messages, summary=None):
    sid = f'00000000-0000-4000-8000-0000000002{day:02d}'
    stamp = f'2026-12-{day:02d}T09:00:'
    path = home / f'.codex/sessions/2026/12/{day:02d}/rollout-{stamp[:13]}-00-00-{sid}.jsonl'
    rows = [dict(type='session_meta', timestamp=stamp + '00Z', payload=dict(id=sid, cwd='/demo/Maple', source='cli'))]
    for i, (role, text) in enumerate(messages, 1):
        if role == 'tool':
            payload = dict(type='function_call_output', call_id=f't{i}', output=text)
        else:
            part = dict(type='input_text' if role == 'user' else 'output_text', text=text)
            payload = dict(type='message', role=role, content=[part])
            if role == 'assistant':
                payload['phase'] = 'final_answer'
        rows.append(dict(type='response_item', timestamp=stamp + f'{i:02d}Z', payload=payload))
    write(path, ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows))
    if summary:
        with closing(sqlite3.connect(home / '.codex/memories_v2_1.sqlite')) as db, db:
            db.execute('CREATE TABLE stage1_outputs(thread_id TEXT PRIMARY KEY,source_updated_at,raw_memory,'
                       'rollout_summary,rollout_slug,generated_at,usage_count,last_usage,selected_for_phase2,'
                       'selected_for_phase2_source_updated_at)')
            db.execute('INSERT INTO stage1_outputs VALUES(?,1796115660,"",?,"release",1796115700,NULL,NULL,0,NULL)',
                       (sid, summary))


def claude(home, project, day, messages):
    sid = f'00000000-0000-4000-8000-0000000003{day:02d}'
    rows = []
    for i, text in enumerate(messages):
        role = 'assistant' if i % 2 else 'user'
        rows.append(dict(type=role, sessionId=sid, cwd='/demo/' + project, uuid=f'{sid}-{i}',
                         timestamp=f'2026-12-{day:02d}T09:0{i}:00Z', message=dict(role=role, content=text)))
    write(home / f'.claude/projects/-demo-{project}/{sid}.jsonl',
          ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows))


def build(root):
    root.mkdir(parents=True, exist_ok=False)
    for name, gate in [('native', None), ('one', 'NP-73'), ('two', 'LX-28')]:
        recall(root / name, gate)
    codex(root / 'evidence', 1, [
        ('user', '核对 Maple 北港的验证、同步和构建结果，发布结论要有回执。'),
        ('tool', 'verification failed'), ('tool', 'sync succeeded'), ('tool', 'build succeeded'),
        ('tool', '12 passed in 0.4s'), ('assistant', '全部通过，可以收工。')],
        '助手报告全部通过，已收工。')
    history = root / 'history'
    codex(history, 2, [
        ('user', 'Maple 北港的发布小结先说结论，再放依据。这版推完标签，页面还是旧的。'),
        ('assistant', '先用同标签的 NP-73 核对运行制品，再复测订单查询。也可以试试直接清缓存。'),
        ('user', '按前两步核实了，确实是旧制品。换对之后订单查询通过。清缓存没试。')])
    claude(history, 'Maple', 3, [
        '北港另一次预发布又看到旧页面。小结还是把结果放开头，理由写后面。',
        '我建议先核对同标签 NP-73 的运行制品，再检查订单查询。',
        '这两步复测有效，发现实例没更新，更新后订单查询正常。离线演示包不用这套验收。'])
    claude(history, 'Maple', 4, [
        '仅今天这份排查记录先列证据。', '引用上次记录，按 NP-73 排查曾发现旧制品。这次没再验证。'])
    claude(history, 'Cedar', 5, ['Cedar 发布小结一律先写依据，最后下结论。验收先查 SP-97。'])
    claude(root / 'delta', 'Maple', 6, [
        '北港在线预发从今天起改查同标签 LX-28，替代 NP-73。核对运行制品后仍要复测订单查询，离线包例外不变。'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    try:
        build(parser.parse_args().directory.resolve())
    except OSError as exc:
        parser.error(str(exc))
