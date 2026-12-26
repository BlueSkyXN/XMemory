"""P2 复用旧摘要、保留更正、追溯依据和中断续跑。"""
from contextlib import closing
import json
import os
import re
import sqlite3
import sys
from unittest import mock

from tests.test_build import BuildFixture, CEDAR, LONG, Model, SCRIPTS


class DistillTests(BuildFixture):
    def test_a_hold_must_not_be_described_as_continuing_permission(self):
        self.claude('a', ['允许自动投递日报。', '收到。', '先别发。', '好的。'])
        Model.override['distill'] = dict(title='日报', body='### 当前有效\n- 投递许可仍然有效，但发送暂停。 [s1]')
        invalid = self.build(code=3)
        self.assertEqual(invalid['errors'], {'invalid_answer': 1})
        self.assertEqual(invalid['retries'], {'p2': 1})
        self.assertFalse(list(self.library.rglob('*.md')))
        Model.override['distill'] = dict(title='日报', body='### 当前有效\n- 发送暂停，不能推断许可仍然有效。 [s1]\n'
                                         '### 经过\n- 此前曾获准投递。 [s1]')
        self.assertEqual(self.build('--stage', 'p2')['produced']['notes'], 1)

    def codex_with_summary(self, summary='拟定周五发布，仅群组甲。'):
        sid = '00000000-0000-4000-8000-000000000052'
        folder = self.home / '.codex/sessions/2026/12/01'
        folder.mkdir(parents=True)
        path = folder / ('rollout-2026-12-01T09-00-00-%s.jsonl' % sid)
        path.write_text(json.dumps(dict(type='session_meta', timestamp='2026-12-01T09:00:00Z',
                                        payload=dict(id=sid, cwd=CEDAR, source='cli'))) + '\n', encoding='utf-8')
        self.append(path, 1, '周五只把样张发给群组甲。', '好。')
        with closing(sqlite3.connect(self.home / '.codex/memories_1.sqlite')) as db, db:
            db.execute('CREATE TABLE stage1_outputs(thread_id TEXT PRIMARY KEY,source_updated_at,raw_memory,rollout_summary,'
                       'rollout_slug,generated_at,usage_count,last_usage,selected_for_phase2,selected_for_phase2_source_updated_at)')
            db.execute('INSERT INTO stage1_outputs VALUES(?,1796115720,"",?,"demo",1796115800,NULL,NULL,0,NULL)', (sid, summary))
        return path

    @staticmethod
    def append(path, day, query, reply):
        with path.open('a', encoding='utf-8') as handle:
            for i, (role, text) in enumerate([('user', query), ('assistant', reply)]):
                payload = dict(type='message', role=role, content=[dict(type='output_text' if i else 'input_text', text=text)])
                if i:
                    payload['phase'] = 'final_answer'
                row = dict(type='response_item', timestamp='2026-12-%02dT09:0%d:00Z' % (day, i), payload=payload)
                handle.write(json.dumps(row, ensure_ascii=False) + '\n')

    def test_legacy_summary_note_cannot_return_hidden_dialogue_to_a_smaller_window(self):
        path = self.codex_with_summary()
        self.append(path, 2, '第二天另存三份。', '收到。')
        self.build('--stage', 'p1', '--stage', 'p2', client='codex')
        manifest = self.manifest()
        native, = manifest['natives']
        note = next((self.library / 'notes').rglob('*.md'))
        old_link = next(line for line in note.read_text(encoding='utf-8').splitlines() if line.startswith('- S1 '))
        old_link = old_link.split('<!--')[0] + '<!-- n:' + native + ' -->'
        note.write_text('# 旧笔记\n\n- 第二天另存三份。 [S1]\n\n## 来源\n\n' + old_link + '\n', encoding='utf-8')
        Model.calls.clear()
        self.build('--stage', 'p2', '--until', '2026-12-02', client='codex')
        self.assertIn('distill', self.stages())
        self.assertNotIn('第二天另存三份', str(Model.calls))
        self.assertIn('第二天另存三份', note.read_text(encoding='utf-8'))

    def test_stale_native_keeps_short_correction_and_new_answer(self):
        path = self.codex_with_summary()
        self.build(client='codex')
        Model.calls.clear()
        self.append(path, 2, '先别发', '样张现已暂停发送。')
        out = self.build(client='codex')
        self.assertNotIn('p1', out['calls'])
        self.assertIn('p2', out['calls'])
        prompt = next(text for stage, text, _ in Model.calls if stage == 'distill')
        self.assertIn('先别发', prompt)
        self.assertIn('样张现已暂停发送', prompt)
        self.assertIn('（m3 2026-12-02T09:00:00Z）', prompt)
        self.assertIn('（m4 2026-12-02T09:01:00Z）', prompt)
        blocks = Model.blocks(prompt)
        self.assertEqual([label[:1] for label, _, _ in blocks], ['n', 's'])
        self.assertNotIn('先别发', blocks[0][2])
        self.assertIn('先别发', blocks[1][2])
        note = next((self.library / 'notes').rglob('*.md')).read_text(encoding='utf-8')
        self.assertIn('../../sources/native/codex/', note)
        self.assertIn('../../sources/sessions/codex/', note)
        self.assertEqual(len(re.findall(r'^- S\d+ ', note, re.M)), 2)
        self.assertIn('至 2026-12-02', note)
        self.assertEqual(self.build(client='codex')['calls'], {})

    def test_long_middle_and_native_tail_are_not_lost(self):
        path = self.codex_with_summary('说明' * 5100 + '周五另存副本。')
        self.append(path, 3, LONG + '第二次批准前仍暂停发出。' + LONG, '知道了。')
        self.build('--budget', 8000, '--stage', 'p1', '--stage', 'p2', client='codex')
        prompts = [text for stage, text, _ in Model.calls if stage == 'distill']
        self.assertTrue(all(len(text.encode()) <= 8000 for text in prompts))
        self.assertIn('第二次批准前仍暂停发出', ''.join(prompts))
        self.assertIn('周五另存副本', ''.join(prompts))

    def test_short_replies_stay_in_order_with_their_own_context(self):
        path = self.codex_with_summary()
        self.append(path, 2, '先别发', '好的，要不要改为只保存本地？')
        self.append(path, 3, '可以', '已记录你的要求。')
        path.write_text(path.read_text(encoding='utf-8').replace('00Z"', '00.123456789Z"'), encoding='utf-8')
        self.build('--no-model', client='codex')
        self.build('--stage', 'p2', client='codex')
        prompt = next(text for stage, text, _ in Model.calls if stage == 'distill')
        self.assertLess(prompt.index('先别发'), prompt.index('要不要改为只保存本地'))
        self.assertLess(prompt.index('要不要改为只保存本地'), prompt.index('可以'))
        self.assertLess(prompt.index('可以'), prompt.index('已记录你的要求'))
        self.assertEqual(prompt.count('要不要改为只保存本地'), 1)

    def interrupt_publish(self, *, after):
        self.claude('a', ['明确要求每日汇总。', '好。'])
        self.build('--no-model')
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            import xmemory
            from library import Library
            write_text = Library.write_text
            def interrupt(library, path, text):
                if after:
                    write_text(library, path, text)
                raise InterruptedError
            with self.assertRaises(InterruptedError), mock.patch.object(Library, 'write_text', interrupt):
                xmemory.main(['build', '--stage', 'p2', '--library', str(self.library), '--client', 'claude',
                              '--provider', 'openai-compatible', '--model', 'fixture', '--run'])
        Model.calls.clear()

    def test_resume_after_note_replace_does_not_duplicate_the_topic(self):
        self.interrupt_publish(after=True)
        note, = (self.library / 'notes').rglob('*.md')
        before = note.stat().st_mtime_ns
        self.assertEqual(self.build('--stage', 'p2')['calls'], {})
        self.assertEqual([note], list((self.library / 'notes').rglob('*.md')))
        self.assertEqual(before, note.stat().st_mtime_ns)
        self.assertIn(note.relative_to(self.library).as_posix(), self.manifest()['projects']['cedar']['notes'])
        self.assertNotIn('pending_note', self.manifest())

    def test_pending_publish_checks_scope_and_preserves_manual_files(self):
        self.interrupt_publish(after=False)
        pending = self.manifest()['pending_note']
        target = self.library / pending['path']
        self.assertEqual(self.build('--stage', 'p2', '--exclude-session', 'a', code=2)['error'], 'pending_note')
        self.assertFalse(target.exists())
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('人工补充', encoding='utf-8')
        self.assertEqual(self.build('--stage', 'p2', code=2)['error'], 'pending_note')
        self.assertEqual(target.read_text(encoding='utf-8'), '人工补充')
        target.unlink()
        self.assertEqual(self.build('--stage', 'p2')['calls'], {})
        self.assertIn('每日汇总', target.read_text(encoding='utf-8'))
        self.assertFalse(Model.calls)

    def test_one_call_per_run_advances_past_group_and_notes(self):
        self.claude('a', ['日报每周五生成。', '好的。'])
        self.claude('b', ['月底先等确认。', '明白。'], start=10)
        self.build('--max-calls', 1, code=3)
        self.assertEqual(self.stages(), ['group'])
        for n in range(2):
            self.build('--max-calls', 1, code=3)
        self.build('--max-calls', 1)
        self.assertEqual(self.stages(), ['group', 'distill', 'compose', 'summary'])
        self.assertEqual(self.build()['calls'], {})

    def test_manual_note_stays_for_composition_but_is_not_rewritten(self):
        self.claude('a', ['日报每周五生成。', '收到。'])
        self.build()
        note, = (self.library / 'notes').rglob('*.md')
        manual = note.read_text(encoding='utf-8').replace('结论。', '人工批注：月末仍等确认。')
        note.write_text(manual, encoding='utf-8')
        self.claude('b', ['日报改为周四。', '好。', '更正，改在周三。', '好的。'], start=10)
        Model.calls.clear()
        self.build()
        self.assertEqual(note.read_text(encoding='utf-8'), manual)
        self.assertEqual(len(list((self.library / 'notes').rglob('*.md'))), 2)
        self.assertFalse(any('人工批注' in text for stage, text, _ in Model.calls if stage in ('group', 'distill')))
        self.assertTrue(any('人工批注' in text for stage, text, _ in Model.calls if stage == 'compose'))
        prompt = next(text for stage, text, _ in Model.calls if stage == 'distill')
        self.assertIn('（m1 2026-12-01T09:10:00Z）', prompt)
        self.assertIn('（m3 2026-12-01T09:12:00Z）', prompt)
        self.assertEqual(self.build()['calls'], {})

    def test_edit_during_model_call_forces_regrouping(self):
        self.claude('a', ['日报按天生成。', '好的。'])
        self.build()
        note, = (self.library / 'notes').rglob('*.md')
        manual = note.read_text(encoding='utf-8').replace('结论。', '人工修订。')
        self.claude('b', ['日报周末暂停。', '好。'], start=10)
        def edit(user):
            note.write_text(manual, encoding='utf-8')
            return dict(title='日报', body='- 旧规则 [S1]\n- 周末暂停 [s1]')
        Model.override['distill'] = edit
        self.assertEqual(self.build('--stage', 'p1', '--stage', 'p2', code=3)['errors'], dict(note_changed=1))
        self.assertNotIn('s:claude:b', self.manifest()['packs'])
        self.assertNotIn('pending_note', self.manifest())
        Model.override.clear()
        self.build()
        self.assertEqual(note.read_text(encoding='utf-8'), manual)
        self.assertEqual(len(list((self.library / 'notes').rglob('*.md'))), 2)

    def test_date_only_fingerprints_reuse_completed_short_and_long_material(self):
        self.claude('short', ['日报每周五生成。', '收到。'])
        self.claude('long', ['月末等财务确认。' + LONG, '明白。'], start=10)
        self.build()
        manifest = self.manifest()
        with mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            from library import digest
            from refine import transcript
        short, long = (manifest['sessions']['claude:' + sid] for sid in ('short', 'long'))
        card = json.loads((self.library / long['card']).read_text(encoding='utf-8'))
        short_body = '[用户] 日报每周五生成。（2026-12-01 m1）\n[助手报告] 收到。（2026-12-01 m2）'
        long_body = '摘要：摘要\n- 用户决定：%s（m1）' % card['events'][0]['text']
        manifest['packs']['s:claude:short'] = digest([transcript('s', short, []), short_body, None])
        manifest['packs']['s:claude:long'] = digest([transcript('s', dict(long, title=card['title']), []), long_body, None])
        path = self.library / 'sources/manifest.json'
        path.write_text(json.dumps(manifest), encoding='utf-8')
        self.assertEqual(self.build()['calls'], {})
        self.claude('short', ['日报每周五生成。', '收到。', '更正，先暂停。', '明白。'])
        Model.calls.clear()
        self.assertIn('p2', self.build()['calls'])
        self.assertTrue(any('m3 2026-12-01T09:02:00Z' in text for stage, text, _ in Model.calls if stage == 'distill'))

    def test_invalid_response_is_not_a_skip(self):
        self.claude('a', ['日报月末先等我确认。', '好的。'])
        for response in [dict(skip=True), dict(skip='未知', body='实际上有信息。'),
                         dict(title='日报', body='- 有引用 [s1]\n- 未证实也发给外协'),
                         dict(title='日报', body='- 条件 [s1]\n<!-- project:bad -->')]:
            Model.override['distill'] = response
            self.assertEqual(self.build(code=3)['errors'], dict(invalid_answer=1))
            self.assertFalse(self.manifest()['packs'])
        Model.override['distill'] = dict(skip='只有一次性的通知。')
        self.assertEqual(self.build()['produced']['no_value'], 1)
        self.assertEqual(self.build()['calls'], {})

    def test_source_not_cited_cannot_silently_complete(self):
        self.claude('x', ['周报只用摘要。', '好的。'])
        self.claude('y', ['遇周末顺延。', '明白。'], start=10)
        Model.override['distill'] = dict(title='日报', body='- 只引用一个来源 [s1]')
        self.build('--stage', 'p1', '--stage', 'p2', code=3)
        self.assertFalse(self.manifest()['packs'])
        Model.override.clear()
        self.build('--stage', 'p2')
        self.assertEqual(len(self.manifest()['packs']), 2)

    def test_long_native_restarts_from_validated_part(self):
        self.fact('one', '首项规则。' + '资料' * 2500 + '末项规则。')
        self.build('--stage', 'p1', '--stage', 'p2', '--max-calls', 1, '--budget', 8000, code=3)
        self.assertFalse(self.manifest()['packs'])
        self.assertFalse(list((self.library / 'notes').rglob('*.md')))
        Model.calls.clear()
        self.build('--stage', 'p2', '--budget', 8000)
        self.assertTrue(Model.calls)
        rest = '\n'.join(p.partition('\n材料：\n')[-1] for _, p, _ in Model.calls)
        self.assertNotIn('首项规则', rest)
        self.assertIn('末项规则', rest)
        self.assertEqual(len(list((self.library / 'notes').rglob('*.md'))), 1)

    def test_operation_only_group_cannot_suppress_user_corrections(self):
        self.claude('q', ['周末改为先不生成。', '好。'])
        self.claude('r', ['上次说错了。月底优先财务确认。', '收到。'], start=10)
        Model.override['group'] = dict(topics=[], ignore=['s1', 's2'])
        self.build()
        self.assertIn('distill', self.stages())
        self.assertTrue(any('月底优先财务确认' in p for s, p, _ in Model.calls if s == 'distill'))

    def test_previous_source_anchors_cannot_be_removed_by_a_new_note(self):
        self.claude('x', ['月底等财务确认。', '好的。'])
        self.build()
        old = next((self.library / 'notes').rglob('*.md'))
        before = old.read_bytes()
        self.claude('y', ['工作日不加班。', '好。'], start=15)
        Model.override['distill'] = dict(title='日报', body='- 工作日不加班 [s1]')
        self.build(code=3)
        self.assertEqual(old.read_bytes(), before)
        self.assertNotIn('s:claude:y', self.manifest()['packs'])
        Model.override.clear()
        self.build()
        self.assertIn('月底等财务确认', old.read_text(encoding='utf-8'))

    def test_pasted_proposal_label_reaches_short_material(self):
        self.claude('q', ['<pasted_content>建议现在把结果发给客户。</pasted_content> 你怎么看？', '我会等你决定。'])
        self.build('--stage', 'p1', '--stage', 'p2')
        note_input = next(text for stage, text, _ in Model.calls if stage == 'distill')
        self.assertRegex(note_input, r'转贴.{0,30}建议现在')
        self.assertNotIn('[用户] 建议现在', note_input)

    def test_correction_cannot_be_attributed_only_to_the_old_summary(self):
        path = self.codex_with_summary()
        self.append(path, 2, '先别发', '收到。')
        Model.override['distill'] = dict(title='周报', body='- 据旧摘要，用户现在要求暂停。[n1]')
        out = self.build(client='codex', code=3)
        self.assertEqual(out['errors'], {'invalid_answer': 1})
        self.assertFalse(self.manifest()['packs'])

    def test_exact_old_evidence_survives_when_a_draft_is_interrupted(self):
        self.fact('one', '版本甲' + '资料' * 3000)
        self.build('--stage', 'p1', '--stage', 'p2', '--max-calls', 1, '--budget', 8000, code=3)
        self.fact('one', '版本乙，取消此前的安排。')
        Model.calls.clear()
        self.build()
        self.assertFalse(any('版本甲' in text for _, text, _ in Model.calls))
        self.assertFalse(any('版本甲' in p.read_text(encoding='utf-8') for p in self.library.rglob('*.md')))

    def test_current_input_needs_its_own_label_even_when_updating_the_same_file(self):
        self.claude('q', ['原定周五发货。', '好。'])
        self.build()
        self.claude('q', ['原定周五发货。', '好。', '暂停发货。', '收到。'])
        Model.override['distill'] = dict(title='物流', body='- 原定周五发货。 [S1]')
        self.build(code=3)
        Model.override.clear()
        self.assertTrue(self.build()['calls'].get('p2'))

    def test_one_queue_per_case_insensitive_project(self):
        self.claude('a', ['工作日检查数据。', '好。'], project='/demo/Cedar')
        self.claude('b', ['月底还需确认例外。', '好。'], start=12)
        self.build('--project', 'CEDAR')
        self.assertEqual(len(self.manifest()['projects']), 1)
        self.assertEqual(len(self.manifest()['packs']), 2)
        self.assertEqual(len(list((self.library / 'notes').rglob('*.md'))), 1)
        self.assertEqual(self.build()['calls'], {})
