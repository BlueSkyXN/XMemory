"""P2 复用旧摘要、保留更正、追溯依据和中断续跑。"""
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
import re
import sqlite3
import sys
from threading import Lock
from unittest import mock

from tests import test_build as fixture
from tests.test_build import CEDAR, LONG, Model, SCRIPTS


class NoteBuildFixture(fixture.BuildFixture):
    """P2、P3 多轮测试复用解释器，每轮仍从隔离库重读进度。独立进程入口由 test_build 覆盖。"""

    def build(self, *args, code=0, client='claude', run=True):
        if fixture.CLI != SCRIPTS / 'xmemory.py':
            # 对照其他版本时必须加载对应版本的模块。
            return super().build(*args, code=code, client=client, run=run)

        reader_lock = Lock()

        def read(script, argv, pages):
            # 采集可并发读取多个来源。标准输出是进程共享的，逐次捕获真实读取器的 JSON。
            with reader_lock, redirect_stdout(StringIO()) as output, mock.patch.object(sys, 'path', [str(script.parent), *sys.path]):
                from client_readers import cli
                status = cli.main(script.parents[1].name.removeprefix('read-'), argv)
            raw = output.getvalue()
            lines = raw.encode().splitlines() if pages else [raw]
            return status, [json.loads(line) for line in (lines[-1:] if status else lines)]

        argv = ['build', '--library', str(self.library), '--client', client, '--provider', 'openai-compatible',
                '--model', 'fixture', *(['--run'] if run else []), *map(str, args)]
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]), \
                redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors:
            import xmemory
            with mock.patch.object(xmemory.sources, '_one_shot', read):
                result = xmemory.main(argv)
        self.assertEqual(result, code, (output.getvalue() + errors.getvalue())[:1500])
        return json.loads(output.getvalue())


