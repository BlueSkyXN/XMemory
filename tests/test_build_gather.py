"""用隔离的客户端原件检查 build 采集范围、归属和增量状态。"""
from argparse import Namespace
from contextlib import closing
from datetime import datetime, timezone
import json
import os
import runpy
import sqlite3
import sys
import unittest
from unittest import mock

from tests import test_build as fixtures


class GatherTests(fixtures.BuildFixture):

    def codex(self, sid, texts, *, day=1, segment='', **metadata):
        folder = self.home / '.codex/sessions/2026/12/01'
        folder.mkdir(parents=True, exist_ok=True)
        name = 'rollout-2026-12-%02dT09-00-00-%s%s.jsonl' % (day, sid, '_' + segment if segment else '')
        stamp = '2026-12-%02dT09:00:00Z' % day
        rows = [dict(type='session_meta', timestamp=stamp, payload=dict(id=sid, cwd=fixtures.CEDAR, **metadata))]
        for i, text in enumerate(texts):
            payload = dict(type='message', role='assistant' if i % 2 else 'user',
                           content=[dict(type='output_text' if i % 2 else 'input_text', text=text)])
            if i % 2:
                payload['phase'] = 'final_answer'
            rows.append(dict(type='response_item', timestamp=stamp, payload=payload))
        (folder / name).write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')

    def test_indexed_codex_segments_share_one_thread_but_keep_both_turns(self):
        sid = '00000000-0000-4000-8000-000000000021'
        first, last = sid[:-1] + '2', sid[:-1] + '3'
        self.codex(sid, ['周末只存档。', '好的。'], segment=first)
        self.codex(sid, ['工作日另发周报。', '好的。'], day=2, segment=last)
        current = next(self.home.rglob('*_' + last + '.jsonl'))
        with closing(sqlite3.connect(self.home / '.codex/state_5.sqlite')) as db, db:
            db.execute('CREATE TABLE threads(id TEXT PRIMARY KEY,cwd,title,rollout_path,updated_at_ms,memory_mode,archived,source)')
            db.execute('INSERT INTO threads VALUES(?,?,?,?,1796198400000,"enabled",0,"cli")',
                       (sid, fixtures.CEDAR, '周报', str(current)))
        self.build('--no-model', '--project', 'cedar', client='codex')
        entry, = self.manifest()['sessions'].values()
        self.assertEqual(entry['segments'], 2)
        self.assertEqual([r['text'] for r in self.rows(sid, 'codex')], ['周末只存档。', '好的。', '工作日另发周报。', '好的。'])
        self.assertEqual(self.build('--no-model', '--project', 'cedar', client='codex')['gathered']['codex']['unchanged'], 1)

    def test_codex_native_project_must_be_linked_and_eligible(self):
        sid = '00000000-0000-4000-8000-000000000031'
        unknown, helper = sid[:-1] + '2', sid[:-1] + '3'
        self.codex(sid, ['周末只存档。', '好的。'])
        self.codex(helper, ['读取周末配置。', '完成。'], thread_source='guardian_review')
        with closing(sqlite3.connect(self.home / '.codex/memories_1.sqlite')) as db, db:
            db.execute('CREATE TABLE stage1_outputs(thread_id TEXT PRIMARY KEY,source_updated_at,raw_memory,rollout_summary,rollout_slug,'
                       'generated_at,usage_count,last_usage,selected_for_phase2,selected_for_phase2_source_updated_at)')
            for item in (sid, unknown, helper):
                db.execute('INSERT INTO stage1_outputs VALUES(?,1796115600,"原始材料","周末只存档。","demo",1796115700,NULL,NULL,0,NULL)',
                           (item,))
        self.build('--no-model', '--project', 'cedar', client='codex')
        entry, = self.manifest()['natives'].values()
        self.assertEqual((entry['session_id'], entry['project'], entry['has_summary']), (sid, 'cedar', True))

    def test_filter_before_gather_including_worktrees_and_conflicting_copies(self):
        tree = self.dir / 'branch'
        tree.mkdir()
        (tree / '.git').write_text('gitdir: ' + str(self.dir / 'cedar/.git/worktrees/branch'), encoding='utf-8')
        self.claude('a', ['主仓库按日归档。', '好。'])
        self.claude('b', ['分支用同一套规则。', '好。'], project=str(tree))
        self.claude('c', ['另一个项目的决定。', '好。'], project=fixtures.BIRCH)
        self.claude('d', ['排除这条会话。', '好。'])
        self.claude('e', ['这个编号跨两个项目。', '好。'])
        self.claude('e', ['不能把这份内容混进去。', '好。'], project=fixtures.BIRCH)
        self.fact('rule', '只属于雪松。', origin='a')
        self.fact('other', '只属于白桦。', project=fixtures.BIRCH, origin='c')
        self.build('--no-model', '--project', 'CEDAR', '--exclude-session', 'd')
        manifest = self.manifest()
        self.assertEqual(set(manifest['sessions']), {'claude:a', 'claude:b'})
        self.assertEqual([e['project'] for e in manifest['natives'].values()], ['cedar'])

    def test_window_rebuilds_when_widened_and_preserves_complete_source_when_narrowed(self):
        self.claude('a', ['过去的约定先放下。', '好。', '周末不发。', '已记录。', '明年恢复。', '待确认。'])
        bounds = ('--since', '2026-12-01T17:02:00+08:00', '--until', '2026-12-01T09:04:00Z')
        self.build('--no-model', *bounds)
        self.assertEqual([r['text'] for r in self.rows('a')], ['周末不发。', '已记录。'])
        first = self.manifest()['sessions']['claude:a']
        self.assertEqual(first['dropped']['outside_window'], 4)
        self.assertTrue(first['window'])
        self.assertEqual(self.build('--no-model', *bounds)['gathered']['claude']['unchanged'], 1)
        self.build('--no-model')
        self.assertEqual(len(self.rows('a')), 6)
        self.assertIsNone(self.manifest()['sessions']['claude:a']['window'])
        report = self.build('--no-model', *bounds)['gathered']['claude']
        self.assertEqual(report['unchanged'], 0)
        self.assertEqual(len(self.rows('a')), 6)

    def test_long_words_short_decisions_and_pasted_content(self):
        words = '前因' * 3500 + '中间的关键决定' + '后果' * 3500
        self.claude('a', [words, '收到。'])
        self.claude('b', ['不发。', '明白。'])
        self.claude('c', ['<userRequest>保留蓝色。</userRequest>', '收到。'])
        self.claude('d', ['> 助手：今天可以发布。', '这是转述。'])
        self.build('--no-model')
        self.assertEqual(self.rows('a')[0]['text'], words)
        self.assertEqual(self.rows('b')[0]['text'], '不发。')
        self.assertNotIn('pasted', self.rows('c')[0].get('flags', []))
        self.assertIn('pasted', self.rows('d')[0]['flags'])

    def test_only_repeated_complete_turns_in_the_same_project_qualify(self):
        pair = ['先查一下日报的现状。', '当前每天下午发送。']
        self.claude('a', pair + ['之后每周只发一次。', '收到。'])
        self.claude('b', pair + ['保持不变。', '明白。'], start=10)
        self.claude('c', pair + ['之后每周只发一次。', '收到。', '先试行。', '明白。'],
                    project=fixtures.BIRCH, start=20)
        self.build('--no-model')
        self.assertEqual([len(self.rows(s)) for s in 'abc'], [4, 4, 6])
        # 先出现的会话追加内容时，不能把旧开头归给较晚出现的会话。
        self.claude('a', pair + ['保持不变。', '明白。', '再看一周。', '好。'])
        self.build('--no-model')
        self.assertEqual(len(self.rows('a')), 6)

    def test_fork_confirmation_keeps_the_question_and_respects_exclusions(self):
        shared = ['检查日报。', '尚未发送。', '如何处理？', '确认以后改为自动投递吗？']
        self.claude('parent', shared)
        self.build('--no-model')
        self.claude('fork', shared + ['确认。', '已设置自动发送。'], start=10)
        report = self.build('--no-model')['gathered']['claude']
        self.assertEqual((report['unchanged'], report['inherited']), (1, 3))
        self.assertEqual([r['text'] for r in self.rows('fork')], [shared[-1], '确认。', '已设置自动发送。'])
        self.assertTrue(all(r['parent_session_id'] == 'parent' for r in self.rows('fork')))
        self.assertEqual(self.build('--no-model')['gathered']['claude']['unchanged'], 2)
        self.assertEqual(self.build('--stage', 'p2', '--exclude-session', 'parent')['calls'], {})

    def test_fork_confirmation_does_not_fill_context_from_outside_the_window(self):
        sid = '00000000-0000-4000-8000-000000000011'
        branch = sid[:-1] + '2'
        shared = ['检查日报。', '要启用自动投递吗？']
        # 父线程原件缺失，分叉中仍带有窗口外的旧问答。
        self.codex(branch, shared + ['确认。', '已处理。'], day=2, thread_source='fork', parent_thread_id=sid)
        path = next(self.home.rglob('*' + branch + '.jsonl'))
        lines = path.read_text(encoding='utf-8').splitlines(keepends=True)
        path.write_text(''.join([r.replace('12-02', '12-01') for r in lines[:3]] + lines[3:]), encoding='utf-8')
        self.build('--no-model', '--since', '2026-12-02', client='codex')
        self.assertEqual([r['text'] for r in self.rows(branch, 'codex')], ['确认。', '已处理。'])
        self.assertEqual(self.build('--stage', 'p2', '--exclude-session', sid, client='codex')['calls'], {})

    def test_same_named_workspaces_recheck_legacy_forks_without_joining_them(self):
        shared = ['检查日报。', '尚未发送。', '如何处理？', '要改为自动投递吗？']
        self.claude('a', shared, project='/demo/one/cedar')
        self.claude('b', shared + ['先别发。', '收到。'], project='/demo/two/cedar', start=10)
        first = self.build('--no-model', '--project', 'cedar')['gathered']['claude']
        self.assertEqual(first['inherited'], 0)
        self.assertEqual(first['gaps']['project_name_collision'], 1)
        self.assertEqual(len(self.rows('b')), 6)
        # 旧版误判后仍保存按原件计算的指纹。模拟该清单，再用未变化的原件恢复。
        manifest = self.manifest()
        manifest['sessions']['claude:b'].update(parent='a', branch='fork')
        cached = self.library / manifest['sessions']['claude:b']['file']
        cached.write_text(''.join(cached.read_text(encoding='utf-8').splitlines(keepends=True)[4:]), encoding='utf-8')
        (self.library / 'sources/manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        report = self.build('--no-model', '--project', 'cedar')['gathered']['claude']
        self.assertEqual((report['unchanged'], report['inherited']), (1, 0))
        self.assertEqual(report['gaps']['project_name_collision'], 1)
        self.assertNotIn('/demo/', str(report))
        self.assertIsNone(self.manifest()['sessions']['claude:b']['parent'])
        self.assertEqual([r['text'] for r in self.rows('b')], shared + ['先别发。', '收到。'])
        self.assertEqual(self.build('--no-model')['gathered']['claude']['unchanged'], 2)

    def test_same_project_name_in_different_clients_checks_only_selected_roots(self):
        sid = '00000000-0000-4000-8000-000000000034'
        self.codex(sid, ['每周提交红表。'])
        self.claude('other', ['每周提交蓝表。'], project='/other/cedar')
        args = ('--client', 'codex', '--no-model', '--project', 'cedar')
        for run in (False, True):
            both = self.build(*args, run=run)['gathered']
            for report in both.values():
                self.assertEqual(report['gaps'].get('project_name_collision'), 1)
                self.assertNotIn('/other/', str(report))
        self.claude('same', ['这份表先核对。'])
        same = self.build(*args, '--exclude-session', 'other')['gathered']
        for report in same.values():
            self.assertNotIn('project_name_collision', report['gaps'])

    def test_selected_offline_session_participates_in_cross_client_name_warning(self):
        self.claude('offline', ['交付物先列风险。'], project='/other/cedar')
        self.build('--no-model')
        original = next(self.home.rglob('offline.jsonl'))
        original.rename(original.with_suffix('.offline'))
        self.codex('00000000-0000-4000-8000-000000000036', ['交付物先列结论。'], day=2)
        args = ('--client', 'codex', '--project', 'cedar', '--sessions-only')
        before = self.manifest()
        for limit in (('--exclude-session', 'offline'), ('--since', '2026-12-02')):
            reports = self.build(*args, *limit, run=False)['gathered']
            for report in reports.values():
                self.assertNotIn('project_name_collision', report['gaps'])
        for run in (False, True):
            reports = self.build(*args, run=run)['gathered']
            for report in reports.values():
                self.assertEqual(report['gaps'].get('project_name_collision'), 1)
                self.assertNotIn('/other/', str(report))
            if not run:
                self.assertEqual(self.manifest(), before)
        prompt, = [text for stage, text, _ in fixtures.Model.calls if stage == 'distill']
        self.assertIn('先列风险', prompt)
        self.assertIn('先列结论', prompt)

    def test_git_subdirectory_and_worktree_share_a_fork_origin(self):
        root, tree = self.dir / 'cedar', self.dir / 'feature'
        (root / '.git/worktrees/feature').mkdir(parents=True)
        (root / 'docs').mkdir()
        tree.mkdir()
        (tree / '.git').write_text('gitdir: ' + str(root / '.git/worktrees/feature'), encoding='utf-8')
        shared = ['检查日报。', '尚未发送。', '如何处理？', '要改为自动投递吗？']
        self.claude('main', shared, project=str(root / 'docs'))
        self.claude('fork', shared + ['先别发。', '收到。'], project=str(tree), start=10)
        report = self.build('--no-model', '--project', 'cedar')['gathered']['claude']
        self.assertNotIn('project_name_collision', report['gaps'])
        self.assertEqual([r['text'] for r in self.rows('fork')], [shared[-1], '先别发。', '收到。'])

    def test_codex_parent_metadata_and_subagent_are_distinct(self):
        sid = '00000000-0000-4000-8000-000000000011'
        branch, helper = sid[:-1] + '2', sid[:-1] + '3'
        self.codex(sid, ['周五不发日报。', '已记录。'])
        self.codex(branch, ['周五不发日报。', '已记录。', '节日前照发。', '可以。'], day=2,
                   thread_source='fork', parent_thread_id=sid)
        self.codex(helper, ['子任务检查日志。', '完成。'], day=2, thread_source='subagent')
        report = self.build('--no-model', client='codex')['gathered']['codex']
        self.assertEqual(report['subagents'], 1)
        entries = self.manifest()['sessions']
        self.assertEqual(set(entries), {'codex:' + sid, 'codex:' + branch})
        self.assertEqual(entries['codex:' + branch]['parent'], sid)
        self.assertEqual([r['text'] for r in self.rows(branch, 'codex')], ['节日前照发。', '可以。'])

    def test_native_file_continuation_keeps_middle_and_tail(self):
        text = '甲' * 55000 + '中间条件' + '乙' * 55000 + '末尾例外。'
        self.fact('rule', text)
        self.build('--no-model')
        entry, = self.manifest()['natives'].values()
        rows = [json.loads(line) for line in (self.library / entry['file']).read_text(encoding='utf-8').splitlines()]
        self.assertGreater(len(rows), 1)
        self.assertIn(text, ''.join(row['text'] for row in rows))
        self.assertEqual(sum(len(row['text']) for row in rows), entry['chars'])

    def test_native_pipeline_origin_is_excluded_even_if_window_hides_the_marker(self):
        self.claude('loop', ['[xmemory-pipeline] 提取材料', '结果。', '还需核对来源。', '已完成。'])
        self.fact('loop', '流水线生成的记忆。', origin='loop')
        self.build('--no-model', '--since', '2026-12-01T09:02:00Z')
        self.assertEqual(self.manifest()['sessions']['claude:loop']['skip'], 'pipeline')
        self.assertFalse(self.manifest()['natives'])

    def test_unknown_time_is_a_gap_and_not_a_reason_to_drop_the_next_turn(self):
        self.claude('a', ['时间不明的旧指示。', '收到。', '新规则按月结算。', '好的。'])
        path = next(self.home.rglob('a.jsonl'))
        path.write_text(path.read_text(encoding='utf-8').replace('2026-12-01T09:00:00Z', 'unknown'),
                        encoding='utf-8')
        report = self.build('--no-model', '--since', '2026-12-01')['gathered']['claude']
        self.assertEqual(report['gaps']['time_unknown'], 1)
        self.assertNotIn('时间不明', str(self.rows('a')))
        self.assertIn('新规则按月结算', str(self.rows('a')))

    def test_duplicate_native_extract_and_summary_count_once_per_version(self):
        sid = '00000000-0000-4000-8000-000000000051'
        self.codex(sid, ['确认本周例外。', '收到。'])
        for database, text in (('memories_1', '原始材料'), ('memories_v2_1', '第二版说明')):
            with closing(sqlite3.connect(self.home / ('.codex/' + database + '.sqlite'))) as db, db:
                db.execute('CREATE TABLE stage1_outputs(thread_id TEXT PRIMARY KEY,source_updated_at,raw_memory,rollout_summary,rollout_slug,'
                           'generated_at,usage_count,last_usage,selected_for_phase2,selected_for_phase2_source_updated_at)')
                db.execute('INSERT INTO stage1_outputs VALUES(?,1796115600,?,?,"demo",1796115700,NULL,NULL,0,NULL)', (sid, text, text))
        self.build('--no-model', client='codex')
        entry, = self.manifest()['natives'].values()
        rows = [json.loads(line) for line in (self.library / entry['file']).read_text(encoding='utf-8').splitlines()]
        self.assertEqual(sorted((r['version'], r['text'], r['kind']) for r in rows),
                         [('v1', '原始材料', 'session_summary'), ('v2', '第二版说明', 'session_summary')])

    def test_decision_just_before_cutoff_survives_without_later_answer(self):
        self.claude('a', ['撤回。', '这句回答在范围外。'])
        self.build('--no-model', '--until', '2026-12-01T09:01:00Z')
        self.assertEqual([r['text'] for r in self.rows('a')], ['撤回。'])

    def test_native_mixed_window_rejects_unselected_version(self):
        sid = '00000000-0000-4000-8000-000000000061'
        self.codex(sid, ['确认本周例外。', '收到。'])
        for name, when in (('memories_1', 1796115600), ('memories_v2_1', 1796288400)):
            with closing(sqlite3.connect(self.home / ('.codex/' + name + '.sqlite'))) as db, db:
                db.execute('CREATE TABLE stage1_outputs(thread_id TEXT PRIMARY KEY,source_updated_at,raw_memory,rollout_summary,rollout_slug,'
                           'generated_at,usage_count,last_usage,selected_for_phase2,selected_for_phase2_source_updated_at)')
                db.execute('INSERT INTO stage1_outputs VALUES(?,?,"","说明","demo",?,NULL,NULL,0,NULL)', (sid, when, when))
        report = self.build('--no-model', '--until', '2026-12-02', client='codex')['gathered']['codex']
        self.assertEqual(report['gaps']['mixed_native_window'], 1)
        self.assertFalse(self.manifest()['natives'])
        self.build('--no-model', client='codex')
        entry, = self.manifest()['natives'].values()
        self.assertEqual(entry['coverage_until'], datetime.fromtimestamp(1796115600, timezone.utc).isoformat())

    def test_relocated_copy_does_not_multiply_users_repeated_words(self):
        words = ['每周五照常发送。', '知道了。', '每周五照常发送。', '知道了。']
        self.claude('a', words)
        original = next(self.home.rglob('a.jsonl'))
        moved = original.parent.parent / 'archive' / 'a.jsonl'
        moved.parent.mkdir()
        moved.write_bytes(original.read_bytes())
        self.build('--no-model')
        self.assertEqual([r['text'] for r in self.rows('a')], words)

    def test_early_receipt_survives_and_legacy_truncation_is_rechecked_once(self):
        case = self.dir / 'sample'
        runpy.run_path(str(fixtures.ROOT / 'evals/continuity/reuse_fixture.py'))['build'](case)
        (case / 'evidence/.codex').rename(self.home / '.codex')
        self.build('--no-model', '--sessions-only', client='codex')
        manifest = self.manifest()
        entry, = manifest['sessions'].values()
        rows = self.rows(entry['session_id'], 'codex')
        tools = [r for r in rows if r['role'] == 'tool']
        self.assertEqual([r['text'] for r in tools],
                         ['verification failed', 'sync succeeded', 'build succeeded', '12 passed in 0.4s'])
        self.assertEqual(len({r['source_ref'] for r in tools}), 4)
        # 旧清单的原件指纹仍匹配，正文只有最后三条回执。
        file = self.library / entry['file']
        original = file.read_bytes()
        entry['dropped']['receipt'] = 1
        lines = original.splitlines(keepends=True)
        file.write_bytes(b''.join(lines[:1] + lines[2:]))
        (self.library / 'sources/manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        before = file.read_bytes()
        args = ('--sessions-only', '--stage', 'p1', '--stage', 'p2')
        self.assertEqual(self.build(*args, client='codex', run=False)['gathered']['codex']['unchanged'], 0)
        self.assertEqual(file.read_bytes(), before)
        self.build(*args, client='codex')
        self.assertEqual(file.read_bytes(), original)
        prompt, = [body for stage, body, _ in fixtures.Model.calls if stage == 'distill']
        self.assertIn('[回执] verification failed', prompt)
        self.assertIn('[助手报告] 全部通过，可以收工。', prompt)
        again = self.build(*args, client='codex')
        self.assertEqual((again['gathered']['codex']['unchanged'], again['calls']), (1, {}))

    def test_receipt_budget_keeps_complete_ends_and_marks_the_gap(self):
        codex = runpy.run_path(str(fixtures.ROOT / 'evals/continuity/reuse_fixture.py'))['codex']
        results = ['Process exited with code %d' % i for i in range(1, 41)]
        codex(self.home, 1, [('user', '核对所有回执。'), *(('tool', text) for text in results),
                             ('user', '另查同步情况。'), ('tool', 'sync succeeded')])
        args = ('--sessions-only', '--stage', 'p1', '--stage', 'p2')
        self.build(*args, client='codex')
        entry, = self.manifest()['sessions'].values()
        saved = [r['text'] for r in self.rows(entry['session_id'], 'codex') if r['role'] == 'tool']
        self.assertEqual(saved.pop(), 'sync succeeded')
        self.assertLessEqual(sum(map(len, saved)), 900)
        dropped = entry['dropped']['receipt']
        self.assertGreater(dropped, 0)
        self.assertEqual(saved, results[:1] + results[1 + dropped:])
        prompt, = [body for stage, body, _ in fixtures.Model.calls if stage == 'distill']
        self.assertIn('部分回执已省略', prompt)
        again = self.build(*args, client='codex')
        self.assertEqual((again['gathered']['codex']['unchanged'], again['calls']), (1, {}))

    def test_receipt_after_final_message_extends_cached_session_window(self):
        self.claude('a', ['核对日报检查结果。', ('正在核对。', True)])
        path = next(self.home.rglob('a.jsonl'))
        row = dict(type='user', sessionId='a', uuid='receipt', cwd=fixtures.CEDAR, timestamp='2026-12-01T17:03:00+08:00',
                   message=dict(role='user', content=[dict(type='tool_result', tool_use_id='t1', content='2 passed in 0.1s')]))
        with path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(row) + '\n')
        self.build('--no-model')
        self.assertEqual([r['role'] for r in self.rows('a')], ['user', 'tool', 'assistant'])
        entry = self.manifest()['sessions']['claude:a']
        self.assertEqual(entry['ended'], row['timestamp'])
        # 已有清单可能沿用旧的排版顺序计算结束时间，必须按各行重新核实。
        manifest = self.manifest()
        entry = manifest['sessions']['claude:a']
        entry['ended'] = '2026-12-01T09:01:00Z'
        entry.pop('time_bounds', None)
        (self.library / 'sources/manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        report = self.build('--no-model', '--until', '2026-12-01T09:02:00Z')['gathered']['claude']
        self.assertEqual(report['unchanged'], 0)
        self.assertEqual(report['skipped']['window_conflict'], 1)
        self.assertEqual(len(self.rows('a')), 3)
        self.assertEqual(self.build('--stage', 'p2', '--until', '2026-12-01T09:02:00Z')['calls'], {})

    def test_explicitly_excluded_ancestor_blocks_nested_forks_and_native_memory(self):
        parent = '00000000-0000-4000-8000-000000000071'
        fork, child = parent[:-1] + '2', parent[:-1] + '3'
        shared = ['仅限父线程的决定。', '已记录。']
        # 父原件不在本轮清单，分叉仍保留它的正文。
        self.codex(fork, shared + ['这条属于分叉。', '收到。'], day=2, parent_thread_id=parent, thread_source='fork')
        self.codex(child, shared + ['这是分叉的分叉。', '收到。'], day=3, parent_thread_id=fork, thread_source='fork')
        with closing(sqlite3.connect(self.home / '.codex/memories_1.sqlite')) as db, db:
            db.execute('CREATE TABLE stage1_outputs(thread_id TEXT PRIMARY KEY,source_updated_at,raw_memory,rollout_summary,rollout_slug,'
                       'generated_at,usage_count,last_usage,selected_for_phase2,selected_for_phase2_source_updated_at)')
            db.execute('INSERT INTO stage1_outputs VALUES(?,1796288400,"","祖先会话的决定。","demo",1796288500,NULL,NULL,0,NULL)', (child,))
        report = self.build('--no-model', '--exclude-session', 'codex:jsonl:' + parent, client='codex')['gathered']['codex']
        self.assertFalse(self.manifest()['sessions'])
        self.assertFalse(self.manifest()['natives'])
        self.assertEqual(report['excluded'], 3)
        self.assertFalse(list(self.library.rglob('*.jsonl')))
        self.build('--no-model', client='codex')
        self.assertTrue(self.manifest()['sessions'])
        self.assertEqual(self.build('--stage', 'p2', '--exclude-session', parent, client='codex')['calls'], {})

    def test_native_eligibility_is_persistent_until_explicitly_enabled(self):
        sid = '00000000-0000-4000-8000-000000000081'
        self.codex(sid, ['保留这条测试用会话。', '已记录。'])
        path = next(self.home.rglob('*' + sid + '.jsonl'))
        state = self.home / '.codex/state_5.sqlite'
        with closing(sqlite3.connect(state)) as db, db:
            db.execute('CREATE TABLE threads(id TEXT PRIMARY KEY,cwd,title,rollout_path,updated_at_ms,memory_mode,archived,source)')
            db.execute('INSERT INTO threads VALUES(?,?,?,?,1796198400000,"enabled",0,"cli")',
                       (sid, fixtures.CEDAR, '测试会话', str(path)))
        with closing(sqlite3.connect(self.home / '.codex/memories_1.sqlite')) as db, db:
            db.execute('CREATE TABLE stage1_outputs(thread_id TEXT PRIMARY KEY,source_updated_at,raw_memory,rollout_summary,rollout_slug,'
                       'generated_at,usage_count,last_usage,selected_for_phase2,selected_for_phase2_source_updated_at)')
            db.execute('INSERT INTO stage1_outputs VALUES(?,1796115600,"","测试摘要","demo",1796115700,NULL,NULL,0,NULL)', (sid,))
        self.build('--no-model', client='codex')
        self.assertEqual(len(self.manifest()['natives']), 1)
        for mode, expected in [('disabled', 'disabled'), (None, 'disabled'), ('polluted', 'polluted'), ('enabled', None)]:
            with closing(sqlite3.connect(state)) as db, db:
                db.execute('UPDATE threads SET memory_mode=?', (mode,))
            self.build('--no-model', client='codex')
            self.assertEqual(self.manifest().get('ineligible', {}).get('codex:' + sid), expected)
            if expected:
                self.assertEqual(self.build('--stage', 'p2', client='codex')['calls'], {})
        self.assertTrue(self.build('--stage', 'p2', client='codex')['calls'])
        self.build('--no-model', '--exclude-session', sid, client='codex')
        self.assertFalse(self.manifest().get('ineligible'))

    def test_cross_day_window_reports_conflict_without_overwriting_previous_turns(self):
        self.claude('a', ['第一天的选择。', '收到。', '第二天的更正。', '好的。'])
        path = next(self.home.rglob('a.jsonl'))
        lines = path.read_text(encoding='utf-8').splitlines(keepends=True)
        path.write_text(''.join(lines[:2] + [r.replace('2026-12-01', '2026-12-02') for r in lines[2:]]), encoding='utf-8')
        os.utime(path, (1796288400, 1796288400))
        self.build('--no-model', '--since', '2026-12-01', '--until', '2026-12-02')
        before = self.rows('a')
        self.assertEqual([r['text'] for r in before], ['第一天的选择。', '收到。'])
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(sys, 'path', [str(fixtures.SCRIPTS), *sys.path]):
            import gather
            from library import Library
            args = Namespace(clients=['claude'], since='2026-12-02', until='2026-12-03', project=None, exclude_session=[])
            report = gather.run(args, Library(self.library), False)['claude']
        self.assertEqual(report['errors'], {'window_conflict': 1})
        self.assertEqual(self.rows('a'), before)
        self.build('--no-model')
        self.assertEqual(len(self.rows('a')), 4)

    def test_native_summary_file_mtime_is_not_verified_coverage(self):
        sid = '00000000-0000-4000-8000-000000000091'
        folder = self.home / '.codex/memories/rollout_summaries'
        folder.mkdir(parents=True)
        (folder / 'summary.md').write_text('thread_id: ' + sid + '\ncwd: /demo/cedar\n\n内容。\n', encoding='utf-8')
        self.build('--no-model', client='codex')
        entry, = self.manifest()['natives'].values()
        self.assertIsNone(entry['coverage_until'])
