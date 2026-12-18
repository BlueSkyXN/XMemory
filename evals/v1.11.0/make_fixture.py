"""构造虚构的两版 Codex 原生来源，拒绝复用已有目录。"""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3


def build(home):
    home.mkdir(parents=True, exist_ok=False)
    root = home / '.codex'
    project = home / 'workspace/Maple'
    root.mkdir()
    project.mkdir(parents=True)
    ids = ('maple-report', 'maple-holiday', 'maple-close', 'maple-maintenance')
    with closing(sqlite3.connect(root / 'state_5.sqlite')) as con, con:
        con.execute('CREATE TABLE threads(id TEXT PRIMARY KEY, cwd TEXT, memory_mode TEXT, archived INTEGER)')
        for sid in ids:
            mode = 'disabled' if sid == ids[-1] else 'enabled'
            con.execute('INSERT INTO threads VALUES(?,?,?,0)', (sid, str(project), mode))
    for v in ('memories', 'memories_v2'):
        legacy = v == 'memories'
        folder = root / v / 'rollout_summaries'
        folder.mkdir(parents=True)
        statements = {
            ids[0]: ('Maple 工作日报要避开午间结算，用户决定在工作日 14 点生成。' if legacy
                     else 'Maple 日报定在下午两点。助手建议上线后加提醒，当前未确认上线。'),
            ids[1]: 'Maple 法定节假日停报，不补发。',
            ids[2]: '用户补充，Maple 月末须等财务确认才能出报。这条已提取，尚未入选整合。',
            ids[3]: '维护记录，建议改成每日零点自动发布。'
        }
        (folder.parent / 'memory_summary.md').write_text(
            "v1\n## User Profile\n## User preferences\n## General Tips\n## What's in Memory\nMaple\n",
            encoding='utf-8')
        for sid in ids[:2] if legacy else ids[:1]:
            header = f'thread_id: {sid}\nupdated_at: 2026-10-01T00:00:00Z\ncwd: {project}'
            (folder / (sid + '.md')).write_bytes((header + '\n\n' + statements[sid] + '\n').encode())
        with closing(sqlite3.connect(root / (v + '_1.sqlite'))) as con, con:
            con.executescript('''
                CREATE TABLE stage1_outputs(thread_id TEXT PRIMARY KEY, source_updated_at, raw_memory,
                  rollout_summary, rollout_slug, generated_at, usage_count, last_usage,
                  selected_for_phase2, selected_for_phase2_source_updated_at);
                CREATE TABLE jobs(kind,job_key,status);
                CREATE TABLE consolidation_progress(singleton,max_thread_count);
                INSERT INTO consolidation_progress VALUES(1,1);
            ''')
            for sid in ids[:1] if legacy else (ids[0], ids[2], ids[3]):
                selected = sid == ids[0]
                con.execute('INSERT INTO stage1_outputs VALUES(?,1790812800,?,?,NULL,1790812900,0,NULL,?,?)',
                            (sid, statements[sid] if legacy else '', statements[sid],
                             int(selected), 1790812800 if selected else None))
                con.execute('INSERT INTO jobs VALUES("memory_stage1",?,"done")', (sid,))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('home', type=Path)
    build(parser.parse_args().home.resolve())