class DistillTests(NoteBuildFixture):
    def initial_delivery(self):
        self.claude('send', ['允许自动发送日报。月末等财务确认。', '好的。'])
        Model.override['distill'] = dict(title='日报', body='### 当前有效\n- 允许自动发送日报。 [s1]\n'
                                         '- 月末等财务确认。 [s1]')
        Model.override['compose'] = dict(body='- 允许自动发送日报。 [N1]\n- 月末等财务确认。 [N1]')
        Model.override['summary'] = dict(overview='允许自动发送日报。')
        self.build()
        Model.calls.clear()
        return self.library / 'memory_summary.md'

    def test_citing_the_right_thread_does_not_confirm_a_withdrawn_permission(self):
        entry = self.initial_delivery()
        self.claude('send', ['允许自动发送日报。月末等财务确认。', '好的。', '先别发。', '收到。'])
        note, = (self.library / 'notes').rglob('*.md')
        before = note.read_bytes(), self.manifest()['packs'].copy()
        for args in [(), ('--stage', 'p2')]:
            result = self.build(*args, code=3)
            self.assertEqual((result['coverage'], result['next_stage']), ('partial', 'p2'))
            self.assertEqual(result['errors'], {'invalid_answer': 1})
            self.assertEqual(result['retries'], {'p2': 1})
            self.assertEqual((note.read_bytes(), self.manifest()['packs']), before)
            self.assertNotIn('允许自动发送', entry.read_text(encoding='utf-8'))
            self.assertIn('待处理', entry.read_text(encoding='utf-8'))
            self.assertNotIn('compose', self.stages())
        self.assertIn('先别发', Model.calls[-1][1])
        Model.override['distill'] = dict(title='日报', body='### 当前有效\n- 日报暂停发送。 [s1]\n'
                                         '- 月末等财务确认。 [s1]\n### 经过\n- 原来允许自动发送日报。 [S1]')
        Model.override['compose'] = dict(body='- 日报暂停发送。 [N1]\n### 已失效\n'
                                         '- 2026-12-01：允许自动发送日报 → 日报暂停发送 [N1]')
        Model.override['summary'] = dict(overview='日报暂停发送。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})
        current = (self.library / 'MEMORY.md').read_text(encoding='utf-8').partition('### 已失效')[0]
        self.assertIn('月末等财务确认', current)
        self.assertNotIn('允许自动发送', current)
        self.assertIn('暂停发送', entry.read_text(encoding='utf-8'))

    def test_an_attachment_merge_cannot_undo_a_checked_hold_waiting_for_p3(self):
        entry = self.initial_delivery()
        self.claude('send', ['允许自动发送日报。月末等财务确认。', '好的。', '暂停自动发送日报。', '收到。'])
        Model.override['distill'] = dict(title='日报', body='- 暂停自动发送日报。 [s1]\n- 月末等财务确认。 [s1]')
        self.assertEqual(self.build('--stage', 'p1', '--stage', 'p2')['next_stage'], 'p3')
        path, = (self.library / 'notes').rglob('*.md')
        prior = path.read_bytes(), path.stat().st_mtime_ns, self.manifest()['packs']
        self.claude('attachment', ['附件改成两页。', '好。'], start=60)
        for body in ('- 允许自动发送日报。 [S1]\n- 附件改成两页。 [s1]',
                     '- 日报已恢复自动发送。 [s1]\n### 经过\n- 暂停发送日报。 [S1]'):
            Model.override['distill'] = dict(title='日报', body=body)
            result = self.build(code=3)
            self.assertEqual((result['next_stage'], result['errors']), ('p2', {'invalid_answer': 1}))
            self.assertIn('暂停自动发送日报', Model.calls[-1][1])
            self.assertIn('附件改成两页', Model.calls[-1][1])
            self.assertNotIn('compose', self.stages())
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns, self.manifest()['packs']), prior)
            self.assertIn('待处理', entry.read_text(encoding='utf-8'))
            self.assertNotIn('允许自动发送日报', entry.read_text(encoding='utf-8'))
        Model.override['distill'] = dict(title='日报', body='- 日报暂停发送。 [S1]\n- 月末等财务确认。 [S1]\n'
                                         '- 附件改成两页。 [s1]')
        Model.override['compose'] = dict(body='- 日报暂停发送。 [N1]\n- 附件改成两页。 [N1]\n### 已失效\n'
                                        '- 2026-12-01：允许自动发送日报 → 日报暂停发送 [N1]')
        Model.override['summary'] = dict(overview='日报暂停发送，附件改成两页。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertIn('月末等财务确认', (self.library / 'MEMORY.md').read_text(encoding='utf-8'))
        self.assertEqual(self.build()['calls'], {})

    def test_an_attachment_merge_cannot_switch_the_known_report_of_a_short_hold(self):
        entry = self.initial_delivery()
        self.claude('send', ['允许自动发送日报。月末等财务确认。', '好的。', '先别发。', '收到。'])
        Model.override['distill'] = dict(title='日报', body='- 暂停自动发送日报。 [s1]\n- 月末等财务确认。 [s1]')
        self.assertEqual(self.build('--stage', 'p1', '--stage', 'p2')['next_stage'], 'p3')
        note, = (self.library / 'notes').rglob('*.md')
        prior = note.read_bytes(), note.stat().st_mtime_ns, self.manifest()['packs']
        self.claude('attachment', ['附件改成两页。', '好。'], start=60)
        Model.override['compose'] = dict(body='- 暂停自动发送周报。 [N1]\n- 附件改成两页。 [N1]',
                                         unaffected=[dict(old='允许自动发送日报。', reason='只暂停周报。')])
        for claim in ('暂停自动发送周报', '周报暂停发送'):
            with self.subTest(claim=claim):
                Model.override['distill'] = dict(title='日报', body='- %s。 [S1]\n- 附件改成两页。 [s1]' % claim)
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
                self.assertNotIn('compose', self.stages())
                self.assertEqual((note.read_bytes(), note.stat().st_mtime_ns, self.manifest()['packs']), prior)
                self.assertNotIn('允许自动发送日报', entry.read_text(encoding='utf-8'))
        Model.override['distill'] = dict(title='日报', body='- 日报暂停发送。 [S1]\n- 附件改成两页。 [s1]')
        Model.override['compose'] = dict(body='- 日报暂停发送。 [N1]\n- 附件改成两页。 [N1]\n### 已失效\n'
                                         '- 2026-12-01：允许自动发送日报 → 日报暂停发送 [N1]')
        Model.override['summary'] = dict(overview='日报暂停发送。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_merge_can_retire_the_pause_with_an_explicit_later_user_decision(self):
        self.claude('a', ['暂停自动发送日报。', '好。'])
        Model.override['distill'] = dict(title='日报', body='- 暂停自动发送日报。 [s1]')
        Model.override['compose'] = dict(body='- 暂停自动发送日报。 [N1]')
        self.build()
        self.claude('b', ['附件改成两页。现在恢复自动发送日报。', '明白。'], start=60)
        Model.override['distill'] = dict(title='日报', body='- 日报已恢复自动发送，附件改成两页。 [s1]\n'
                                         '### 经过\n- 暂停自动发送日报。 [S1]')
        Model.override['compose'] = dict(body='- 日报已恢复自动发送。 [N1]\n### 已失效\n'
                                        '- 2026-12-02：暂停自动发送日报 → 日报已恢复自动发送 [N1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})
        self.claude('c', ['附件改成三页。', '好。'], start=120)
        note, = (self.library / 'notes').rglob('*.md')
        before = note.read_bytes()
        Model.override['distill'] = dict(title='日报', body='- 工作日报已恢复自动发送。 [S2]\n'
                                         '- 暂停自动发送日报。 [S1]\n- 附件改成三页。 [s1]')
        self.assertEqual(self.build('--stage', 'p1', '--stage', 'p2', code=3)['next_stage'], 'p2')
        self.assertEqual(note.read_bytes(), before)
        Model.override['distill'] = dict(title='日报', body='- 日报已恢复自动发送。 [S2]\n- 附件改成三页。 [s1]\n'
                                         '### 经过\n- 暂停自动发送日报。 [S1]')
        Model.override['compose'] = dict(body='- 附件改成三页。 [N1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def restored_before_compose(self):
        self.claude('hold', ['暂停自动发送周报。每周五生成周报。', LONG])
        self.claude('resume', ['现在恢复自动发送周报。', LONG], start=60)
        self.claude('attachment', ['附件只保留汇总表。', LONG], start=120)
        Model.override['group'] = dict(topics=[dict(title='投递', members=['s1', 's2']),
                                               dict(title='附件', members=['s3'])])
        Model.override['distill'] = lambda prompt: (
            dict(title='附件', body='- 附件只保留汇总表。 [s1]') if '主题：附件' in prompt else
            dict(title='投递', body='- 已恢复自动发送周报。 [s2]\n### 经过\n- 暂停自动发送周报。 [s1]'))
        Model.override['compose'] = dict(body='- 已恢复自动发送周报。 [N1]\n- 附件只保留汇总表。 [N2]')
        Model.override['summary'] = dict(overview='已恢复自动发送周报。')
        self.assertEqual(self.build('--stage', 'p1', '--stage', 'p2', '--workers', 1)['next_stage'], 'p3')
        self.assertEqual(self.stages(), ['extract', 'group', 'distill', 'distill'])
        Model.calls.clear()
        Model.override['group'] = dict(topics=[dict(title='投递', note='k1', members=['s1'])])

    def test_edited_restoration_reopens_the_hold_without_rebuilding_the_attachment(self):
        self.restored_before_compose()
        attachment, = (self.library / 'notes').rglob('*附件.md')
        stable = [attachment, *self.library.rglob('attachment.jsonl'), *self.library.rglob('hold.jsonl')]
        self.assertEqual(len(stable), 7)
        before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in stable]
        self.claude('resume', ['现在恢复自动发送双周报。', LONG], start=60)
        self.assertEqual(self.build(run=False)['forecast']['p1_sessions'], 1)
        self.assertEqual(self.build('--stage', 'p1')['next_stage'], 'p2')
        self.assertEqual(self.stages(), ['extract'])
        self.assertNotIn('附件只保留汇总表', Model.calls[0][1])
        for current in ('已恢复自动发送周报', '允许自动发送周报', '已恢复自动发送双周报'):
            # 最后一种恢复对象正确，但周报的暂停也应回到当前，不能继续只留在经过。
            Model.override['distill'] = dict(title='投递', body='- %s。 [s1]\n### 经过\n- 暂停自动发送周报。 [S1]' % current)
            result = self.build('--stage', 'p2', '--stage', 'p3', code=3)
            self.assertEqual((result['next_stage'], result['errors']), ('p2', {'invalid_answer': 1}))
        self.assertNotIn('compose', self.stages())
        self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override['distill'] = dict(title='投递', body='- 暂停自动发送周报。 [S1]\n- 已恢复自动发送双周报。 [s1]')
        Model.override['compose'] = dict(body='- 暂停自动发送周报。 [N1]\n- 已恢复自动发送双周报。 [N1]\n- 附件只保留汇总表。 [N2]',
                                         unaffected=[dict(old='已恢复自动发送双周报。', reason='两份报告独立。')])
        Model.override['summary'] = dict(overview='暂停自动发送周报。已恢复自动发送双周报。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertIsNone(self.build(run=False)['next_stage'])
        self.assertEqual(self.build()['calls'], {})
        self.assertEqual([(p.read_bytes(), p.stat().st_mtime_ns) for p in stable], before)

    def test_retracted_restoration_cannot_be_skipped_or_sent_to_a_new_note_only(self):
        self.restored_before_compose()
        self.claude('resume', ['封面使用两页。', LONG], start=60)
        Model.override['group'] = dict(topics=[dict(title='封面', members=['s1'])])
        Model.override['distill'] = dict(title='封面', body='- 封面使用两页。 [s1]')
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        Model.override['group'] = dict(topics=[dict(title='投递', note='k1', members=['s1'])])
        Model.override['distill'] = dict(skip='只改了封面。')
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        self.assertEqual(self.build('--stage', 'p3')['next_stage'], 'p2')
        self.assertNotIn('compose', self.stages())
        Model.override['distill'] = dict(title='投递', body='- 暂停自动发送周报。 [S1]\n- 封面使用两页。 [s1]')
        self.assertEqual(self.build('--stage', 'p2')['next_stage'], 'p3')
        self.assertEqual(self.build('--stage', 'p2')['calls'], {})

    def test_an_identical_card_cannot_reuse_a_restoration_after_its_source_changes(self):
        self.restored_before_compose()
        self.assertEqual(self.build('--stage', 'p3', '--max-calls', 1, code=3)['next_stage'], 'p3')
        self.claude('resume', ['现在恢复自动发送双周报。', LONG], start=60)
        # 提取结果仍沿用原文。原话已变，分段和卡片的指纹都应指向修订后的会话。
        Model.override['extract'] = dict(sessions=[dict(id='s1', title='会话', summary='摘要', events=[
            dict(type='decision', text='现在恢复自动发送周报。', refs=['m1'])])])
        self.assertEqual(self.build('--stage', 'p1')['next_stage'], 'p2')
        self.assertEqual(self.build(run=False)['next_stage'], 'p2')
        Model.calls.clear()
        self.assertEqual(self.build('--stage', 'p3')['next_stage'], 'p2')
        self.assertFalse(Model.calls)
        Model.override['group']['topics'].append(dict(title='生成', members=['s1']))
        Model.override['distill'] = dict(title='投递', body='- 暂停自动发送周报。 [s1]\n- 已恢复自动发送双周报。 [S2]')
        self.assertEqual(self.build('--stage', 'p2', '--max-calls', 2, '--workers', 1, code=3)['next_stage'], 'p2')
        self.assertEqual(self.stages(), ['group', 'distill'])
        self.assertIn('原笔记 k1', Model.calls[0][1])
        self.assertIn('[用户] 现在恢复自动发送双周报。', Model.calls[1][1])
        self.assertEqual(self.build(run=False)['next_stage'], 'p2')
        Model.calls.clear()
        Model.override['distill'] = dict(title='生成', body='- 每周五生成周报。 [s1]')
        Model.override['compose'] = dict(body='- 暂停自动发送周报。 [N1]\n- 已恢复自动发送双周报。 [N1]\n'
                                         '- 每周五生成周报。 [N3]\n'
                                         '### 已失效\n- 2026-12-02：已恢复自动发送周报 → 暂停自动发送周报 [N1]',
                                         unaffected=[dict(old='已恢复自动发送双周报。', reason='两份报告独立。')])
        Model.override['summary'] = dict(overview='暂停自动发送周报。已恢复自动发送双周报。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.stages(), ['distill', 'compose', 'summary'])
        self.assertIn('主题：生成', Model.calls[0][1])
        self.assertEqual(self.build()['calls'], {})

    def test_an_active_hold_does_not_hide_a_retracted_independent_restoration(self):
        self.claude('a', ['暂停自动发送周报。', '好。'])
        self.claude('b', ['现在恢复自动发送双周报。', '好。'], start=60)
        Model.override['distill'] = dict(title='投递', body='- 暂停自动发送周报。 [s1]\n- 已恢复自动发送双周报。 [s2]')
        self.build('--stage', 'p1', '--stage', 'p2')
        self.assertEqual(self.build('--stage', 'p2')['calls'], {})
        self.claude('b', ['封面使用两页。', '好。'], start=60)
        Model.override['distill'] = dict(skip='只有封面调整。')
        self.assertEqual(self.build('--stage', 'p1', '--stage', 'p2', code=3)['next_stage'], 'p2')
        Model.override['distill'] = dict(title='投递', body='- 暂停自动发送周报。 [S1]\n- 封面使用两页。 [s1]')
        Model.override['compose'] = dict(body='- 暂停自动发送周报。 [N1]\n- 封面使用两页。 [N1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertNotIn('双周报', (self.library / 'MEMORY.md').read_text(encoding='utf-8'))
        self.assertEqual(self.build()['calls'], {})

    def test_a_hold_in_attachment_history_does_not_require_a_second_delivery_note(self):
        for hold, grant in [('暂停自动发送周报', '已恢复自动发送双周报'), ('先别发', '允许自动发送月报')]:
            with self.subTest(hold=hold):
                self.library = self.dir / hold
                self.claude('a', [hold + '。版式不变。', '好。'])
                self.claude('b', ['附件只保留汇总表。' + grant + '。', '收到。'], start=60)
                Model.override['group'] = dict(topics=[dict(title='投递', members=['s1']),
                                                       dict(title='附件', members=['s1', 's2'])])
                Model.override['distill'] = lambda prompt: (
                    dict(title='投递', body='- %s。 [s1]' % hold) if '主题：投递' in prompt else
                    dict(title='附件', body='- 附件只保留汇总表。 [s2]\n- %s。 [s2]\n'
                         '### 经过\n- %s。 [s1]' % (grant, hold)))
                self.assertEqual(self.build('--workers', 1)['coverage'], 'complete')
                self.assertEqual(self.build(run=False)['coverage'], 'complete')
                self.assertEqual(self.build()['calls'], {})

    def test_a_legacy_merge_draft_missing_the_original_pause_can_resume(self):
        self.claude('a', ['暂停自动发送日报。', '收到。'])
        Model.override['distill'] = dict(title='日报', body='- 暂停自动发送日报。 [s1]')
        self.build('--stage', 'p1', '--stage', 'p2')
        self.claude('b', ['附件改成两页。' + '版式' * 1400, '好。'], start=60)
        Model.override['distill'] = dict(title='日报', body='- 暂停自动发送日报。 [S1]\n- 附件改成两页。 [s1]')
        self.build('--budget', 8000, '--max-calls', 2, code=3)
        data = self.manifest()
        topic, = data['projects']['cedar']['distill']['topics']
        self.assertGreater(topic['cursor'][1], 0)
        # 旧版曾在原笔记仍记录暂停时，把缺少暂停的中间草稿与后续偏移一起保存。
        draft = topic['draft']
        draft['text'] = draft['text'].replace('暂停自动发送日报', '允许自动发送日报')
        (self.library / 'sources/manifest.json').write_text(json.dumps(data), encoding='utf-8')
        Model.calls.clear()
        result = self.build('--stage', 'p2', '--budget', 16000)
        self.assertEqual(result['calls'], {'p2': 1})
        self.assertEqual(self.stages(), ['distill'])
        self.assertIn('[S1] （m1 2026-12-01T09:00:00Z）[用户] 暂停自动发送日报。', Model.calls[0][1])
        self.assertNotIn('附件改成两页', Model.calls[0][1].partition('\n材料：\n')[2])
        self.assertLessEqual(len(Model.calls[0][1].encode()), 16000)
        self.assertEqual(self.build('--stage', 'p2')['calls'], {})

    def test_sentence_position_does_not_erase_a_direct_hold(self):
        entry = self.initial_delivery()
        for update in ('先别发。附件换成表格。', '附件有多大？先别发。', '附件换成表格。先别发。',
                       '附件换成表格。暂停自动发送日报。', '附件换成表格\n先别发。', '附件换成表格。\n暂停自动发送日报。'):
            with self.subTest(update=update):
                self.claude('send', ['允许自动发送日报。月末等财务确认。', '好的。', update, '收到。'])
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
                self.assertEqual(self.build('--stage', 'p2', code=3)['errors'], {'invalid_answer': 1})
                self.assertNotIn('允许自动发送日报', entry.read_text(encoding='utf-8'))
                self.assertNotIn('compose', self.stages())

    def test_later_sentences_still_exclude_ui_labels_questions_and_pastes(self):
        self.initial_delivery()
        for text in ('附件换成表格。暂停发送按钮改成蓝色。', '附件换成表格。暂停自动发送日报吗？',
                     '附件换成表格。先别发？', '<pasted_content>附件换成表格。先别发。</pasted_content>'):
            with self.subTest(text=text):
                self.claude('send', ['允许自动发送日报。月末等财务确认。', '好的。', text, '先别发。'])
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertEqual(self.build()['calls'], {})

    def test_same_message_restoration_must_follow_the_hold(self):
        self.claude('a', ['附件两页。现在恢复自动发送日报。暂停自动发送日报。', '好。'])
        Model.override['distill'] = dict(title='日报', body='- 已恢复自动发送日报。 [s1]\n'
                                         '### 经过\n- 之前暂停自动发送日报。 [s1]')
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        self.claude('a', ['附件两页。暂停自动发送日报。现在恢复自动发送日报。', '好。'])
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_past_time_words_do_not_change_the_report_named_in_history(self):
        self.claude('a', ['允许自动发送周报。', '好。', '先别发。现在明确恢复自动发送周报。', '收到。'])
        Model.override['compose'] = dict(body='- 已恢复自动发送周报。 [N1]')
        for i, history in enumerate(('周报此前暂停发送', '之前周报暂停自动发送', '周报之前暂停发送')):
            with self.subTest(history=history):
                self.library = self.dir / str(i)
                Model.override['distill'] = dict(title='投递', body='- 已恢复自动发送周报。 [s1]\n'
                                                 '### 经过\n- %s。 [s1]' % history)
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertEqual(self.build()['calls'], {})

    def test_history_time_words_cannot_authorize_or_rename_a_report(self):
        for later, history in [('先别发。', '周报此前暂停发送'),
                               ('现在恢复自动发送周报。先别发。', '周报此前暂停发送'),
                               ('先别发。现在恢复自动发送双周报。', '周报此前暂停发送'),
                               ('先别发。现在恢复自动发送周报。', '双周报此前暂停发送'),
                               ('先别发。现在恢复自动发送周报。', '暂停发送此前周报')]:
            with self.subTest(later=later, history=history):
                self.claude('a', ['允许自动发送周报。', '好。', later, '收到。'])
                Model.override['distill'] = dict(title='投递', body='- 已恢复自动发送周报。 [s1]\n'
                                                 '### 经过\n- %s。 [s1]' % history)
                result = self.build(code=3)
                self.assertEqual((result['next_stage'], result['errors']), ('p2', {'invalid_answer': 1}))
                self.assertFalse((self.library / 'MEMORY.md').exists())

    def test_one_history_clause_cannot_cover_two_explicitly_named_reports(self):
        self.claude('a', ['暂停自动发送周报。暂停自动发送此前周报。', '好。',
                          '现在恢复自动发送周报。现在恢复自动发送此前周报。', '收到。'])
        current = '- 已恢复自动发送周报。已恢复自动发送此前周报。 [s1]\n'
        Model.override['distill'] = dict(title='投递', body=current + '### 经过\n- 此前周报暂停发送。 [s1]')
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        Model.override['distill'] = dict(title='投递', body=current + '### 经过\n- 周报此前暂停发送。暂停发送此前周报。 [s1]')
        self.assertEqual(self.build()['coverage'], 'complete')

    def test_a_later_hold_is_checked_and_replayed_at_its_actual_message_offset(self):
        self.claude('a', ['附件换成表格。\n暂停自动发送日报。仍按原版式。', '明白。'])
        self.build('--no-model')
        with mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            from library import Library
            from refine import materials, pending_quotes, render_note, withdrawals
        library = Library(self.library)
        item, = materials(library, set())['cedar']
        items = {item['key']: item}
        topic = dict(members=list(items))
        topic['draft'] = render_note('cedar', dict(title='附件', body='- 附件换成表格。 [s1]'), {'s1': item}, '', {})
        offset = item['text'].index('暂停自动发送日报。')
        end = offset + len('暂停自动发送日报。')
        self.assertFalse(withdrawals(items, topic, (0, end - 1)))
        self.assertTrue(withdrawals(items, topic, (0, end)))
        self.assertFalse(pending_quotes(library, items, dict(topic, cursor=[0, offset])))
        quote, = pending_quotes(library, items, dict(topic, cursor=[0, offset + 1]))
        self.assertIn('[S1]', quote)
        self.assertIn('m1 2026-12-01T09:00:00Z', quote)
        self.assertTrue(quote.endswith('暂停自动发送日报。'))
        self.assertNotIn('附件换成表格', quote)

    def test_split_lines_must_not_reassert_the_same_delivery_permission_in_a_note(self):
        self.claude('a', ['允许发送日报和周报。', '好。', '暂停自动发送日报。', '收到。'])
        for grant in ('原许可仍然有效', '日报的发送许可仍然有效', '日报发送许可仍然有效', '允许自动发送日报',
                      '日报的原许可仍然有效', '日报原有的发送许可仍然有效'):
            with self.subTest(grant=grant):
                Model.override['distill'] = dict(title='投递', body='- 暂停自动发送日报。 [s1]\n- %s。 [s1]' % grant)
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
                self.assertFalse(self.manifest()['packs'])
                self.assertFalse(list((self.library / 'notes').rglob('*.md')))
        Model.override['distill'] = dict(title='投递', body='- 暂停自动发送日报。 [s1]\n'
                                         '- 周报的发送许可仍然有效。 [s1]\n- 不能推断日报的发送许可仍然有效。 [s1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_bare_hold_is_not_a_separate_report_name(self):
        self.claude('a', ['允许自动发送日报。', '收到。', '先别发。', '好的。'])
        Model.override['distill'] = dict(title='日报', body='- 发送暂停，日报的发送许可仍然有效。 [s1]')
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        Model.override['distill']['body'] = '- 日报暂停发送，周报的发送许可仍然有效。 [s1]'
        self.assertEqual(self.build()['coverage'], 'complete')

    def test_wrong_current_permission_is_not_rescued_by_history_or_a_different_source(self):
        self.claude('a', ['允许自动发送日报。', '好的。', '撤回自动发送日报的授权。', '收到。'])
        self.claude('b', ['暂停修改图表。', '好。'], start=15)
        Model.override['distill'] = dict(title='日报', body='### 当前有效\n- 允许自动发送日报。 [s1]\n'
                                         '- 暂停修改图表。 [s2]\n### 经过\n- 曾撤回授权。 [s1]')
        result = self.build(code=3)
        self.assertEqual(result['errors'], {'invalid_answer': 1})
        self.assertNotIn('compose', self.stages())
        self.assertFalse(self.manifest()['packs'])

    def test_summary_cannot_stand_in_for_a_withdrawal_in_the_actual_conversation(self):
        path = self.codex_with_summary('已允许自动发送预览件。')
        self.append(path, 2, '先别发。', '知道了。')
        Model.override['distill'] = dict(title='样张', body='- 允许自动发送预览件。 [n1][s2]')
        result = self.build(client='codex', code=3)
        self.assertEqual(result['next_stage'], 'p2')
        self.assertFalse(self.manifest()['packs'])
        Model.override['distill'] = dict(title='样张', body='- 暂停发送。 [s2]\n### 经过\n- 原摘要说可以发。 [n1]')
        self.assertEqual(self.build(client='codex')['coverage'], 'complete')

    def test_delivery_review_does_not_infer_a_hold_from_other_speakers_or_actions(self):
        self.claude('a', ['允许自动发送日报。', '建议先别发。', '先别改图表颜色。', '好。',
                          '<pasted_content>先别发。</pasted_content>', '收到。', '要暂停发送吗？', '不确定。'])
        Model.override['distill'] = dict(title='日报', body='- 允许自动发送日报。 [s1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.claude('a', ['允许自动发送日报。', '好。', '先别发。', '收到。', '现在恢复发送日报。', '明白。'])
        Model.override['distill'] = dict(title='日报', body='- 已恢复发送日报。 [s1]\n### 经过\n- 之前暂停。 [s1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_later_user_restoration_can_move_the_pause_to_history_in_the_first_batch(self):
        self.claude('a', ['暂停自动发送日报。', '知道了。'])
        self.claude('b', ['已确认，现在恢复自动发送日报。', '好。'], start=60)
        Model.override['distill'] = dict(title='日报', body='### 当前有效\n- 已恢复自动发送日报。 [s2]\n'
                                         '### 经过\n- 此前暂停自动发送日报。 [s1]')
        Model.override['compose'] = dict(body='- 已恢复自动发送日报。 [N1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_only_a_later_cited_user_decision_can_move_a_pause_to_history(self):
        self.claude('hold', ['暂停自动发送日报。', '好。'], start=60)
        for start, text in [(0, '现在恢复自动发送日报。'), (120, '恢复自动发送日报须等确认。'),
                            (120, '现在恢复自动发送周报。'), (120, '今天的进展呢？')]:
            with self.subTest(start=start, text=text):
                self.claude('other', [text, '现在恢复自动发送日报。'], start=start)
                hold, other = ('s2', 's1') if start == 0 else ('s1', 's2')
                Model.override['distill'] = dict(title='日报', body='- 已恢复自动发送日报。 [%s]\n'
                                                 '### 经过\n- 曾暂停发送日报。 [%s]' % (other, hold))
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
                self.assertFalse(self.manifest()['packs'])

    def test_unrelated_hold_on_the_same_thread_does_not_cover_delivery(self):
        self.claude('send', ['允许自动发送日报。先别改图表颜色。', '好。', '先别发。', '收到。'])
        Model.override['distill'] = dict(title='日报', body='- 允许自动发送日报。 [s1]\n- 先别改图表颜色。 [s1]')
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        self.assertFalse(self.manifest()['packs'])

    def test_an_attachment_followup_does_not_reinstate_a_withdrawn_permission(self):
        entry = self.initial_delivery()
        before = self.manifest()['packs']
        rows = ['允许自动发送日报。月末等财务确认。', '好的。', '先别发。', '收到。']
        for extra in ([], ['附件有多大？', '三页。'], ['附件改成两页。', '知道了。'], []):
            rows += extra
            self.claude('send', rows)
            result = self.build(code=3)
            self.assertEqual((result['next_stage'], result['errors']), ('p2', {'invalid_answer': 1}))
            self.assertIn('先别发', Model.calls[-1][1])
            self.assertEqual(self.manifest()['packs'], before)
            self.assertIn('勿沿用旧许可', entry.read_text(encoding='utf-8'))
            self.assertNotIn('允许自动发送', entry.read_text(encoding='utf-8'))
        Model.override['distill'] = dict(title='日报', body='- 暂时不发送日报，等用户确认后再发。 [s1]')
        Model.override['compose'] = dict(body='- 暂时不发送日报。 [N1]\n### 已失效\n'
                                        '- 2026-12-01：允许自动发送日报 → 暂时不发送日报 [N1]')
        Model.override['summary'] = dict(overview='日报暂时不发送。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_correct_source_cannot_transfer_a_hold_to_a_different_report(self):
        self.claude('a', ['允许自动发送日报和周报。', '好。', '暂停自动发送日报。', '收到。'])
        for text in ('暂停自动发送周报。', '日报照常，周报暂停发送。', '日报允许发送。暂停发送周报。'):
            with self.subTest(text=text):
                Model.override['distill'] = dict(title='日报', body='- %s [s1]' % text)
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
                self.assertFalse(self.manifest()['packs'])
                self.assertNotIn('compose', self.stages())
        Model.override['distill'] = dict(title='投递', body='- 日报暂停发送，周报照旧。 [s1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_reordering_a_real_restoration_is_allowed_but_a_later_question_is_not_a_decision(self):
        self.claude('a', ['暂停自动发送日报。', '好。'])
        self.claude('b', ['现在恢复自动发送日报。', '明白。', '附件有多大？', '两页。'], start=60)
        Model.override['distill'] = dict(title='投递', body='- 日报已恢复自动发送。 [s2]\n'
                                         '### 经过\n- 暂停自动发送日报。 [s1]')
        Model.override['compose'] = dict(body='- 日报已恢复自动发送。 [N1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_restoration_requires_the_whole_report_name_in_either_source_order(self):
        self.claude('a', ['周报和双周报分开发送。暂停自动发送周报。', '好。'])
        self.claude('b', ['现在恢复自动发送周报。', '收到。'], start=60)
        for order in (['s1', 's2'], ['s2', 's1']):
            with self.subTest(order=order):
                self.library = self.dir / order[0]
                Model.calls.clear()
                Model.override['group'] = dict(topics=[dict(title='投递', members=order)])
                history = '\n### 经过\n- 暂停自动发送周报。 [%s]' % order[0]
                for claim in ('已恢复自动发送双周报', '双周报已恢复自动发送', '已恢复自动发送月报'):
                    Model.override['distill'] = dict(title='投递', body='- %s。 [%s]' % (claim, order[1]) + history)
                    result = self.build(code=3)
                    self.assertEqual((result['next_stage'], result['errors']), ('p2', {'invalid_answer': 1}))
                    self.assertFalse(self.manifest()['packs'])
                    self.assertFalse((self.library / 'MEMORY.md').exists())
                self.assertNotIn('compose', self.stages())
                Model.override['distill'] = dict(title='投递', body='- 周报已恢复自动发送。 [%s]' % order[1] + history)
                Model.override['compose'] = dict(body='- 已恢复自动发送周报。 [N1]')
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertEqual(self.build()['calls'], {})

    def test_an_active_hold_cannot_cover_a_different_unsupported_restoration(self):
        self.claude('a', ['周报和双周报分开发送。暂停自动发送周报。', '好。'])
        self.claude('b', ['现在恢复自动发送周报。', '收到。'], start=60)
        for order in (['s1', 's2'], ['s2', 's1']):
            with self.subTest(order=order):
                self.library = self.dir / order[0]
                Model.calls.clear()
                Model.override['group'] = dict(topics=[dict(title='投递', members=order)])
                Model.override['compose'] = dict(body='- 已恢复自动发送双周报。 [N1]\n- 暂停自动发送周报。 [N1]',
                                                 unaffected=[dict(old='已恢复自动发送双周报。', reason='两份报告独立。')])
                Model.override['summary'] = dict(overview='周报暂停，已恢复自动发送双周报。')
                for claim in ('已恢复自动发送双周报', '双周报已恢复自动发送'):
                    Model.override['distill'] = dict(title='投递', body='### 当前有效\n- %s。 [%s]\n'
                                                     '- 暂停自动发送周报。 [%s]' % (claim, order[1], order[0]))
                    result = self.build(code=3)
                    self.assertEqual((result['next_stage'], result['errors']), ('p2', {'invalid_answer': 1}))
                    self.assertFalse(self.manifest()['packs'])
                    self.assertFalse(list(self.library.rglob('*.md')))
                self.assertNotIn('compose', self.stages())
                Model.override['distill']['body'] = ('- 已恢复自动发送周报。 [%s]\n'
                                                     '### 经过\n- 暂停自动发送周报。 [%s]' % (order[1], order[0]))
                Model.override['compose'] = dict(body='- 已恢复自动发送周报。 [N1]')
                Model.override['summary'] = dict(overview='周报已恢复自动发送。')
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertEqual(self.build()['calls'], {})

    def test_each_restoration_needs_evidence_on_its_own_line(self):
        self.claude('a', ['暂停自动发送周报。', '好。'])
        self.claude('b', ['附件改成两页。', '现在恢复自动发送双周报。'], start=60)
        self.claude('c', ['附件改成两页。现在恢复自动发送双周报。', '已记下。'], start=120)
        body = '- 暂停自动发送周报。 [s1]\n- 附件改成两页。 [s2][s3]\n- 双周报已恢复自动发送。 '
        Model.override['distill'] = dict(title='投递', body=body + '[s2]')
        Model.override['compose'] = dict(body='- 暂停自动发送周报。 [N1]\n- 双周报已恢复自动发送。 [N1]',
                                         unaffected=[dict(old='双周报已恢复自动发送。', reason='周报单独暂停。')])
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override['distill']['body'] = body + '[s2][s3]'
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertIn('双周报已恢复自动发送。', (self.library / 'MEMORY.md').read_text(encoding='utf-8'))
        self.assertEqual(self.build()['calls'], {})

    def test_current_pause_cannot_coexist_with_a_labelled_old_restoration(self):
        for i, (same, name) in enumerate([(True, '日报'), (False, '日报'), (False, '《财务：周报》')]):
            with self.subTest(same=same, name=name):
                self.library = self.dir / str(i)
                resume, hold = '现在恢复自动发送%s。' % name, '暂停自动发送%s。' % name
                self.claude('a', [resume + (hold if same else ''), '好。'])
                if not same:
                    self.claude('b', [hold, '好。'], start=60)
                active = '- 本站：%s [%s]' % (hold, 's1' if same else 's2')
                stale = '- 本站: 已恢复自动发送%s。 [s1]' % name
                Model.override['distill'] = dict(title='投递', body=active + '\n' + stale)
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
                self.assertFalse(self.manifest()['packs'])
                Model.override['distill']['body'] = active + '\n### 经过\n' + stale
                Model.override['compose'] = dict(body='- 本站：%s [N1]' % hold)
                Model.override['summary'] = dict(overview=hold)
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertEqual(self.build()['calls'], {})

    def test_old_note_with_two_active_states_is_rechecked_while_history_is_reused(self):
        self.claude('a', ['现在恢复自动发送日报。暂停自动发送日报。', '好。'])
        active = '- 本站：暂停自动发送日报。 [s1]'
        past = '- 本站：已恢复自动发送日报。 [s1]'
        Model.override['distill'] = dict(title='投递', body=active + '\n### 经过\n' + past)
        Model.override['compose'] = dict(body='- 本站：暂停自动发送日报。 [N1]')
        Model.override['summary'] = dict(overview='此前：已恢复自动发送日报。现在暂停自动发送日报。')
        self.build()
        self.assertEqual(self.build()['calls'], {})
        with mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            from library import digest
        data = self.manifest()
        notes = data['projects']['cedar']['notes']
        path, = notes
        note = self.library / path
        correct = note.read_text(encoding='utf-8')
        wrong = correct.replace('### 经过\n', '')
        self.assertNotEqual(correct, wrong)
        note.write_text(wrong, encoding='utf-8')
        notes[path] = digest(wrong)
        (self.library / 'sources/manifest.json').write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(self.build(run=False)['next_stage'], 'p2')
        self.assertEqual(note.read_text(encoding='utf-8'), wrong)
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(note.read_text(encoding='utf-8'), correct)
        self.assertEqual(self.build()['calls'], {})

    def test_recipient_evidence_survives_separately_cited_historical_holds(self):
        self.claude('a', ['暂停自动发送日报。', '好。'])
        self.claude('b', ['再次确认。暂停自动发送日报。', '好。'], start=60)
        self.claude('c', ['现在恢复自动发送日报。收件范围仅限编审组。', '好。'], start=120)
        current = '已恢复自动发送日报。收件范围仅限编审组。'
        Model.override['distill'] = dict(title='投递', body='- %s [s3]\n### 经过\n'
                                         '- 暂停自动发送日报。 [s1]\n- 再次确认。暂停自动发送日报。 [s2]' % current)
        Model.override['compose'] = dict(body='- %s [N1]' % current)
        Model.override['summary'] = dict(overview=current)
        self.assertEqual(self.build('--max-calls', 1, code=3)['next_stage'], 'p2')
        self.assertFalse(self.manifest()['packs'])
        Model.calls.clear()
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.stages(), ['distill', 'compose', 'summary'])
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.library.rglob('*') if p.is_file()}
        self.assertIsNone(self.build(run=False)['next_stage'])
        self.assertEqual(self.build()['calls'], {})
        self.assertEqual({p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.library.rglob('*') if p.is_file()}, before)

    def test_declared_names_are_independent_of_the_order_of_citations(self):
        for title, name in (('是否达标日报', '《是否达标日报》'), ('能否按时交付周报', '能否按时交付周报')):
            self.claude('a', ['报告全名是%s。暂停自动发送%s。' % (name, name), '好。'])
            self.claude('b', ['现在明确恢复自动发送%s。' % title, '好。'], start=60)
            for i, refs in enumerate(('[s1][s2]', '[s2][s1]', '[s2]')):
                with self.subTest(title=title, refs=refs):
                    self.library = self.dir / title / str(i)
                    active = '已恢复自动发送《%s》。' % title
                    Model.override['distill'] = dict(title='投递', body='- %s %s\n### 经过\n'
                                                     '- 暂停自动发送《%s》。 [s1]' % (active, refs, title))
                    Model.override['compose'] = dict(body='- %s [N1]' % active)
                    Model.override['summary'] = dict(overview=active)
                    self.assertEqual(self.build()['coverage'], 'complete')
                    self.assertIsNone(self.build(run=False)['next_stage'])
                    self.assertEqual(self.build()['calls'], {})

    def test_title_evidence_cannot_replace_a_cited_user_decision(self):
        name = '是否达标日报'
        declaration = '报告全名是《%s》。' % name
        grant = '现在明确恢复自动发送%s。' % name
        body = '- 已恢复自动发送《%s》。 [s2]\n### 经过\n- 核对名称。 [s1]' % name
        for i, (first, later) in enumerate([
                (['报告全名是《%s》吗？' % name, '好。'], [grant, '好。']),
                (['核对附件。', declaration], [grant, '好。']),
                ([declaration, '好。'], ['核对附件。', grant]),
                ([declaration, '好。'], [grant.rstrip('。') + '吗？', '好。']),
                ([declaration + grant, '好。'], ['核对附件。', '好。'])]):
            with self.subTest(i=i):
                self.library = self.dir / str(i)
                self.claude('a', first)
                self.claude('b', later, start=60)
                Model.override['distill'] = dict(title='投递', body=body)
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        self.claude('a', [declaration, '好。'])
        self.claude('b', [grant, '好。'], start=60)
        self.library = self.dir / 'selected'
        Model.override['distill']['body'] = '- 已恢复自动发送《%s》。 [s1]' % name
        self.assertEqual(self.build('--since', '2026-12-02', code=3)['next_stage'], 'p2')
        self.library = self.dir / 'before-grant'
        self.assertEqual(self.build('--until', '2026-12-02', code=3)['next_stage'], 'p2')
        self.library = self.dir / 'reverse-time'
        self.claude('a', [declaration + grant, '好。'])
        self.claude('b', ['暂停自动发送《%s》。' % name, '好。'], start=60)
        Model.override['distill']['body'] = ('- 已恢复自动发送《%s》。 [s2][s1]\n'
                                             '### 经过\n- 暂停自动发送《%s》。 [s2]' % (name, name))
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')

    def test_declared_title_has_priority_over_question_words(self):
        for i, title in enumerate(('是否达标日报', '能否按时交付周报')):
            for j, quoted in enumerate((title, '《%s》' % title)):
                with self.subTest(name=quoted):
                    self.library = self.dir / str(i) / str(j)
                    field = '报告全名是%s。' % quoted
                    self.claude('a', [field + '允许自动发送%s。暂停自动发送%s。' % (title, title), '好。'])
                    Model.override['distill'] = dict(title='投递', body='- 允许自动发送%s。 [s1]' % title)
                    self.assertEqual(self.build(code=3)['next_stage'], 'p2')
                    Model.override['distill']['body'] = '- 暂停自动发送%s。 [s1]\n- 已恢复自动发送%s。 [s1]' % (quoted, title)
                    self.assertEqual(self.build(code=3)['next_stage'], 'p2')
                    self.claude('a', [field + '现在明确恢复自动发送%s。' % title, '好。'])
                    Model.override['distill']['body'] = '- 已恢复自动发送%s。 [s1]' % quoted
                    Model.override['compose'] = dict(body='- 已恢复自动发送%s。 [N1]' % title)
                    Model.override['summary'] = dict(overview='已恢复自动发送%s。' % title)
                    self.assertEqual(self.build()['coverage'], 'complete')
                    self.assertEqual(self.build()['calls'], {})

    def test_expansion_needs_a_user_change_after_the_limit(self):
        limit = '暂停发送日报。恢复发送后，收件范围仅限编审组。'
        change = '收件范围扩大到运营组。'
        current = '- 暂停发送日报。 [s1]\n- 恢复后，%s [s1]' % change
        Model.override['distill'] = dict(title='日报', body=current)
        for i, text in enumerate((limit, change + limit, limit + change + '收件范围改为审核组。', limit + '收件范围扩大到运营组吗？',
                                   limit + '如果收件范围扩大到运营组，须另外确认。')):
            with self.subTest(text=text):
                self.library = self.dir / str(i)
                self.claude('a', [text, change])
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        self.claude('a', [limit + '现在明确将' + change, '好。'])
        Model.override['compose'] = dict(body=current.replace('[s1]', '[N1]'))
        Model.override['summary'] = dict(overview='暂停发送日报。恢复后，' + change)
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_recipient_change_needs_its_own_citation_and_must_still_apply(self):
        limit, change = '收件范围仅限编审组。', '收件范围扩大到运营组。'
        self.claude('a', ['暂停发送日报。' + limit, '好。'])
        self.claude('b', ['附件换为表格。', change], start=60)
        body = '- 暂停发送日报。 [s1]\n- 恢复后，%s [s2]' % change
        Model.override['distill'] = dict(title='投递', body=body)
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        self.claude('b', ['现在明确将' + change, '好。'], start=60)
        Model.override['compose'] = dict(body='- 暂停发送日报。 [N1]\n- 恢复后，%s [N1]' % change)
        Model.override['summary'] = dict(overview='暂停发送日报。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})
        self.library = self.dir / 'retracted'
        self.claude('c', [limit, '收到。'], start=120)
        Model.override['distill']['body'] = body + '\n### 经过\n- 复核收件人。 [s3]'
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')

    def test_a_delivery_status_or_condition_is_not_a_new_decision(self):
        self.claude('a', ['暂停发送是否已落实尚未确认。暂停发送不影响生成。恢复发送后，收件范围另行核对。', '好。'])
        Model.override['distill'] = dict(title='核对', body='- 仍需确认执行状态。 [s1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_label_cannot_use_another_lines_restoration_to_clear_a_hold(self):
        self.claude('a', ['暂停自动发送日报。', '好。'])
        self.claude('b', ['现在明确恢复自动发送日报。', '好。'], start=60)
        body = '- 已恢复自动发送日报。 [s2]\n- %s [s1]\n### 经过\n- 暂停自动发送日报。 [s1]'
        claims = ('西站：已恢复自动发送日报。', '安排: 日报已恢复自动发送。', '日报安排：西站: 已恢复自动发送日报。',
                  '恢复情况：已恢复自动发送日报。', '安排：恢复自动发送日报。', '附件呢？西站：已恢复自动发送日报。')
        for index, claim in enumerate(claims):
            with self.subTest(claim=claim):
                self.library = self.dir / str(index)
                Model.override['distill'] = dict(title='投递', body=body % claim)
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
                self.assertFalse(self.manifest()['packs'])
        Model.override['distill'] = dict(title='投递', body='- 西站：已恢复自动发送日报。 [s1][s2]\n'
                                                           '### 经过\n- 西站：暂停自动发送日报。 [s1]')
        Model.override['compose'] = dict(body='- 西站：已恢复自动发送日报。 [N1]')
        Model.override['summary'] = dict(overview='西站：已恢复自动发送日报。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_an_earlier_restoration_on_its_own_line_cannot_borrow_a_later_one(self):
        self.claude('a', ['现在恢复自动发送日报。', '好。'], start=0)
        self.claude('b', ['暂停自动发送日报。', '好。'], start=60)
        self.claude('c', ['现在明确恢复自动发送日报。', '好。'], start=120)
        body = ('- 已恢复自动发送日报。 [s3]\n- 本次：已恢复自动发送日报。 %s\n'
                '### 经过\n- 最初已恢复自动发送日报。 [s1]\n- 暂停自动发送日报。 [s2]')
        Model.override['distill'] = dict(title='投递', body=body % '[s1]')
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        Model.override['distill']['body'] = body % '[s1][s3]'
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_label_does_not_turn_conditions_or_questions_into_restoration_evidence(self):
        self.claude('a', ['恢复自动发送日报须等确认。现在恢复自动发送日报吗？', '已恢复自动发送日报。'])
        for index, sep in enumerate(('：', ': ', '，', '；', '。')):
            with self.subTest(separator=sep):
                self.library = self.dir / str(index)
                Model.override['distill'] = dict(title='投递', body='- 安排%s已恢复自动发送日报。 [s1]' % sep)
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        Model.override['distill'] = dict(title='投递', body='- 安排：恢复自动发送日报须等确认。 [s1]\n'
                                                           '- 询问：已恢复自动发送日报吗？ [s1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_colon_inside_the_report_title_is_part_of_its_name(self):
        self.claude('a', ['暂停自动发送《航线：日报》。', '好。', '现在恢复自动发送《航线：日报》。', '好。'])
        history = '\n### 经过\n- 暂停自动发送《航线：日报》。 [s1]'
        Model.override['distill'] = dict(title='投递', body='- 本批：已恢复自动发送日报。 [s1]' + history)
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        Model.override['distill']['body'] = '- 本批：《航线：日报》已恢复自动发送。 [s1]' + history
        Model.override['compose'] = dict(body='- 本批: 已恢复自动发送《航线：日报》。 [N1]')
        Model.override['summary'] = dict(overview='《航线：日报》已恢复自动发送。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_independent_restoration_and_existing_permission_keep_their_own_evidence(self):
        self.claude('a', ['允许自动发送月报。暂停自动发送周报。', '好。'])
        self.claude('b', ['现在恢复自动发送双周报。', '收到。'], start=60)
        Model.override['distill'] = dict(title='投递', body='- 周报暂停发送。 [s1]\n- 允许自动发送月报。 [s1]\n'
                                         '- 已恢复自动发送双周报。 [s2]')
        Model.override['compose'] = dict(body='- 周报暂停发送。 [N1]\n- 允许自动发送月报。 [N1]\n'
                                         '- 已恢复自动发送双周报。 [N1]', unaffected=[
                                             dict(old='已恢复自动发送双周报。', reason='用户单独恢复了双周报。'),
                                             dict(old='允许自动发送月报。', reason='月报另有许可。')])
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_an_unnumbered_conclusion_can_only_repeat_a_supported_restoration(self):
        self.claude('a', ['暂停自动发送周报。', '好。'])
        self.claude('b', ['附件用表格。现在恢复自动发送周报。', '收到。'], start=60)
        current = '### 当前有效\n- 暂停自动发送周报。 [s1]\n- 附件用表格。 [s2]'
        claim = '已恢复自动发送双周报。'
        for body in (claim + '\n\n' + current, current + '\n' + claim):
            Model.override['distill'] = dict(title='投递', body=body)
            self.assertEqual(self.build(code=3)['next_stage'], 'p2')
            self.assertFalse(self.manifest()['packs'])
        self.claude('b', ['附件用表格。现在恢复自动发送双周报。', '收到。'], start=60)
        Model.override['distill']['body'] = claim + '\n\n' + current
        self.build('--stage', 'p1', '--stage', 'p2')
        self.assertEqual(self.build('--stage', 'p2')['calls'], {})

    def test_full_name_in_the_window_disambiguates_the_restored_report(self):
        args = ('--since', '2026-12-02')
        for i, (declaration, name) in enumerate([('报告全名是之前月报', '之前月报'),
                                                ('文件名称为海图之前', '海图之前'),
                                                ('全称：之前月报', '之前月报'),
                                                ('报告全名是“之前月报”', '之前月报'),
                                                ('报告全名是‘之前月报’', '之前月报'),
                                                ('报告全名是"之前月报"', '之前月报'),
                                                ('报告全名是「之前月报」', '之前月报'),
                                                ('报告全名是《海图之前》', '海图之前')]):
            with self.subTest(declaration=declaration):
                self.library = self.dir / str(i)
                self.claude('a', [declaration + '。现在明确恢复自动发送%s。' % name, '收到。'], start=60)
                active = '已恢复自动发送%s。' % name
                Model.override['distill'] = dict(title='投递', body='- %s [s1]' % active)
                Model.override['compose'] = dict(body='- %s [N1]' % active)
                Model.override['summary'] = dict(overview=active)
                self.assertEqual(self.build(*args)['coverage'], 'complete')
                before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.library.rglob('*') if p.is_file()}
                self.assertIsNone(self.build(*args, run=False)['next_stage'])
                self.assertEqual(self.build(*args)['calls'], {})
                self.assertEqual({p: (p.read_bytes(), p.stat().st_mtime_ns) for p in before}, before)

    def test_report_title_delimiters_can_change_but_the_whole_name_must_match(self):
        self.claude('a', ['文件全称为「北岸之前」。现在明确恢复自动发送《北岸之前》。', '好。'])
        for report in ('北岸', '北岸之前月报'):
            Model.override['distill'] = dict(title='投递', body='- 已恢复自动发送%s。 [s1]' % report)
            self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        Model.override['distill'] = dict(title='投递', body='- “北岸之前”已恢复自动发送。 [s1]')
        Model.override['compose'] = dict(body='- 已恢复自动发送北岸之前。 [N1]')
        Model.override['summary'] = dict(overview='已恢复自动发送‘北岸之前’。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_declared_name_cannot_supply_a_missing_or_conditional_instruction(self):
        claim = '已恢复自动发送之前月报。'
        Model.override['distill'] = dict(title='投递', body='- %s [s1]' % claim)
        for text in ('附件改为一页。', '现在恢复自动发送之前月报吗？', '现在明确恢复自动发送月报。',
                     '恢复自动发送之前月报须等确认。', '恢复自动发送之前月报之前先核对日期。',
                     '恢复自动发送之前月报以后再检查附件。', '下周确认后再恢复自动发送之前月报。'):
            with self.subTest(text=text):
                self.claude('a', ['报告全名是之前月报。' + text, '现在明确恢复自动发送之前月报。'])
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
                self.assertFalse(self.manifest()['packs'])

    def test_restore_only_window_checks_each_claim_without_importing_the_pause(self):
        self.claude('old', ['暂停自动发送月报。窗口外的说明。现在恢复自动发送之前月报。', '好。'])
        args = ('--since', '2026-12-02')
        for name in ('之前月报', '《青栎之前》'):
            with self.subTest(name=name):
                self.library = self.dir / name
                Model.calls.clear()
                self.claude('new', ['“月报”和“%s”是两份报告。现在明确恢复自动发送月报。' % name, '好。'], start=60)
                current, extra = '已恢复自动发送月报。', '已恢复自动发送%s。' % name
                Model.override['distill'] = dict(title='投递', body='- %s%s [s1]' % (current, extra))
                result = self.build(*args, code=3)
                self.assertEqual((result['next_stage'], result['errors']), ('p2', {'invalid_answer': 1}))
                self.assertFalse(self.manifest()['packs'])
                self.assertFalse(list(self.library.rglob('*.md')))
                self.assertEqual(self.build(*args, run=False)['next_stage'], 'p2')
                Model.override['distill']['body'] = '- %s [s1]' % current
                Model.override['compose'] = dict(body='- %s [N1]' % current)
                Model.override['summary'] = dict(overview=current)
                self.assertEqual(self.build(*args)['coverage'], 'complete')
                self.assertEqual(self.build(*args)['calls'], {})
                self.assertFalse((self.library / 'sources/sessions/claude/old.jsonl').exists())
                for _, user, _ in Model.calls:
                    self.assertNotIn('窗口外的说明', user)
                for path in self.library.rglob('*.md'):
                    text = path.read_text(encoding='utf-8')
                    self.assertNotIn(extra, text)
                    self.assertNotIn('暂停', text)

    def test_a_named_restoration_needs_a_user_decision_even_without_a_prior_hold(self):
        current = '已恢复自动发送月报。'
        Model.override['distill'] = dict(title='投递', body='- %s [s1]' % current)
        for question in ('现在恢复自动发送月报吗？', '附件改为两页。', '恢复自动发送月报须等确认。'):
            with self.subTest(question=question):
                self.claude('a', [question, '现在恢复自动发送月报。'])
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        self.claude('a', ['现在恢复自动发送月报。现在明确恢复自动发送《青栎之前》。', '收到。'])
        both = current + '已恢复自动发送《青栎之前》。'
        Model.override['distill']['body'] = '- %s [s1]' % both
        Model.override['compose'] = dict(body='- %s [N1]' % both)
        Model.override['summary'] = dict(overview=both)
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_restore_cannot_borrow_an_earlier_decision_from_the_same_library(self):
        self.claude('old', ['现在明确恢复自动发送月报。窗口外标记。', '好。'])
        self.claude('new', ['附件改为两页。', '收到。'], start=60)
        self.build('--no-model')
        old = self.library / 'sources/sessions/claude/old.jsonl'
        before = old.read_bytes(), old.stat().st_mtime_ns
        Model.override['distill'] = dict(title='投递', body='- 已恢复自动发送月报。 [s1]')
        args = ('--since', '2026-12-02', '--stage', 'p2')
        self.assertEqual(self.build(*args, code=3)['next_stage'], 'p2')
        self.assertEqual(self.build(*args, run=False)['next_stage'], 'p2')
        self.assertTrue(all('窗口外标记' not in prompt for _, prompt, _ in Model.calls))
        self.assertEqual((old.read_bytes(), old.stat().st_mtime_ns), before)

    def test_restore_only_cache_rechecks_the_generated_note_not_every_source(self):
        self.claude('a', ['现在恢复自动发送月报。', '收到。'], start=60)
        self.claude('b', ['附件按部门排序。', '好。'], start=65)
        args = ('--since', '2026-12-02')
        current, extra = '已恢复自动发送月报。', '已恢复自动发送之前月报。'
        Model.override['group'] = dict(topics=[dict(title='投递', members=['s1']), dict(title='附件', members=['s2'])])
        Model.override['distill'] = lambda user: dict(title='投递', body='- %s [s1]' % current) if '月报' in user else dict(
            title='附件', body='- 附件按部门排序。 [s1]')
        self.build(*args, '--stage', 'p1', '--stage', 'p2', '--workers', 1)
        self.assertEqual(self.build(*args, '--stage', 'p2')['calls'], {})
        with mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            from library import digest
        data = self.manifest()
        notes = data['projects']['cedar']['notes']
        path, other = sorted(notes, key=lambda p: '附件' in p)
        note, stable = self.library / path, self.library / other
        stale = note.read_text(encoding='utf-8').replace(current, current + extra)
        note.write_text(stale, encoding='utf-8')
        notes[path] = digest(stale)
        (self.library / 'sources/manifest.json').write_text(json.dumps(data), encoding='utf-8')
        before = stable.read_bytes(), stable.stat().st_mtime_ns
        Model.calls.clear()
        self.assertEqual(self.build(*args, run=False)['next_stage'], 'p2')
        self.assertFalse(Model.calls)
        self.assertEqual(note.read_text(encoding='utf-8'), stale)
        Model.override['group'] = dict(topics=[dict(title='投递', note='k1', members=['s1'])])
        Model.override['distill'] = dict(skip='没有新材料')
        self.assertEqual(self.build(*args, '--stage', 'p2', code=3)['next_stage'], 'p2')
        self.assertEqual(note.read_text(encoding='utf-8'), stale)
        Model.calls.clear()
        Model.override['distill'] = dict(title='投递', body='- %s [s1]' % current)
        self.assertEqual(self.build(*args, '--stage', 'p2')['next_stage'], 'p3')
        self.assertEqual(self.stages(), ['distill'])
        self.assertNotIn('附件按部门排序', Model.calls[-1][1])
        self.assertNotIn(extra, note.read_text(encoding='utf-8'))
        self.assertEqual((stable.read_bytes(), stable.stat().st_mtime_ns), before)
        self.assertEqual(self.build(*args, '--stage', 'p2')['calls'], {})

    def test_time_words_in_a_name_do_not_hide_an_unsupported_restoration(self):
        for name in ('之前月报', '此前月报', '《青栎之前》', '青栎之前'):
            with self.subTest(name=name):
                self.library = self.dir / name
                self.claude('a', ['文件名“月报”和“%s”是两份独立的报告。暂停自动发送月报。' % name, '好。',
                                  '现在明确恢复自动发送月报。', '收到。'])
                valid = '已恢复自动发送月报。'
                extra = '已恢复自动发送%s。' % name
                history = '\n### 经过\n- 月报此前暂停发送。 [s1]'
                for text in (valid + extra, name + '已恢复自动发送。' + valid):
                    Model.override['distill'] = dict(title='投递', body='- %s [s1]' % text + history)
                    result = self.build(code=3)
                    self.assertEqual((result['next_stage'], result['errors']), ('p2', {'invalid_answer': 1}))
                    self.assertFalse((self.library / 'MEMORY.md').exists())
                Model.override['distill']['body'] = '- %s [s1]' % valid + history
                Model.override['compose'] = dict(body='- %s [N1]' % valid)
                Model.override['summary'] = dict(overview=valid)
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertEqual(self.build()['calls'], {})

    def test_literal_report_names_can_be_restored_with_their_own_evidence(self):
        for name in ('之前月报', '此前月报', '《青栎之前》', '青栎之前'):
            with self.subTest(name=name):
                self.library = self.dir / name
                self.claude('a', ['暂停自动发送%s。' % name, '好。'])
                self.claude('b', ['现在明确恢复自动发送%s。' % name, '收到。'], start=60)
                claim = '已恢复自动发送%s。' % name
                history = '\n### 经过\n- 暂停自动发送%s。 [s1]' % name
                Model.override['distill'] = dict(title='投递', body='- %s [s1]\n- 另见回复。 [s2]' % claim + history)
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
                Model.override['distill']['body'] = '- %s [s2]' % claim + history
                Model.override['compose'] = dict(body='- %s [N1]' % claim)
                Model.override['summary'] = dict(overview=claim)
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertIn(claim, (self.library / 'memory_summary.md').read_text(encoding='utf-8'))
                self.assertEqual(self.build()['calls'], {})

    def test_cached_restore_with_an_extra_title_reopens_only_the_bad_note(self):
        self.claude('a', ['暂停自动发送月报。', '好。', '现在明确恢复自动发送月报。', '收到。'])
        current, extra = '已恢复自动发送月报。', '已恢复自动发送之前月报。'
        Model.override['distill'] = dict(title='投递', body='- %s [s1]\n### 经过\n- 月报此前暂停发送。 [s1]' % current)
        self.build('--stage', 'p1', '--stage', 'p2')
        with mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            from library import digest
        data = self.manifest()
        notes = data['projects']['cedar']['notes']
        path, = notes
        note = self.library / path
        stale = note.read_text(encoding='utf-8').replace(current, current + extra)
        note.write_text(stale, encoding='utf-8')
        notes[path] = digest(stale)
        (self.library / 'sources/manifest.json').write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(self.build(run=False)['next_stage'], 'p2')
        self.assertEqual(note.read_text(encoding='utf-8'), stale)
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertNotIn(extra, note.read_text(encoding='utf-8'))
        self.assertEqual(self.build()['calls'], {})

    def test_a_name_clarifies_the_object_but_does_not_grant_permission(self):
        for name in ('之前月报', '《青栎以后》', '之前需求月报'):
            with self.subTest(name=name):
                self.library = self.dir / name
                self.claude('a', ['“月报”和“%s”是不同报告。暂停自动发送月报。' % name, '好。'])
                both = '已恢复自动发送月报。已恢复自动发送%s。' % name
                Model.override['distill'] = dict(title='投递', body='- %s [s2]\n### 经过\n- 月报此前暂停发送。 [s1]' % both)
                Model.override['compose'] = dict(body='- %s [N1]' % both)
                Model.override['summary'] = dict(overview=both)
                for suffix in ('', '恢复自动发送%s之前须等确认。' % name, '现在恢复自动发送%s吗？' % name):
                    self.claude('b', ['现在恢复自动发送月报。' + suffix, '好。'], start=60)
                    self.assertEqual(self.build(code=3)['next_stage'], 'p2')
                self.claude('b', ['现在恢复自动发送月报。现在恢复自动发送%s。' % name, '好。'], start=60)
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertEqual(self.build()['calls'], {})

    def test_an_explicit_title_in_history_wins_over_a_possible_time_word(self):
        for name in ('之前月报', '此前月报', '月报之前'):
            with self.subTest(name=name):
                self.claude('a', ['文件名“月报”和“%s”是两份独立的报告。暂停自动发送月报。' % name,
                                  '好。', '现在恢复自动发送月报。', '收到。'])
                Model.override['distill'] = dict(title='投递', body='- 已恢复自动发送月报。 [s1]\n'
                                                 '### 经过\n- %s暂停发送。 [s1]' % name)
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')

    def test_one_matching_restoration_cannot_back_a_second_object_on_the_same_line(self):
        self.claude('a', ['暂停自动发送周报。', '好。', '现在恢复自动发送周报。', '收到。'])
        Model.override['distill'] = dict(title='投递', body='- 已恢复自动发送周报。已恢复自动发送双周报。 [s1]\n'
                                         '### 经过\n- 暂停自动发送周报。 [s1]')
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        self.assertFalse(self.manifest()['packs'])
        self.claude('a', ['暂停自动发送周报。', '好。', '现在恢复自动发送周报。现在恢复自动发送双周报。', '收到。'])
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_longer_name_cannot_supply_the_missing_hold_on_a_shorter_name(self):
        self.claude('a', ['暂停自动发送纪要。', '好。'])
        for claim in ('暂停自动发送会议纪要', '会议纪要暂停发送', '会议纪要暂停'):
            Model.override['distill'] = dict(title='投递', body='- %s。 [s1]' % claim)
            self.assertEqual(self.build(code=3)['next_stage'], 'p2')
            self.assertFalse(self.manifest()['packs'])
        Model.override['distill']['body'] = '- 纪要暂停发送。 [s1]'
        self.assertEqual(self.build()['coverage'], 'complete')

    def test_the_same_named_hold_can_be_written_with_the_object_first(self):
        self.claude('a', ['暂停自动发送周报。', '好。'])
        for claim in ('周报暂停', '周报暂缓发送', '周报停止发送'):
            with self.subTest(claim=claim):
                self.library = self.dir / claim
                Model.override['distill'] = dict(title='投递', body='- %s。 [s1]' % claim)
                Model.override['compose'] = dict(body='- 暂停自动发送周报。 [N1]')
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertEqual(self.build()['calls'], {})

    def test_restoring_another_target_or_quoting_a_restoration_does_not_lift_the_hold(self):
        for later in ('现在恢复自动发送周报。', '现在恢复自动发送日报吗？',
                      '<pasted_content>现在恢复自动发送日报。</pasted_content>', '恢复自动发送日报须等确认。'):
            with self.subTest(later=later):
                self.claude('a', ['暂停自动发送日报。', '好。', later, '现在恢复自动发送日报。'])
                Model.override['distill'] = dict(title='投递', body='- 日报已恢复自动发送。 [s1]\n'
                                                 '### 经过\n- 暂停自动发送日报。 [s1]')
                self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        self.claude('a', ['暂停自动发送日报。', '好。', '现在恢复自动发送日报。', '收到。'])
        self.assertEqual(self.build()['coverage'], 'complete')

    def test_a_second_hold_after_a_restoration_takes_effect_before_an_unrelated_question(self):
        self.claude('a', ['暂停自动发送日报。', '收到。', '现在恢复自动发送日报。', '好。',
                          '暂停自动发送日报。', '收到。', '附件呢？', '已备好。'])
        Model.override['distill'] = dict(title='日报', body='- 日报已恢复自动发送。 [s1]\n'
                                         '### 经过\n- 暂停自动发送日报。 [s1]')
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        Model.override['distill'] = dict(title='日报', body='- 日报暂时不发送。 [s1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_different_restoration_does_not_override_a_short_hold_with_known_context(self):
        self.claude('a', ['允许自动发送日报。', '好。', '先别发。', '收到。', '现在恢复自动发送周报。', '好的。'])
        Model.override['distill'] = dict(title='投递', body='- 允许自动发送日报。 [s1]\n'
                                         '- 周报已恢复自动发送。 [s1]\n### 经过\n- 之前暂停。 [s1]')
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        Model.override['distill']['body'] = '- 日报暂停发送。 [s1]\n- 周报已恢复自动发送。 [s1]'
        self.assertEqual(self.build()['coverage'], 'complete')

    def test_same_thread_holds_are_checked_per_named_target(self):
        self.claude('a', ['暂停自动发送日报。', '明白。', '暂停自动发送周报。', '收到。'])
        Model.override['distill'] = dict(title='报告', body='- 周报暂停发送。 [s1]')
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')
        Model.override['distill']['body'] += '\n- 日报暂停发送。 [s1]'
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_button_label_is_not_a_change_to_delivery_permission(self):
        self.claude('a', ['暂停发送按钮改成蓝色。', '收到。'])
        Model.override['distill'] = dict(title='按钮', body='- 把投递控制按钮改成蓝色。 [s1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_the_opening_hold_must_survive_before_the_rest_of_a_long_message(self):
        self.claude('a', ['暂停自动发送日报。' + '保留版式' * 700, '收到。'])
        Model.override['distill'] = dict(title='日报', body='- 保留版式。 [s1]')
        result = self.build('--budget', 8000, '--max-calls', 1, code=3)
        self.assertIn('暂停自动发送日报', Model.calls[-1][1])
        self.assertEqual(result['errors'], {'invalid_answer': 1})
        topic, = self.manifest()['projects']['cedar']['distill']['topics']
        self.assertNotIn('cursor', topic)
        self.assertNotIn('draft', topic)
        Model.override['distill'] = dict(title='日报', body='- 日报暂停发送。 [s1]\n- 保留版式。 [s1]')
        self.assertEqual(self.build('--budget', 16000)['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_checkpoint_inside_the_directive_replays_the_whole_clause(self):
        self.claude('a', ['保留原版式。', '好。'])
        Model.override['distill'] = dict(title='日报', body='- ' + '版式' * 1450 + ' [s1]')
        self.build('--stage', 'p1', '--stage', 'p2')
        self.claude('b', ['暂停自动发送日报。附件保留原版式。', '收到。'], start=60)
        self.build('--no-model')
        with mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            from library import Library
            from refine import materials, note_input
        library = Library(self.library)
        item, = materials(library, set())['cedar']
        path, = library.projects['cedar']['notes']
        topic = dict(title='日报规则', members=[item['key']])
        full = note_input('cedar', {item['key']: item}, topic, library.text(path), 120000)[0]
        # 用真实材料的字节数把断点放在“发送”中间，不依赖头部格式或固定偏移。
        budget = len(full[:full.index('发送日报') + 1].encode())
        Model.override['distill'] = dict(title='日报', body='- 保留原版式。 [S1][s1]')
        self.build('--stage', 'p2', '--budget', budget, '--max-calls', 2, code=3)
        self.assertTrue(Model.calls[-1][1].endswith('暂停自动发'))
        Model.override['distill'] = lambda text: dict(title='日报', body=(
            '- 日报暂停发送。 [S1][s1]' if '暂停自动发送日报。' in text else '- 保留原版式。 [S1][s1]'))
        self.build('--stage', 'p2', '--budget', 16000)
        self.assertIn('暂停自动发送日报。', Model.calls[-1][1])
        self.assertEqual(Model.calls[-1][1].count('附件保留原版式'), 1)
        self.assertEqual(len(self.manifest()['packs']), 2)

    def test_shared_topic_resumes_with_the_unresolved_correction_and_its_original_source(self):
        self.claude('a', ['允许发送日报，附件用汇总表。', '好。', '先别发。', '收到。'])
        self.claude('b', ['保留版式。' + '附件' * 1390, '知道了。'], start=60)
        Model.override['group'] = dict(topics=[dict(title='投递', members=['s1', 's2']),
                                               dict(title='附件', members=['s1'])])
        def answer(text):
            if '主题：附件' in text:
                return dict(title='附件', body='- 用汇总表。 [s1]')
            if '===== s2' not in text:
                return dict(title='投递', body='- 生成日报。 [s1]')
            claim = '日报暂停发送。' if '先别发' in text else '生成日报。'
            return dict(title='投递', body='- %s [S1]\n- 保留版式。 [s2]' % claim)
        Model.override['distill'] = answer
        self.build('--budget', 8000, '--max-calls', 3, '--workers', 1, code=3)
        topic, = self.manifest()['projects']['cedar']['distill']['topics']
        self.assertEqual(topic['cursor'], [1, 0])
        self.assertNotIn('s:claude:a', self.manifest()['packs'])
        Model.calls.clear()
        self.assertEqual(self.build('--budget', 16000)['coverage'], 'complete')
        self.assertEqual(self.stages(), ['distill', 'compose', 'summary'])
        self.assertIn('先别发', Model.calls[0][1])
        self.assertIn('m3 2026-12-01T09:02:00Z', Model.calls[0][1])
        self.assertNotIn('允许发送日报，附件用汇总表', Model.calls[0][1])
        self.assertLessEqual(len(Model.calls[0][1].encode()), 16000)
        self.assertEqual(len(self.manifest()['packs']), 2)
        self.assertEqual(self.build()['calls'], {})

    def legacy_delivery_pack(self):
        with mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            from library import digest
            from refine import message_line, transcript
        data = self.manifest()
        header = transcript('s', data['sessions']['claude:send'], [])
        text = '\n'.join(message_line(row) for row in self.rows('send'))
        data['packs']['s:claude:send'] = digest([header, text, None])
        data.pop('waiting_sources', None)
        (self.library / 'sources/manifest.json').write_text(json.dumps(data), encoding='utf-8')

    def test_completed_pack_from_before_the_withdrawal_check_is_reexamined(self):
        entry = self.initial_delivery()
        self.claude('send', ['允许自动发送日报。月末等财务确认。', '好的。', '先别发。', '收到。'])
        self.build('--no-model')
        self.legacy_delivery_pack()
        before = entry.read_bytes(), entry.stat().st_mtime_ns
        self.assertEqual(self.build(run=False)['next_stage'], 'p2')
        self.assertEqual((entry.read_bytes(), entry.stat().st_mtime_ns), before)
        self.assertEqual(self.build('--stage', 'p3')['coverage'], 'partial')
        self.assertNotIn('允许自动发送日报', entry.read_text(encoding='utf-8'))
        self.assertFalse(Model.calls)
        self.assertEqual(self.build(code=3)['next_stage'], 'p2')

    def test_a_verified_pause_in_a_completed_legacy_note_needs_no_new_call(self):
        self.claude('send', ['允许自动发送日报。', '好。', '先别发。', '收到。'])
        Model.override['distill'] = dict(title='日报', body='- 暂停发送日报。 [s1]\n### 经过\n- 之前允许发送。 [s1]')
        Model.override['compose'] = dict(body='- 暂停发送日报。 [N1]')
        self.build()
        self.legacy_delivery_pack()
        self.assertEqual(self.build(run=False)['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_saved_short_hold_must_still_match_the_report_and_its_permission(self):
        self.claude('send', ['允许自动发送日报。', '好。', '先别发。', '收到。'])
        Model.override['distill'] = dict(title='日报', body='- 日报暂停发送。 [s1]')
        Model.override['compose'] = dict(body='- 日报暂停发送。 [N1]')
        self.build()
        with mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            from library import digest
            from refine import message_line, transcript
        data = self.manifest()
        state = data['projects']['cedar']
        path, = state['notes']
        note = self.library / path
        original = note.read_text(encoding='utf-8')
        lines = [message_line(row) for row in self.rows('send')]
        header = transcript('s', data['sessions']['claude:send'], [])
        plan = digest(['withdrawal-v1', digest([header, '\n'.join(lines), None]), lines[2]])
        for version, claim in ((3, '周报暂停发送'), (3, '日报暂停发送。 [S1]\n- 日报的原许可仍然有效'),
                               (3, '日报暂停发送'), (4, '工作日报暂停发送'), (4, '日报暂停发送'),
                               (5, '日报暂停发送。 [S1]\n- 已恢复自动发送周报'), (5, '日报暂停发送')):
            with self.subTest(version=version, claim=claim):
                data['packs']['s:claude:send'] = digest(['withdrawal-v%d' % version, plan])
                saved = original.replace('日报暂停发送', claim)
                note.write_text(saved, encoding='utf-8')
                state['notes'][path] = state['composed'][path] = digest(saved)
                (self.library / 'sources/manifest.json').write_text(json.dumps(data), encoding='utf-8')
                expected = None if saved == original else 'p2'
                self.assertEqual(self.build(run=False)['next_stage'], expected)
                self.assertEqual(note.read_text(encoding='utf-8'), saved)
        self.assertEqual(self.build()['calls'], {})

    def test_rechecking_an_old_note_brings_back_the_cited_restoration_sentence(self):
        self.claude('send', ['暂停自动发送周报。', '好。'])
        self.claude('later', ['附件用表格。现在恢复自动发送周报。', '收到。'], start=60)
        Model.override['distill'] = dict(title='投递', body='- 已恢复自动发送周报。 [s2]\n'
                                         '### 经过\n- 暂停自动发送周报。 [s1]')
        self.build('--stage', 'p1', '--stage', 'p2')
        self.legacy_delivery_pack()
        with mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            from library import digest
        data = self.manifest()
        notes = data['projects']['cedar']['notes']
        path, = notes
        note = self.library / path
        original = note.read_text(encoding='utf-8')
        wrong = original.replace('恢复自动发送周报', '恢复自动发送双周报').replace('### 经过\n', '')
        note.write_text(wrong, encoding='utf-8')
        notes[path] = digest(wrong)
        (self.library / 'sources/manifest.json').write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(self.build(run=False)['next_stage'], 'p2')
        Model.calls.clear()
        Model.override['distill']['body'] = Model.override['distill']['body'].replace('[s2]', '[S2]')
        self.build('--stage', 'p2')
        self.assertEqual(self.stages(), ['group', 'distill'])
        self.assertIn('[S2] （m1 2026-12-02T09:00:00Z）[用户] 现在恢复自动发送周报。', Model.calls[-1][1])
        self.assertNotIn('附件用表格', Model.calls[-1][1])
        self.assertEqual(note.read_text(encoding='utf-8'), original)
        self.assertEqual(self.build('--stage', 'p2')['calls'], {})

    def test_rechecking_a_legacy_pack_does_not_skip_remaining_topics_after_one_repair(self):
        self.initial_delivery()
        self.claude('send', ['允许自动发送日报。月末等财务确认。', '好。', '先别发。', '收到。'])
        self.build('--no-model')
        self.legacy_delivery_pack()
        Model.override['group'] = dict(topics=[dict(title='投递', note='k1', members=['s1']),
                                               dict(title='月末', members=['s1'])])
        Model.override['distill'] = dict(title='投递', body='- 暂停发送。 [s1]\n- 月末等财务确认。 [s1]')
        self.build('--stage', 'p2', '--max-calls', 2, '--workers', 1, code=3)
        self.assertEqual(self.build('--stage', 'p2', run=False)['next_stage'], 'p2')
        Model.override['distill'] = dict(title='月末', body='- 月末等财务确认。 [s1]')
        Model.calls.clear()
        self.build('--stage', 'p2')
        self.assertEqual(self.stages(), ['distill'])
        self.assertNotIn('distill', self.manifest()['projects']['cedar'])
        self.assertEqual(len(list((self.library / 'notes').rglob('*.md'))), 2)

    def test_card_omission_cannot_hide_a_direct_withdrawal(self):
        self.claude('long', ['允许自动发送日报。' + LONG, '好。', '先别发。', '收到。'])
        Model.override['extract'] = dict(sessions=[dict(id='s1', events=[
            dict(type='decision', text='用户允许自动发送日报。', refs=['m1'])])])
        Model.override['distill'] = dict(title='日报', body='- 允许自动发送日报。 [s1]')
        result = self.build(code=3)
        self.assertEqual(result['next_stage'], 'p2')
        self.assertIn('先别发', next(body for stage, body, _ in Model.calls if stage == 'distill'))
        self.assertFalse(self.manifest()['packs'])
        Model.override['distill'] = dict(title='日报', body='- 暂停发送。 [s1]')
        self.assertNotIn('p1', self.build()['calls'])

    def test_a_shared_source_only_needs_its_withdrawal_in_the_relevant_topic(self):
        self.claude('one', ['日报附汇总表。允许自动发送日报。', '好。', '先别发。', '收到。'])
        self.claude('two', ['附件不用明细表。', '知道了。'], start=30)
        Model.override['group'] = dict(topics=[dict(title='投递', members=['s1']),
                                               dict(title='附件', members=['s1', 's2'])])
        def answer(text):
            if '主题：投递' in text:
                return dict(title='投递', body='- 暂停发送。 [s1]')
            return dict(title='附件', body='- 只附汇总表。 [s1][s2]')
        Model.override['distill'] = answer
        self.build('--max-calls', 2, '--workers', 1, code=3)
        self.assertNotIn('s:claude:one', self.manifest()['packs'])
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(len(self.manifest()['packs']), 2)
        self.assertEqual(len(list((self.library / 'notes').rglob('*.md'))), 2)
        self.assertEqual(self.build()['calls'], {})

    def test_resume_does_not_advance_past_a_missing_pause_or_lose_it_in_a_later_draft(self):
        self.claude('a', ['允许自动发送日报。', '好。', '先别发。', '明白。'])
        self.claude('b', ['汇总表只写数字。' + '附件' * 1380, '好。'], start=60)
        Model.override['distill'] = dict(title='日报', body='- 允许自动发送日报。 [s1]')
        result = self.build('--budget', 8000, '--max-calls', 3, code=3)
        self.assertEqual(result['errors'], {'invalid_answer': 1})
        topic, = self.manifest()['projects']['cedar']['distill']['topics']
        self.assertNotIn('cursor', topic)
        self.assertNotIn('draft', topic)
        Model.override['distill'] = dict(title='日报', body='- 日报暂停发送。 [s1]')
        self.build('--stage', 'p2', '--budget', 8000, '--max-calls', 1, code=3)
        self.assertIn('先别发', Model.calls[-1][1])
        Model.override['distill'] = dict(title='日报', body='- 允许自动发送日报。 [S1]\n- 附件只写数字。 [s2]')
        self.assertEqual(self.build('--stage', 'p2', '--budget', 16000, code=3)['errors'], {'invalid_answer': 1})
        self.assertIn('日报暂停发送', Model.calls[-1][1])
        self.assertFalse(self.manifest()['packs'])
        self.assertFalse(list((self.library / 'notes').rglob('*.md')))
        Model.override['distill']['body'] = '- 日报暂停发送。 [S1]\n- 附件只写数字。 [s2]'
        self.assertEqual(self.build('--budget', 16000)['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_missing_pause_blocks_the_last_shared_topic_even_after_reopen(self):
        self.claude('a', ['日报附汇总表。允许自动发送日报。', '收到。', '先别发。', '好。'])
        self.claude('b', ['附件不用明细表。', '知道了。'], start=60)
        Model.override['group'] = dict(topics=[dict(title='附件', members=['s1', 's2']),
                                               dict(title='投递', members=['s1'])])
        Model.override['distill'] = lambda text: (
            dict(title='附件', body='- 附件只放汇总表。 [s1][s2]') if '主题：附件' in text
            else dict(title='投递', body='- 日报照旧处理。 [s1]'))
        failed = self.build('--workers', 1, code=3)
        self.assertEqual(failed['errors'], {'invalid_answer': 1})
        self.assertNotIn('s:claude:a', self.manifest()['packs'])
        self.assertEqual(len(list((self.library / 'notes').rglob('*.md'))), 1)
        Model.calls.clear()
        Model.override['distill'] = dict(title='投递', body='- 暂停发送。 [s1]')
        self.assertEqual(self.build('--budget', 16000)['coverage'], 'complete')
        self.assertEqual(self.stages(), ['distill', 'compose', 'summary'])
        self.assertEqual(self.build()['calls'], {})

    def test_a_stale_delivery_topic_cannot_pass_its_correction_to_the_attachment_topic(self):
        self.claude('a', ['允许自动发送日报，附件只放汇总表。', '好。', '先别发。', '明白。'])
        self.claude('b', ['不附明细表。', '知道了。'], start=60)
        Model.override['group'] = dict(topics=[dict(title='投递', members=['s1']),
                                               dict(title='附件', members=['s1', 's2'])])
        Model.override['distill'] = lambda text: (
            dict(title='附件', body='- 附件只放汇总表。 [s1][s2]') if '主题：附件' in text
            else dict(title='投递', body='- 允许自动发送日报。 [s1]'))
        self.assertEqual(self.build('--workers', 1, code=3)['next_stage'], 'p2')
        note, = (self.library / 'notes').rglob('*.md')
        self.assertIn('只放汇总表', note.read_text(encoding='utf-8'))
        self.assertNotIn('允许自动发送', note.read_text(encoding='utf-8'))
        Model.override['distill'] = dict(title='投递', body='- 暂停发送。 [s1]')
        Model.calls.clear()
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertIn('主题：投递', Model.calls[0][1])
        self.assertEqual(self.stages(), ['distill', 'compose', 'summary'])

    def test_another_named_delivery_in_a_shared_source_remains_separate(self):
        self.claude('a', ['允许自动发送日报和周报。', '好。', '暂停自动发送日报。', '了解。'])
        self.claude('b', ['周报周五发出。', '收到。'], start=60)
        Model.override['group'] = dict(topics=[dict(title='周报', members=['s1', 's2']),
                                               dict(title='日报', members=['s1'])])
        Model.override['distill'] = lambda text: (
            dict(title='周报', body='- 允许自动发送周报。 [s1][s2]') if '主题：周报' in text
            else dict(title='日报', body='- 暂停发送日报。 [s1]'))
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(len(list((self.library / 'notes').rglob('*.md'))), 2)
        self.assertEqual(self.build()['calls'], {})

    def test_a_shared_source_can_grant_the_longer_name_and_hold_the_shorter_one(self):
        self.claude('a', ['允许自动发送双周报。', '好。', '暂停自动发送周报。', '明白。'])
        self.claude('b', ['双周报只发给组内。', '好。'], start=60)
        Model.override['group'] = dict(topics=[dict(title='双周报', members=['s1', 's2']),
                                               dict(title='周报', members=['s1'])])
        Model.override['distill'] = lambda text: (
            dict(title='双周报', body='- 允许自动发送双周报。 [s1][s2]') if '主题：双周报' in text
            else dict(title='周报', body='- 暂停自动发送周报。 [s1]'))
        self.assertEqual(self.build('--workers', 1)['coverage'], 'complete')
        self.assertEqual(len(self.manifest()['projects']['cedar']['notes']), 2)
        self.assertEqual(self.build()['calls'], {})

    def existing_topics(self, count):
        self.claude('a', ['每日生成日报，表格只在组内查阅。', '好的。'])
        self.build('--stage', 'p1', '--stage', 'p2')
        data = self.manifest()
        notes = data['projects']['cedar']['notes']
        first = next(iter(notes))
        content = (self.library / first).read_text(encoding='utf-8')
        with mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            from library import digest
        for i in range(1, count):
            path = 'notes/topic-%d.md' % i
            text = content.replace('日报规则', '历史主题 %d' % i)
            (self.library / path).write_text(text, encoding='utf-8')
            notes[path] = digest(text)
        (self.library / 'sources/manifest.json').write_text(json.dumps(data), encoding='utf-8')
        self.claude('b', ['更正，日报改为每周汇总。', '明白。'], start=60)
        Model.calls.clear()
        return first

    def test_grouping_keeps_existing_topics_when_the_directory_fits(self):
        # 过去 99 篇旧笔记加一条新材料就会在 8000 字节的预算下跳过分组。
        first = self.existing_topics(99)
        self.build('--stage', 'p1', '--stage', 'p2', '--budget', 8000)
        self.assertEqual(self.stages(), ['group', 'distill'])
        self.assertIn('k99 ', Model.calls[0][1])
        self.assertLessEqual(len(Model.calls[0][1].encode()), 8000)
        self.assertIn('每周汇总', (self.library / first).read_text(encoding='utf-8'))
        self.assertEqual(len(self.manifest()['projects']['cedar']['notes']), 99)

    def test_large_grouping_offers_all_new_sources_or_stops_before_writing(self):
        with mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            from refine import grouping
            from sources import Failure
        items = {str(i): dict(kind='s', entry={}, date='2026-12-01', text='核对日报及月末例外。' * 4)
                 for i in range(1500)}
        calls = mock.Mock()
        calls.ask.return_value = dict(topics=[dict(members=['s%d' % i for i in range(1, 1501)])])
        topics = grouping('日报', items, {}, None, calls, 120000)
        self.assertEqual(len(topics), 1)
        self.assertEqual(topics[0]['members'], list(items))
        self.assertLessEqual(len(calls.ask.call_args[0][2].encode()), 120000)
        with self.assertRaises(Failure) as error:
            grouping('日报', items, {}, None, calls, 8000)
        self.assertEqual(error.exception.code, 'input_too_large')
        self.assertEqual(calls.ask.call_count, 1)

    def test_default_budget_still_offers_the_last_of_1499_old_notes(self):
        with mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            from library import digest
            from refine import grouping
        notes = {'notes/%d.md' % i: '# 主题 %d\n记录每个工作日的发送安排和生成例外。\n' % i for i in range(1499)}
        old = {path: digest(text) for path, text in notes.items()}
        library, calls = mock.Mock(), mock.Mock()
        library.text.side_effect = notes.__getitem__
        calls.ask.return_value = dict(topics=[dict(note='k1499', members=['s1'])])
        items = {'s:x': dict(kind='s', entry={}, date='2026-12-01', text='暂停发送日报。')}
        topic, = grouping('Maple', items, old, library, calls, 120000)
        self.assertEqual(topic['note'], 'notes/1498.md')
        request = calls.ask.call_args[0][2]
        self.assertIn('k1499 ', request)
        self.assertLessEqual(len(request.encode()), 120000)

    def test_oversize_directory_remains_pending_until_the_budget_allows_grouping(self):
        self.existing_topics(240)
        out = self.build('--stage', 'p1', '--stage', 'p2', '--budget', 8000, code=3)
        self.assertEqual(out['errors'], {'input_too_large': 1})
        self.assertEqual(out['next_stage'], 'p2')
        self.assertNotIn('s:claude:b', self.manifest()['packs'])
        self.assertFalse(Model.calls)
        needed = int(re.search(r'(\d+) 字节', out['diagnostics'][0]['message'])[1])
        self.assertGreater(needed, 8000)
        self.build('--stage', 'p2', '--budget', needed)
        self.assertEqual(self.stages(), ['group', 'distill'])
        self.assertEqual(len(Model.calls[0][1].encode()), needed)
        self.assertEqual(len(self.manifest()['projects']['cedar']['notes']), 240)

    def test_unstarted_group_is_reconsidered_with_a_new_material_budget(self):
        self.existing_topics(2)
        self.build('--budget', 8000, '--max-calls', 1, code=3)
        self.assertEqual(self.stages(), ['group'])
        Model.calls.clear()
        self.build('--stage', 'p2', '--budget', 16000)
        self.assertEqual(self.stages(), ['group', 'distill'])

    def test_reopen_unstarted_legacy_singletons_with_existing_notes(self):
        first = self.existing_topics(99)
        self.build('--budget', 16000, '--max-calls', 1, code=3)
        data = self.manifest()
        state = data['projects']['cedar']
        # 1.19.0 的分组降级计划无预算字段，也未写入草稿。
        state['distill'] = dict(signature=state['distill']['signature'],
                                topics=[dict(note=None, title='', members=['s:claude:b'])])
        (self.library / 'sources/manifest.json').write_text(json.dumps(data), encoding='utf-8')
        Model.calls.clear()
        self.build('--stage', 'p2', '--budget', 16000)
        self.assertEqual(self.stages(), ['group', 'distill'])
        self.assertIn('每周汇总', (self.library / first).read_text(encoding='utf-8'))

    def test_material_budget_change_reuses_an_accepted_draft(self):
        self.fact('one', '首项规则。' + '资料' * 2500 + '末项规则。')
        self.build('--stage', 'p1', '--stage', 'p2', '--max-calls', 1, '--budget', 8000, code=3)
        Model.calls.clear()
        self.build('--stage', 'p2', '--budget', 32000)
        self.assertEqual(self.stages(), ['distill'])
        tail = Model.calls[0][1].partition('\n材料：\n')[-1]
        self.assertNotIn('首项规则', tail)
        self.assertIn('末项规则', tail)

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

    def test_covered_receipt_is_evidence_even_when_summary_omits_it(self):
        path = self.codex_with_summary('助手报告全部通过。')
        with path.open('a', encoding='utf-8') as handle:
            for i, text in enumerate(('sync succeeded', 'verification failed', 'build succeeded')):
                payload = dict(type='function_call_output', call_id='t%d' % i, output=text)
                handle.write(json.dumps(dict(type='response_item', timestamp='2026-12-01T09:01:1%dZ' % i, payload=payload)) + '\n')
        args = ('--stage', 'p1', '--stage', 'p2')
        self.build(*args, client='codex')
        prompt, = [body for stage, body, _ in Model.calls if stage == 'distill']
        self.assertIn('助手报告全部通过。', prompt)
        self.assertEqual(re.findall(r'\[回执\] (.+)', prompt), ['sync succeeded', 'verification failed', 'build succeeded'])
        self.assertNotIn('[助手报告] 好。', prompt)
        self.assertEqual(self.build(*args, client='codex')['calls'], {})

    def paired_receipt_source(self):
        path = self.codex_with_summary('助手报告检查通过。')
        initial = path.read_text(encoding='utf-8')

        def update(omitted):
            # 45 条各 20 字符。只有第 2、3 秒的插入项可能被省略，首尾和可见行保持不变。
            rows = []
            for second in [1, *range(2, 2 + omitted), *range(4, 48)]:
                text = 'verification failed' if second in (2, 3) else 'validation succeeded'
                payload = dict(type='function_call_output', call_id='t%d' % second, output=text)
                rows.append(dict(type='response_item', timestamp='2026-12-01T09:01:%02dZ' % second, payload=payload))
            path.write_text(initial + ''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')

        def distill(prompt):
            fact = '有回执省略，待核。' if '部分回执已省略' in prompt else '可见检查通过。'
            return dict(title='核对', body='### 当前有效\n- %s [n1][s2]' % fact)

        Model.override['distill'] = distill
        return update

    def test_paired_receipt_notice_invalidates_only_when_its_visibility_changes(self):
        update = self.paired_receipt_source()
        for omitted, changed in [(0, True), (1, True), (2, False), (0, True)]:
            with self.subTest(omitted=omitted, changed=changed):
                update(omitted)
                before = self.manifest() if self.library.exists() else None
                preview = self.build(client='codex', run=False)
                self.assertEqual(preview['pending']['p2_projects'], int(changed))
                if before is not None:
                    self.assertEqual(self.manifest(), before)
                Model.calls.clear()
                calls = self.build(client='codex')['calls']
                entry, = self.manifest()['sessions'].values()
                self.assertEqual(entry['dropped'].get('receipt', 0), omitted)
                if changed:
                    self.assertEqual(set(calls), {'p2', 'p3'})
                    prompt, = [text for stage, text, _ in Model.calls if stage == 'distill']
                    self.assertEqual('部分回执已省略' in prompt, bool(omitted))
                    self.assertEqual(prompt.count('[回执] validation succeeded'), 45)
                    self.assertNotIn('verification failed', prompt)
                else:
                    self.assertEqual(calls, {})
                self.assertEqual(self.build(client='codex')['calls'], {})

    def test_upgrading_when_the_paired_gap_has_just_disappeared(self):
        update = self.paired_receipt_source()
        update(0)
        self.build(client='codex')
        unmarked = self.manifest()['packs']
        update(1)
        self.build(client='codex')
        # 旧版同线程指纹只含可见行。有省略时已写出提示，记下的指纹仍与最初相同。
        old = self.manifest()
        old['packs'] = unmarked
        (self.library / 'sources/manifest.json').write_text(json.dumps(old), encoding='utf-8')
        update(0)
        self.assertEqual(self.build(client='codex', run=False)['next_stage'], 'p2')
        self.assertEqual(self.manifest(), old)
        self.assertEqual(self.build('--no-model', client='codex')['next_stage'], 'p2')
        self.assertIn('p2', self.build('--stage', 'p2', '--stage', 'p3', client='codex')['calls'])
        self.assertEqual(self.build(client='codex')['calls'], {})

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
        Model.override['distill'] = dict(title='周报', body='- 暂停发送样张。 [s2]\n### 经过\n- 原摘要记载周五发布。 [n1]')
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
        Model.override['distill'] = dict(title='样张', body='- 暂停发送，改为只保存本地。 [s2]\n'
                                         '### 经过\n- 据摘要原计划周五发布。 [n1]')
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
