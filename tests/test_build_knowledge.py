"""用隔离库和本地模型替身核对 P3 的引用、范围、恢复与人工维护。"""
import json
import os
import re
import subprocess
import sys
import unittest
from unittest import mock

from tests import test_build as fixture
from tests.test_build_distill import NoteBuildFixture
from tests.test_xmemory_status import status

Model = fixture.Model


class KnowledgeTests(NoteBuildFixture):

    def test_delivery_label_does_not_replace_the_recipient_in_the_quoted_permission(self):
        grant = '生成后允许自动把预览件只发给值班组。'
        self.claude('a', [grant, '知道了。'])
        Model.override['distill'] = dict(title='投递', body='### 当前有效\n- **预览件投递（2026-12-01）**：用户明确“%s” [s1]' % grant)
        for wrong in ('生成后允许自动把预览件只发给外协。', '**预览件投递**：生成后允许自动把预览件只发给外协。'):
            Model.override['compose'] = dict(body='- %s [N1]' % wrong)
            self.assertEqual(self.build(code=3)['errors'], {'invalid_answer': 1})
            self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override['compose'] = dict(body='- %s [N1]' % grant)
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertIn(grant, self.read())
        self.assertEqual(self.build()['calls'], {})

    def test_delivery_targets_come_from_the_statement_not_its_label_or_quotes(self):
        with mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
            from knowledge import delivery_targets
        label = '- **预览件投递暂停（2026-12-06）**：用户要求'
        self.assertEqual(delivery_targets(label + '“先别发”。'), (set(), set()))
        self.assertEqual(delivery_targets(label + '“暂停发送周报”。'), ({'周报'}, set()))
        self.assertEqual(delivery_targets('暂停发送“之前周报”。'), ({'之前周报'}, set()))
        self.assertEqual(delivery_targets('投递权限（2026-12-01）：用户明确授权“生成后允许自动把预览件只发给值班组。”'),
                         (set(), {'值班组'}))
        self.assertEqual(delivery_targets('允许发送《周报：允许投递样例》。'), (set(), {'周报：允许投递样例'}))

    def test_action_labels_leave_the_delivery_target_to_the_statement(self):
        with mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
            from knowledge import delivery_targets
        for colon in ('：', ':'):
            with self.subTest(colon=colon):
                for label, body in [('允许发送', '日报允许自动发送'), ('**允许发送**', '用户明确“允许发送日报”'),
                                    ('允许自动投递范围', '允许发送日报'), ('投递安排', '日报的发送许可仍有效')]:
                    self.assertEqual(delivery_targets(label + colon + body), (set(), {'日报'}))
                for label, body in [('**暂停发送**', '用户要求“暂停发送日报”'), ('暂停投递范围', '日报暂停发送')]:
                    self.assertEqual(delivery_targets(label + colon + body), ({'日报'}, set()))
                for name in ('北区' + colon + '允许外发名单', '南区范围' + colon + '可自动发送清单',
                             '北区投递范围' + colon + '允许外发名单', '允许南区投递范围' + colon + '允许外发名单'):
                    self.assertEqual(delivery_targets('投递安排：' + name + '的发送许可仍然有效'), (set(), {name}))
                    self.assertEqual(delivery_targets('**允许发送**: 允许发送' + name), (set(), {name}))

    def test_action_labels_accept_matching_objects_only_and_reuse_the_chapter(self):
        for action, attribution, rejected in [('允许发送', '用户明确', 'p3'), ('暂停发送', '用户要求', 'p2')]:
            with self.subTest(action=action):
                self.library = self.dir / action
                self.claude('a', [action + '日报。'])
                line = '- **%s**：%s“%s日报”。 [s1]' % (action, attribution, action)
                chapter = '- %s日报。 [N1]' % action
                Model.override['distill'] = dict(title='投递', body=line.replace('日报', '周报') if rejected == 'p2' else line)
                Model.override['compose'] = dict(body=chapter.replace('日报', '周报') if rejected == 'p3' else chapter)
                self.assertEqual(self.build(code=3)['next_stage'], rejected)
                self.assertFalse((self.library / 'MEMORY.md').exists())
                Model.override['distill']['body'] = line
                Model.override['compose']['body'] = chapter
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertIn(chapter, self.read())
                self.assertIsNone(self.build(run=False)['next_stage'])
                self.assertEqual(self.build()['calls'], {})

    def test_colon_after_delivery_keeps_the_full_name_in_new_and_cached_chapters(self):
        for i, (name, wrong) in enumerate([('北区：允许外发名单', '南区：允许外发名单'),
                                           ('东站:可自动发送清单', '西站:可自动发送清单')]):
            with self.subTest(name=name):
                self.library = self.dir / ('library-%d' % i)
                self.claude('a', ['报告全名是%s。另一份报告全名是%s。只准发前一份。允许发送%s。' % (name, wrong, name)])
                Model.override['distill'] = dict(title='清单', body='### 当前有效\n- 允许发送%s。 [s1]' % name)
                Model.override['compose'] = dict(body='- 允许发送%s。 [N1]' % wrong)
                self.assertEqual(self.build(code=3)['errors'], {'invalid_answer': 1})
                self.assertFalse((self.library / 'MEMORY.md').exists())
                Model.override['compose'] = dict(body='- 投递安排：允许发送%s。 [N1]' % name)
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertIn(name, self.read())
                self.assertEqual(self.build()['calls'], {})
                # 旧版已发布到加工库的错误章节也需要重新核对，预览不改原文。
                old = self.read().replace('允许发送' + name, '允许发送' + wrong)
                self.write('MEMORY.md', old)
                self.assertEqual(self.build(run=False)['next_stage'], 'p3')
                self.assertEqual(self.read(), old)

    def test_colon_in_a_named_target_cannot_start_a_second_action(self):
        with mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
            from knowledge import delivery_targets
        for title in ('北区：允许外发名单', '北区:恢复自动发送名单', '北区：东站：允许发送名单'):
            with self.subTest(title=title):
                self.assertEqual(delivery_targets('投递安排：允许发送%s。' % title)[1], {title})
                self.assertEqual(delivery_targets('暂停发送%s。' % title)[0], {title})
                self.assertEqual(delivery_targets('%s的发送许可仍有效。' % title)[1], {title})

    def test_conflicting_permission_inside_a_single_claim_is_not_published(self):
        self.claude('a', ['之前允许投递日报，现在暂停发送。', '明白。'])
        Model.override['compose'] = dict(body='- 原授权依然有效，但暂停自动发送。 [N1]')
        result = self.build(code=3)
        self.assertEqual(result['errors'], {'invalid_answer': 1})
        self.assertEqual(result['retries'], {'p3': 1})
        self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override['compose'] = dict(body='- 自动发送暂停，等另行确认。 [N1]')
        Model.override['summary'] = dict(overview='投递暂停。', focus=[dict(
            text='暂停自动投递，但原许可仍有效。', projects=['P1'])])
        result = self.build('--stage', 'p3', code=3)
        self.assertEqual(result['errors'], {'invalid_answer': 1})
        self.assertFalse((self.library / 'memory_summary.md').exists())
        Model.override['summary'] = dict(overview='投递已暂停，等待用户明确恢复。')
        self.assertEqual(self.build('--stage', 'p3')['calls'], dict(p3=1))
        self.assertIn('投递已暂停', self.read('memory_summary.md'))

    def read(self, path='MEMORY.md'):
        return (self.library / path).read_text(encoding='utf-8')

    def write(self, path, text):
        (self.library / path).write_text(text, encoding='utf-8')

    def note(self, project):
        manifest = self.manifest()
        path = next(iter(manifest['projects'][project]['notes']))
        return path, 'N%d' % manifest['numbers'][path]

    def two_projects(self):
        self.claude('a', ['日报工作日生成。', '好的。'])
        self.claude('b', ['周报每周五生成。', '明白。'], project=fixture.BIRCH, start=60)

    def permission_then_hold(self):
        self.claude('a', ['允许自动投递日报。', '收到。'])
        Model.override['compose'] = dict(body='### 投递\n- 允许自动投递日报。 [N1]', hook='可自动投递', keywords=['免审直发'])
        Model.override['summary'] = dict(overview='日报可自动投递。', focus=[dict(text='照常投递', projects=['P1'])])
        self.build()
        self.claude('b', ['暂停投递日报。', '收到。'], start=60)
        Model.override['compose'] = dict(body='### 投递\n- 暂停投递日报。 [N1]\n### 已失效\n'
                                        '- 2026-12-02：允许自动投递日报 → 暂停投递日报 [N1]')
        Model.override['summary'] = dict(overview='日报暂停。')

    def test_manual_peer_headings_stay_outside_the_project(self):
        self.permission_then_hold()
        manual = '  ## Birch\n\n另一项目的人工约定。\n\n# 附录\n\n附录说明。\n'
        self.write('MEMORY.md', self.read() + manual)
        Model.calls.clear()
        self.build('--project', 'cedar')
        self.assertTrue(self.read().endswith(manual))
        self.assertIn('暂停投递日报', self.read().partition('  ## Birch')[0])
        self.assertNotRegex(str(Model.calls), 'Birch|人工约定|附录说明')

    def test_indented_model_heading_cannot_create_a_peer_section(self):
        self.claude('a', ['工作日核对日报。', '收到。'])
        Model.override['compose'] = dict(body='### 日报\n- 工作日核对日报。 [N1]\n  ## 另一项目 [N1]')
        self.assertEqual(self.build(code=3)['errors'], {'invalid_answer': 1})
        self.assertFalse((self.library / 'MEMORY.md').exists())

    def test_incomplete_and_completed_summary_never_reuse_the_old_hook(self):
        self.permission_then_hold()
        self.build('--stage', 'p1', '--stage', 'p2')
        self.build('--stage', 'p3', '--max-calls', 1, code=3)
        partial = self.read('memory_summary.md')
        self.assertNotRegex(partial, '可自动投递|免审直发|照常投递')
        self.assertIn('先核对待处理项', partial)
        self.build('--stage', 'p3')
        final = self.read('memory_summary.md')
        self.assertIn('日报暂停。', final)
        self.assertNotRegex(final, '可自动投递|免审直发|照常投递|待处理')

    def test_summary_cannot_reinstate_the_permission_just_retired(self):
        self.permission_then_hold()
        Model.override['summary'] = dict(overview='允许自动投递日报。')
        failed = self.build(code=3)
        self.assertEqual(failed['errors'], {'invalid_answer': 1})
        self.assertEqual(failed['next_stage'], 'p3')
        self.assertNotIn('允许自动投递日报', self.read('MEMORY.md').partition('### 已失效')[0])
        self.assertNotIn('允许自动投递日报', self.read('memory_summary.md'))
        self.assertIn('摘要待更新', self.read('memory_summary.md'))
        Model.override['summary'] = dict(overview='项目进展。', focus=[
            dict(text='允许自动投递日报。', projects=['P1'])])
        self.assertEqual(self.build('--stage', 'p3', code=3)['calls'], {'p3': 2})
        Model.override['summary'] = dict(overview='之前允许自动投递日报，现在暂停投递。')
        self.assertEqual(self.build('--stage', 'p3')['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_first_summary_cannot_restore_a_report_paused_before_the_first_chapter(self):
        self.claude('a', ['现在恢复自动发送周报。', '明白。', '暂停自动发送周报。', '好。'])
        self.claude('b', ['现在恢复自动发送双周报。', '好。'], start=60)
        Model.override['distill'] = dict(title='投递', body='- 暂停自动发送周报。 [s1]\n- 已恢复自动发送双周报。 [s2]')
        Model.override['compose'] = dict(body='- 暂停自动发送周报。 [N1]\n- 已恢复自动发送双周报。 [N1]',
                                         unaffected=[dict(old='已恢复自动发送双周报。', reason='两份报告独立。')])
        Model.override['summary'] = dict(overview='已恢复自动发送周报。')
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        chapter = self.read()
        self.assertNotIn('### 已失效', chapter)
        Model.calls.clear()
        for claim in ('周报已恢复自动发送', '允许自动发送周报', '周报的发送许可仍然有效'):
            Model.override['summary'] = dict(overview='周报暂停发送。', focus=[
                dict(text='cedar：%s。附件只保留汇总表。' % claim, projects=['P1'])])
            self.assertEqual(self.build(code=3)['errors'], {'invalid_answer': 1})
        Model.override['summary'] = dict(overview='此前，已恢复自动发送周报。现在暂停自动发送周报。已恢复自动发送双周报。', focus=[
            dict(text='恢复自动发送周报须等明确确认。', projects=['P1'])])
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.stages(), ['summary'] * 7)
        self.assertEqual(self.read(), chapter)
        self.assertEqual(self.build()['calls'], {})

    def test_summary_history_needs_a_time_qualifier_or_a_later_dated_pause(self):
        self.claude('a', ['现在恢复自动发送日报。', '好。', '暂停自动发送日报。', '收到。'])
        Model.override['distill'] = dict(title='投递', body='- 暂停自动发送日报。 [s1]\n### 经过\n- 已恢复自动发送日报。 [s1]')
        Model.override['compose'] = dict(body='- 暂停自动发送日报。 [N1]')
        for i, (label, later, valid) in enumerate([
                ('此前：', '现在暂停自动发送日报。', True), ('历史: ', '当前：暂停自动发送日报。', True),
                ('6月1日：', '6月2日：暂停自动发送日报。', True),
                ('2026-06-01: ', '2026-06-02: 暂停自动发送日报。', True),
                ('6月2日：', '6月1日：暂停自动发送日报。', False), ('6月2日：', '', False),
                ('6月1日：', '6月2日：暂停自动发送周报。', False),
                ('6月1日：', '6月2日：暂停自动发送日报吗？', False),
                ('6月1日：', '6月2日：如果暂停自动发送日报。', False),
                ('6月1日：', '6月1日：暂停自动发送日报。', False),
                ('6月1日：当前：', '6月2日：暂停自动发送日报。', False),
                ('本站：', '现在暂停自动发送日报。', False), ('当前：', '', False)]):
            with self.subTest(label=label, later=later):
                self.library = self.dir / str(i)
                text = label + '已恢复自动发送日报。' + later
                Model.override['summary'] = dict(overview=text, focus=[dict(text='cedar：' + text, projects=['P1'])])
                if valid:
                    self.assertEqual(self.build()['coverage'], 'complete')
                    self.assertIn(text, self.read('memory_summary.md'))
                    self.assertEqual(self.build()['calls'], {})
                else:
                    self.assertEqual(self.build(code=3)['next_stage'], 'p3')

    def test_a_delivery_comment_cannot_hide_a_restoration_in_the_next_clause(self):
        self.claude('a', ['暂停自动发送日报。生成照旧。', '收到。'])
        Model.override['distill'] = dict(title='投递', body='- 暂停自动发送日报。 [s1]')
        Model.override['compose'] = dict(body='- 暂停自动发送日报。 [N1]')
        for sep in ('，', ',', '。', '；', ';'):
            for clause in ('已恢复自动发送日报。', '日报已恢复自动发送。', '现已恢复自动发送日报。'):
                with self.subTest(sep=sep, clause=clause):
                    text = '暂停发送不影响生成' + sep + clause
                    Model.override['summary'] = dict(focus=[dict(text=text, projects=['P1'])])
                    self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        Model.override['summary'] = dict(overview='暂停发送是否落实尚未确认，已恢复自动发送日报。')
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        Model.override['summary'] = dict(overview='此前，已恢复自动发送日报。暂停发送不影响生成，日报仍暂停自动发送。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_a_report_beginning_with_a_question_word_cannot_be_restored_in_p3(self):
        self.claude('a', ['报告全名是《能否交付周报》。暂停自动发送《能否交付周报》。', '好。'])
        hold = '暂停自动发送《能否交付周报》。'
        extra = '已恢复自动发送能否交付周报。'
        Model.override['distill'] = dict(title='投递', body='- %s [s1]' % hold)
        Model.override['compose'] = dict(body='- %s [N1]\n- %s [N1]' % (hold, extra))
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        Model.override['compose'] = dict(body='- %s [N1]' % hold)
        Model.override['summary'] = dict(overview=extra)
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        Model.override['summary'] = dict(overview=hold)
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_recovery_conditions_must_not_widen_an_explicit_recipient_limit(self):
        hold, limit = '暂停自动发送日报。', '收件范围仅限编审组。'
        self.claude('a', [hold + '恢复发送后，' + limit, '好。'])
        Model.override['distill'] = dict(title='日报', body='- %s [s1]\n- %s [s1]' % (hold, limit))
        for prefix in ('恢复发送后，', '恢复后，', ''):
            with self.subTest(prefix=prefix):
                wrong = prefix + '收件范围扩大到全员。'
                Model.override['compose'] = dict(body='- %s [N1]\n- %s [N1]' % (hold, wrong))
                self.assertEqual(self.build(code=3)['next_stage'], 'p3')
                self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override['compose'] = dict(body='- %s [N1]\n- 恢复发送后，%s [N1]' % (hold, limit))
        Model.override['summary'] = dict(overview='恢复后，收件范围扩大到全员。')
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        Model.override['summary'] = dict(overview=hold + '恢复后，' + limit)
        self.assertEqual(self.build()['calls'], {'p3': 1})
        self.assertEqual(self.build()['calls'], {})

    def test_delivery_comments_do_not_change_the_report_or_grant_permission(self):
        self.claude('a', ['暂停自动发送日报。', '好。'])
        Model.override['distill'] = dict(title='日报', body='- 暂停自动发送日报。 [s1]')
        active = '- 暂停自动发送日报。 [N1]\n'
        for extra in ('暂停自动发送周报。', '暂停向工作组发送日报预览件。', '暂停自动发送《不影响生成》。',
                      '已恢复自动发送《后》。', '已恢复自动发送后勤日报。'):
            with self.subTest(extra=extra):
                Model.override['compose'] = dict(body=active + '- %s [N1]' % extra)
                self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        comments = ['暂停发送是否已经落实尚未确认。', '暂停发送不影响生成。', '暂停发送不等于停止生成。',
                    '暂停发送是否已生效？', '恢复发送后，收件范围和版本仍受原限制。']
        Model.override['compose'] = dict(body=active + '\n'.join('- %s [N1]' % c for c in comments))
        Model.override['summary'] = dict(overview='暂停自动发送日报。恢复发送后，收件范围不变。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertTrue(all(text in self.read() for text in comments))
        self.assertEqual(self.build()['calls'], {})

    def test_a_restoration_keeps_its_own_subject_next_to_a_pause(self):
        self.claude('a', ['暂停自动发送周报。', '好。'])
        self.claude('b', ['现在恢复自动发送双周报。', '好。'], start=60)
        current = '周报暂停，双周报已恢复自动发送。'
        Model.override['distill'] = dict(title='投递', body='- %s [s1][s2]' % current)
        Model.override['compose'] = dict(body='- %s [N1]' % current)
        for claim in ('周报暂停，周报已恢复自动发送。', '周报已恢复自动发送，周报暂停。'):
            Model.override['summary'] = dict(overview=claim)
            self.assertEqual(self.build(code=3)['next_stage'], 'p3')
            self.assertEqual(self.stages()[-1], 'summary')
        Model.override['summary'] = dict(overview=current)
        self.assertEqual(self.build()['calls'], {'p3': 1})
        self.assertIn(current, self.read('memory_summary.md'))
        self.assertEqual(self.build()['calls'], {})

    def test_cached_summary_disagrees_with_a_pause_even_without_an_archive(self):
        self.claude('a', ['暂停自动发送周报。', '好。'])
        Model.override['distill'] = dict(title='投递', body='- 周报暂停发送。 [s1]')
        Model.override['compose'] = dict(body='- 周报暂停发送。 [N1]')
        Model.override['summary'] = dict(overview='周报暂停发送。')
        self.build()
        with mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
            from library import digest
        data = self.manifest()
        lines = data['overview']['lines']
        stale = '已恢复自动发送周报。'
        lines[digest(['', stale])] = lines.pop(digest(['', '周报暂停发送。']))
        self.write('sources/manifest.json', json.dumps(data))
        entry = 'memory_summary.md'
        old = self.read(entry).replace('周报暂停发送。', stale) + '\n人工补记：保留印刷件。\n'
        self.write(entry, old)
        Model.calls.clear()
        self.assertEqual(self.build(run=False)['next_stage'], 'p3')
        self.assertEqual(self.read(entry), old)
        self.assertEqual(self.build()['calls'], {'p3': 1})
        self.assertEqual(self.stages(), ['summary'])
        self.assertNotIn(stale, self.read(entry))
        self.assertIn('人工补记：保留印刷件。', self.read(entry))
        self.assertEqual(self.build()['calls'], {})

    def test_separate_still_allowed_line_cannot_override_a_pause(self):
        self.claude('a', ['暂停自动发送日报。', '收到。'])
        Model.override['compose'] = dict(body='- 日报暂停发送。 [N1]\n- 原许可仍然有效。 [N1]')
        self.assertEqual(self.build(code=3)['errors'], {'invalid_answer': 1})
        self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override['compose'] = dict(body='- 日报暂停发送。 [N1]\n- 不能推断原许可仍然有效。 [N1]')
        self.assertEqual(self.build('--stage', 'p3')['coverage'], 'complete')

    def test_unaffected_cannot_reinstate_a_named_permission_for_the_paused_report(self):
        self.claude('a', ['允许发送日报和周报。', '好。', '暂停自动发送日报。', '收到。'])
        Model.override['distill'] = dict(title='投递', body='- 暂停自动发送日报。 [s1]\n- 周报的发送许可仍然有效。 [s1]')
        self.build('--stage', 'p1', '--stage', 'p2')
        for grant in ('日报的发送许可仍然有效', '日报发送许可仍然有效', '日报的投递授权依然有效',
                      '日报的原许可仍然有效', '日报原有的发送许可仍然有效'):
            with self.subTest(grant=grant):
                Model.override['compose'] = dict(body='- 日报暂停发送。 [N1]\n- %s。 [N1]' % grant,
                                                 unaffected=[dict(old=grant, reason='声称是另一项。')])
                result = self.build('--stage', 'p3', code=3)
                self.assertEqual(result['errors'], {'invalid_answer': 1})
                self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override['compose'] = dict(body='- 日报暂停发送。 [N1]\n- 周报的发送许可仍然有效。 [N1]\n'
                                         '- 不能推断日报的发送许可仍然有效。 [N1]',
                                         unaffected=[dict(old='周报的发送许可仍然有效', reason='暂停的是日报。')])
        self.assertEqual(self.build('--stage', 'p3')['coverage'], 'complete')
        self.assertIn('周报的发送许可仍然有效', self.read())
        self.assertEqual(self.build()['calls'], {})

    def test_original_permission_stays_with_its_report_when_rechecking_a_chapter(self):
        self.claude('a', ['允许发送日报和周报。', '好。', '暂停自动发送日报。', '收到。'])
        body = ('- 日报暂停发送。 [N1]\n- 周报的原许可仍然有效。 [N1]\n'
                '- 不能推断日报的原许可仍然有效。 [N1]')
        Model.override['distill'] = dict(title='投递', body=body.replace('[N1]', '[s1]'))
        Model.override['compose'] = dict(body=body, unaffected=[dict(old='周报的原许可仍然有效', reason='只暂停日报。')])
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})
        original = self.read()
        for claim in ('日报的原许可仍然有效', '日报原有的发送许可仍然有效'):
            with self.subTest(claim=claim):
                old = original.replace('周报的原许可仍然有效', claim)
                self.write('MEMORY.md', old)
                preview = self.build(run=False)
                self.assertEqual((preview['next_stage'], preview['pending']['p3_notes']), ('p3', 1))
                self.assertEqual(self.read(), old)

    def test_reopen_a_cached_named_permission_conflict_without_rewriting_the_note(self):
        self.claude('a', ['暂停自动发送日报。', '好。'])
        Model.override['distill'] = dict(title='投递', body='- 暂停自动发送日报。 [s1]')
        Model.override['compose'] = dict(body='- 日报暂停发送。 [N1]')
        self.build()
        note = self.library / self.note('cedar')[0]
        original = note.stat().st_mtime_ns, note.read_bytes()
        old = self.read().replace('- 日报暂停发送。 [N1]', '- 日报暂停发送。 [N1]\n'
                                  '- 日报发送许可仍然有效。 [N1]\n手工备注：月末等确认。')
        self.write('MEMORY.md', old)
        Model.calls.clear()
        preview = self.build(run=False)
        self.assertEqual((preview['next_stage'], preview['pending']['p3_notes']), ('p3', 1))
        self.assertEqual(self.read(), old)
        Model.override['compose']['body'] += '\n### 已失效\n- 2026-12-01：日报发送许可仍然有效 → 日报暂停发送 [N1]'
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.stages(), ['compose', 'summary'])
        self.assertEqual((note.stat().st_mtime_ns, note.read_bytes()), original)
        self.assertIn('手工备注：月末等确认。', self.read())
        self.assertNotIn('日报发送许可仍然有效', self.read().partition('### 已失效')[0])
        self.assertEqual(self.build()['calls'], {})

    def test_a_cached_conflicting_chapter_reopens_just_its_evidence_and_requires_retirement(self):
        self.claude('a', ['允许自动发送日报。', '好。', '先别发。', '收到。'])
        Model.override['distill'] = dict(title='日报', body='- 日报暂停发送。 [s1]')
        Model.override['compose'] = dict(body='- 日报暂停发送。 [N1]')
        Model.override['summary'] = dict(overview='日报暂停发送。')
        self.build()
        # 复原 1.19.0 可能保存的冲突章节、生成行归属和匹配的摘要指纹。
        with mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
            from knowledge import sections, summary_tokens
            from library import Library, digest
        prior = '- 日报暂停发送。 [N1]'
        chapter = self.read().replace(prior, prior + '\n- 原许可仍然有效。 [N1]\n人工批注：月末仍需等确认。')
        self.write('MEMORY.md', chapter)
        entry = 'memory_summary.md'
        self.write(entry, self.read(entry).replace('日报暂停发送。', '原许可仍然有效。'))
        library = Library(self.library)
        current, _ = sections(library)
        library.overview['projects'] = summary_tokens(library, current, ['cedar'], {'cedar': '2026-12-01'})
        lines = library.overview['lines']
        lines[digest(['', '原许可仍然有效。'])] = lines.pop(digest(['', '日报暂停发送。']))
        library.save()
        Model.calls.clear()
        before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.library.rglob('*') if p.is_file()}
        preview = self.build(run=False)
        self.assertEqual((preview['next_stage'], preview['pending']['p3_notes']), ('p3', 1))
        self.assertEqual(before, {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in before})
        Model.override['compose']['unaffected'] = [dict(old='原许可仍然有效。', reason='保持原许可。')]
        self.assertEqual(self.build(code=3)['errors'], {'invalid_answer': 1})
        self.assertEqual(self.read(), chapter)
        self.assertIn('待处理', self.read(entry))
        self.assertNotIn('原许可仍然有效', self.read(entry))
        Model.override['compose'] = dict(body=prior + '\n### 已失效\n- 2026-12-01：原许可仍然有效 → 日报暂停发送 [N1]')
        self.assertEqual(self.build('--stage', 'p3')['coverage'], 'complete')
        self.assertEqual(self.stages(), ['compose', 'compose', 'compose', 'summary'])
        self.assertIn('人工批注：月末仍需等确认', self.read())
        self.assertNotIn('原许可仍然有效', self.read().partition('### 已失效')[0])
        self.assertEqual(self.build()['calls'], {})

    def test_a_known_project_prefix_does_not_hide_a_retired_permission(self):
        self.permission_then_hold()
        Model.override['summary'] = dict(overview='cedar：允许自动投递日报。')
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        Model.override['summary'] = dict(overview='项目摘要。', focus=[
            dict(text='Cedar: 允许自动投递日报。', projects=['P1'])])
        self.assertEqual(self.build('--stage', 'p3', code=3)['errors'], {'invalid_answer': 1})
        Model.override['summary']['focus'][0]['text'] = 'P1 cedar：允许自动投递日报。'
        self.assertEqual(self.build('--stage', 'p3', code=3)['errors'], {'invalid_answer': 1})
        self.assertNotIn('允许自动投递日报', self.read('memory_summary.md'))
        Model.override['summary'] = dict(overview='cedar：此前允许自动投递日报，现在暂停。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def separate_report_projects(self, paused='cedar'):
        rules = {name: ('暂停' if name == paused else '允许') + '自动发送周报。'
                 for name in ('cedar', 'cedar-docs')}
        for i, (name, rule) in enumerate(rules.items()):
            self.claude('talk%d' % i, [rule, '好。'], project='/demo/' + name, start=60 * i)

        def rule(text):
            return rules[text.partition('项目：')[2].splitlines()[0]]

        Model.override['distill'] = lambda text: dict(title='周报', body='- %s [s1]' % rule(text))
        Model.override['compose'] = lambda text: dict(body='- %s [%s]' % (rule(text), Model.blocks(text)[0][0]))

    def test_cached_chapter_only_claims_permission_while_its_note_says_to_stop(self):
        self.separate_report_projects()
        other = 'cedar-docs：允许自动发送周报。'
        Model.override['summary'] = dict(focus=[dict(text=other, projects=['P1']),
                                               dict(text='cedar：暂停自动发送周报。', projects=['P2'])])
        self.build()
        with mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
            from knowledge import sections, summary_tokens
            from library import Library
        # 旧版曾只写许可，整章没有暂停句。预先匹配摘要指纹，排除普通文件更新触发的刷新。
        path, ref = self.note('cedar')
        active = '- 暂停自动发送周报。 [%s]' % ref
        stale = '- 周报的原许可仍然有效。 [%s]' % ref
        manual = '人工批注：保留纸本。'
        chapter = self.read().replace(active, stale + '\n' + manual)
        self.write('MEMORY.md', chapter)
        library = Library(self.library)
        current, _ = sections(library)
        library.overview['projects'].update(summary_tokens(library, current, ['cedar'], {'cedar': '2026-12-01'}))
        library.save()
        Model.calls.clear()
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.library.rglob('*') if p.is_file()}
        preview = self.build(run=False)
        self.assertEqual((preview['next_stage'], preview['pending']['p3_notes'], preview['pending']['p3_projects']),
                         ('p3', 1, 1))
        self.assertEqual(self.build('--project', 'cedar-docs', run=False)['coverage'], 'complete')
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in before})
        Model.override['compose'] = dict(body=stale, unaffected=[dict(old='周报的原许可仍然有效', reason='沿用旧章。')])
        self.assertEqual(self.build(code=3)['errors'], {'invalid_answer': 1})
        self.assertEqual(self.read(), chapter)
        self.assertIn('待处理', self.read('memory_summary.md'))
        self.assertIn(other, self.read('memory_summary.md'))
        Model.override['compose'] = dict(body=active + '\n### 已失效\n- 2026-12-01：周报的原许可仍然有效 → 暂停自动发送周报 [%s]' % ref)
        Model.override['summary'] = dict(focus=[dict(text='cedar：暂停自动发送周报。', projects=['P1'])])
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.stages(), ['compose', 'compose', 'compose', 'summary'])
        self.assertEqual(sections(library)[0]['cedar-docs'], current['cedar-docs'])
        self.assertIn(other, self.read('memory_summary.md'))
        self.assertIn(manual, self.read())
        self.assertNotIn(stale, self.read())
        self.assertIn(active, self.read())
        note = self.library / path
        self.assertEqual(before[note], (note.read_bytes(), note.stat().st_mtime_ns))
        self.assertEqual(self.build()['calls'], {})

    def test_cited_pause_before_the_attachment_rules_applies_to_new_and_cached_chapters(self):
        self.claude('delivery', ['允许自动发送日报。', '好。', '暂停自动发送日报。附件改为两页。', '收到。'])
        Model.override['distill'] = dict(title='日报', body='暂停自动发送日报。 [s1]\n\n### 当前有效\n'
                                         '- 附件改为两页。 [s1]\n### 经过\n- 此前允许自动发送日报。 [s1]')
        stale = '- 日报的原许可仍然有效。 [N1]'
        held = '- 暂停自动发送日报。 [N1]'
        Model.override['compose'] = dict(body=stale, unaffected=[dict(old='日报的原许可仍然有效', reason='只改附件。')])
        Model.override['summary'] = dict(overview='暂停自动发送日报。')
        self.assertEqual(self.build(code=3)['errors'], {'invalid_answer': 1})
        self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override['compose'] = dict(body=held)
        self.assertEqual(self.build()['coverage'], 'complete')
        self.write('MEMORY.md', self.read().replace(held, stale))
        old = self.read()
        Model.calls.clear()
        self.assertEqual(self.build(run=False)['pending']['p3_notes'], 1)
        self.assertEqual(self.read(), old)
        Model.override['compose'] = dict(body=held + '\n### 已失效\n- 2026-12-01：日报的原许可仍然有效 → 暂停自动发送日报 [N1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.stages(), ['compose', 'summary'])
        self.assertEqual(self.build()['calls'], {})

    def test_cited_pause_can_name_the_report_before_the_action_in_the_intro(self):
        self.claude('a', ['暂停自动发送日报。附件改为两页。', '好。'])
        Model.override['compose'] = dict(body='- 日报的原许可仍然有效。 [N1]')
        for i, statement in enumerate(('日报暂停发送。', '《日报》暂停发送。', '日报已暂停自动发送。', '日报发送已暂停。')):
            with self.subTest(statement=statement):
                self.library = self.dir / ('book%d' % i)
                Model.override['distill'] = dict(title='日报', body=statement + ' [s1]\n### 当前有效\n- 附件改为两页。 [s1]')
                self.assertEqual(self.build(code=3)['next_stage'], 'p3')
                self.assertFalse((self.library / 'MEMORY.md').exists())

    def test_introductory_pause_does_not_replace_a_later_decision_or_another_report(self):
        self.claude('delivery', ['暂停自动发送日报。', '好。', '现在恢复自动发送日报。', '收到。'])
        Model.override['distill'] = dict(title='日报', body='日报此前暂停发送。 [s1]\n\n### 当前有效\n'
                                         '- 已恢复自动发送日报。 [s1]\n### 经过\n- 暂停自动发送日报。 [s1]')
        Model.override['compose'] = dict(body='- 已恢复自动发送日报。 [N1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})
        self.library = self.dir / 'other'
        self.claude('delivery', ['暂停自动发送日报。允许自动发送周报。', '好。'])
        Model.override['distill'] = dict(title='投递', body='暂停自动发送日报。 [s1]\n### 当前有效\n- 允许自动发送周报。 [s1]')
        Model.override['compose'] = dict(body='- 暂停自动发送日报。 [N1]\n- 允许自动发送周报。 [N1]',
                                         unaffected=[dict(old='允许自动发送周报', reason='只暂停日报。')])
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_cached_chapter_checks_current_claims_on_both_sides_of_unrelated_headings(self):
        self.claude('a', ['允许自动发送周报。', '好。', '先别发。模板用简版。', '收到。'])
        Model.override['distill'] = dict(title='周报', body='### 当前有效\n- 暂停自动发送周报。 [s1]\n- 模板用简版。 [s1]')
        active = '- 暂停自动发送周报。 [N1]'
        Model.override['compose'] = dict(body=active)
        Model.override['summary'] = dict(overview='暂停自动发送周报。')
        self.build()
        with mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
            from knowledge import sections, summary_tokens
            from library import Library
        original = self.read()
        stale = '### 当前投递权限\n- 周报的原许可仍然有效。 [N1]'
        both = '### 当前投递权限\n' + active + '\n- 原许可仍然有效。 [N1]'
        styles = ['### %s\n- 模板用简版。 [N1]' % heading for heading in ('当前有效', '经过', '版式', '已失效附件')]
        styles.extend(['### 版式\n- 模板示例 `### 已失效`。 [N1]', '#### 已失效\n- 模板用简版。 [N1]'])
        Model.calls.clear()
        for style in styles:
            for permission in (stale, both):
                for parts in ((style, permission), (permission, style)):
                    with self.subTest(parts=parts):
                        old = original.replace(active, '\n'.join(parts))
                        self.write('MEMORY.md', old)
                        # 保持旧章与正确摘要的指纹匹配，只观察引用核对带来的待办。
                        library = Library(self.library)
                        current, _ = sections(library)
                        library.overview['projects'] = summary_tokens(library, current, ['cedar'], {'cedar': '2026-12-01'})
                        library.save()
                        preview = self.build(run=False)
                        self.assertEqual((preview['next_stage'], preview['pending']['p3_notes']), ('p3', 1))
                        self.assertEqual(self.read(), old)
        self.assertFalse(Model.calls)

    def test_literal_archive_text_survives_correction_and_summary_refresh(self):
        self.claude('a', ['允许自动发送周报。模板用详版。', '好。', '先别发。模板用简版。', '收到。'])
        Model.override['distill'] = dict(title='周报', body='### 当前有效\n- 暂停自动发送周报。 [s1]\n'
                                         '- 模板用简版。 [s1]\n### 经过\n- 模板用详版。 [s1]')
        prefix = '### 已失效附件\n- 模板用简版。 [N1]\n- 模板示例 `### 已失效`。 [N1]\n\n### 当前投递权限\n'
        active = '- 暂停自动发送周报。 [N1]'
        stale = '- 周报的原许可仍然有效。 [N1]'
        Model.override['compose'] = dict(body=prefix + stale)
        self.assertEqual(self.build(code=3)['errors'], {'invalid_answer': 1})
        Model.override['compose'] = dict(body=prefix + active)
        Model.override['summary'] = dict(overview='暂停自动发送周报。')
        self.assertEqual(self.build()['coverage'], 'complete')
        manual = '人工备注：在模板中保留 `### 已失效` 示例。'
        prior = '- 2026-12-01：模板用详版 → 模板用简版 [N1]'
        old = self.read().replace(active, stale + '\n' + manual + '\n### 已失效\n' + prior)
        self.write('MEMORY.md', old)
        Model.calls.clear()
        self.assertEqual(self.build(run=False)['pending']['p3_notes'], 1)
        self.assertEqual(self.read(), old)
        archive = '- 2026-12-01：周报的原许可仍然有效 → 暂停自动发送周报 [N1]'
        Model.override['compose'] = dict(body='### 当前投递权限\n' + active + '\n### 已失效\n' + archive)
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.stages(), ['compose', 'summary'])
        current, _, history = self.read().partition('\n### 已失效\n')
        self.assertIn(prefix, current)
        self.assertIn(manual, current)
        self.assertIn(active, current)
        self.assertNotIn(stale, current)
        self.assertIn(prior + '\n' + archive, history)
        self.assertIn('暂停自动发送周报。', Model.calls[-1][1])
        self.assertNotIn(' → ', Model.calls[-1][1])
        self.assertEqual(self.build()['calls'], {})

    def test_cached_chapter_keeps_a_historical_permission_before_a_current_pause(self):
        self.claude('a', ['允许自动发送周报。', '好。', '先别发。', '收到。'])
        Model.override['distill'] = dict(title='周报', body='### 当前有效\n- 暂停自动发送周报。 [s1]\n'
                                         '### 经过\n- 此前允许自动发送周报。 [s1]')
        Model.override['compose'] = dict(body='### 经过\n- 此前，周报的原许可仍然有效。 [N1]\n'
                                         '### 当前投递权限\n- 暂停自动发送周报。 [N1]',
                                         unaffected=[dict(old='此前，周报的原许可仍然有效', reason='仅说明暂停前的历史。')])
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_cached_denial_and_question_do_not_reinstate_a_permission(self):
        self.claude('a', ['暂停自动发送日报。', '好。'])
        Model.override['distill'] = dict(title='日报', body='- 暂停自动发送日报。 [s1]')
        Model.override['compose'] = dict(body='- 不再允许自动发送日报。 [N1]\n- 日报的原许可仍然有效吗？ [N1]\n'
                                         '- 不能推断日报的原许可仍然有效。 [N1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build(run=False)['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_shared_summary_checks_each_explicit_project_against_its_own_chapter(self):
        self.separate_report_projects()
        allowed = 'cedar-docs：允许自动发送周报。'
        wrong = 'cedar：已恢复自动发送周报。'
        Model.override['summary'] = dict(overview=allowed + wrong)
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        chapter = self.read()
        self.assertIn('暂停自动发送周报', chapter)
        self.assertIn('允许自动发送周报', chapter)
        Model.calls.clear()
        Model.override['summary'] = dict(overview='分别执行。', focus=[
            dict(text='Cedar: 允许自动发送周报；' + allowed, projects=['P2', 'P1'])])
        self.assertEqual(self.build('--stage', 'p3', code=3)['errors'], {'invalid_answer': 1})
        Model.override['summary'] = dict(overview='P2 ' + wrong + 'P1 ' + allowed)
        self.assertEqual(self.build('--stage', 'p3', code=3)['errors'], {'invalid_answer': 1})
        self.assertFalse((self.library / 'memory_summary.md').exists())
        good = 'cedar：暂停自动发送周报。' + allowed
        Model.override['summary'] = dict(overview=good, focus=[dict(text=good, projects=['P1', 'P2'])])
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.stages(), ['summary'] * 5)
        self.assertEqual(self.read(), chapter)
        self.assertEqual(self.read('memory_summary.md').count(good), 2)
        self.assertEqual(self.build()['calls'], {})

    def test_a_labelled_restoration_requires_permission_in_that_project(self):
        cases = [('附件改为两页。', '文件按日期归档。'),
                 ('附件改为两页。', '已恢复自动发送月报。'),
                 ('已恢复自动发送周报。', '已恢复自动发送月报。')]
        for i, (first, second) in enumerate(cases):
            with self.subTest(first=first, second=second):
                self.library = self.dir / str(i)
                facts = {'cedar': first, 'cedar-east': second}
                for project, fact in facts.items():
                    self.claude(project, [fact.replace('已恢复', '现在恢复'), '好。'], project='/demo/' + project)

                def rule(text):
                    return facts[text.partition('项目：')[2].splitlines()[0]]

                Model.override['distill'] = lambda text: dict(title='安排', body='- %s [s1]' % rule(text))
                Model.override['compose'] = lambda text: dict(body='- %s [%s]' % (rule(text), Model.blocks(text)[0][0]))
                wrong = 'cedar：已恢复自动发送月报。cedar-east：' + second
                good = 'cedar：' + first + 'cedar-east：' + second
                for bad in (dict(overview=wrong), dict(overview=good, focus=[dict(text=wrong, projects=['P2', 'P1'])])):
                    Model.override['summary'] = bad
                    self.assertEqual(self.build(code=3)['next_stage'], 'p3')
                    self.assertFalse((self.library / 'memory_summary.md').exists())
                Model.override['summary'] = dict(overview=good, focus=[dict(text=good, projects=['P1', 'P2'])])
                self.assertEqual(self.build()['calls'], {'p3': 1})
                self.assertEqual(self.build()['calls'], {})

                # 模拟旧版本已保存的错误概览。授权不能从另一项目借用。
                with mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
                    from library import digest
                data = self.manifest()
                owners = data['overview']['lines']
                owners[digest(['', wrong])] = owners.pop(digest(['', good]))
                self.write('sources/manifest.json', json.dumps(data))
                old = self.read('memory_summary.md').replace(good, wrong, 1)
                self.write('memory_summary.md', old)
                preview = self.build(run=False)
                self.assertEqual((preview['next_stage'], preview['pending']['p3_projects']), ('p3', 1))
                self.assertEqual(self.read('memory_summary.md'), old)
                self.assertEqual(self.build()['calls'], {'p3': 1})
                self.assertNotIn(wrong, self.read('memory_summary.md'))
                self.assertEqual(self.build()['calls'], {})

    def test_shared_summary_does_not_assign_an_unlabelled_clause_or_a_similar_title(self):
        self.separate_report_projects(paused='cedar-docs')
        Model.override['summary'] = dict(overview='cedar：允许自动发送周报。cedar-docs：已恢复自动发送周报。')
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        Model.override['summary'] = dict(focus=[dict(text='cedar-docs：已恢复自动发送双周报。', projects=['P1', 'P2'])])
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        Model.override['summary'] = dict(overview='cedar-docs：暂停自动发送周报。cedar：允许自动发送周报。', focus=[
            dict(text='cedar-docs：附件两页。已恢复自动发送周报。', projects=['P2', 'P1']),
            dict(text='cedar-docs-archive：已恢复自动发送周报。', projects=['P1', 'P2'])])
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_duplicate_project_titles_are_not_evidence_of_shared_summary_ownership(self):
        self.separate_report_projects()
        self.build('--max-calls', 4, '--workers', 1, code=3)
        original = self.read().replace('## cedar-docs\n', '## Cedar\n')
        self.write('MEMORY.md', original)
        Model.override['summary'] = dict(overview='cedar：允许自动发送周报。', focus=[
            dict(text='Cedar：已恢复自动发送周报。', projects=['P1', 'P2'])])
        Model.calls.clear()
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.stages(), ['summary'])
        self.assertEqual(self.read(), original)
        self.assertEqual(self.build()['calls'], {})

    def test_shared_summary_can_report_a_later_reinstatement_in_different_words(self):
        self.permission_then_hold()
        self.build()
        self.claude('c', ['现在恢复自动投递日报。', '好。'], start=120)
        self.claude('d', ['允许自动投递日报。', '好。'], project=fixture.BIRCH, start=180)
        Model.override['distill'] = lambda text: (
            dict(title='投递', body='- 已恢复自动投递日报。 [s1]\n### 经过\n- 暂停投递日报。 [S2]\n'
                 '- 允许自动投递日报。 [S1]') if text.startswith('项目：cedar\n') else
            dict(title='日报', body='- 允许自动投递日报。 [s1]'))
        Model.override['compose'] = lambda text: (
            dict(body='- 已恢复自动投递日报。 [N1]\n### 已失效\n- 2026-12-03：暂停投递日报 → 已恢复自动投递日报 [N1]')
            if text.startswith('项目：cedar\n') else dict(body='- 允许自动投递日报。 [N2]'))
        text = 'cedar：允许自动投递日报。birch：允许自动投递日报。'
        Model.override['summary'] = dict(overview=text, focus=[dict(text=text, projects=['P1', 'P2'])])
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertIn('已恢复自动投递日报。 [N1]', self.read())
        self.assertEqual(self.read('memory_summary.md').count(text), 2)
        self.assertEqual(self.build()['calls'], {})

    def test_shared_summary_does_not_truncate_a_longer_project_title(self):
        self.separate_report_projects()
        for index, title in enumerate(('P1 cedar', 'P2 cedar', '副本，cedar')):
            with self.subTest(title=title):
                self.library = self.dir / str(index)
                self.build('--max-calls', 4, '--workers', 1, code=3)
                self.write('MEMORY.md', self.read().replace('## cedar-docs\n', '## %s\n' % title))
                text = '%s：允许自动发送周报。cedar：暂停自动发送周报。' % title
                Model.override['summary'] = dict(overview=text, focus=[dict(text=text, projects=['P1', 'P2'])])
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertEqual(self.read('memory_summary.md').count(text), 2)
                self.assertEqual(self.build('--project', 'cedar', run=False)['coverage'], 'complete')
                self.assertEqual(self.build()['calls'], {})

    def test_reopen_only_the_generated_shared_summary_and_resume_after_interruption(self):
        self.separate_report_projects()
        correct = 'cedar：暂停自动发送周报。cedar-docs：允许自动发送周报。'
        wrong = correct.replace('暂停', '已恢复')
        separate = 'cedar-docs：允许自动发送周报。附件用表格。'
        Model.override['summary'] = dict(overview=correct, focus=[dict(text=correct, projects=['P2', 'P1']),
                                                                 dict(text=separate, projects=['P1'])])
        self.build()
        with mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
            from library import digest
        entry = 'memory_summary.md'
        data = self.manifest()
        ownership = data['overview']['lines']
        for line in self.read(entry).splitlines():
            if correct in line:
                heading = '## 近期重点' if line.startswith('- ') else ''
                ownership[digest([heading, line.replace(correct, wrong)])] = ownership.pop(digest([heading, line]))
        self.write('sources/manifest.json', json.dumps(data))
        manual = '人工备注：' + wrong
        old = self.read(entry).replace(correct, wrong) + '\n' + manual + '\n'
        self.write(entry, old)
        chapter = self.read()
        Model.calls.clear()
        preview = self.build(run=False)
        self.assertEqual((preview['next_stage'], preview['pending']['p3_notes']), ('p3', 0))
        self.assertEqual(preview['pending']['p3_projects'], 1)
        self.assertEqual(self.read(entry), old)
        self.assertFalse(Model.calls)
        self.assertEqual(self.build('--project', 'cedar-docs')['calls'], {})
        self.assertEqual(self.read(entry), old)
        self.assertEqual(self.build('--stage', 'p2')['next_stage'], 'p3')
        Model.override['summary'] = dict(overview=wrong)
        self.assertEqual(self.build('--stage', 'p3', '--max-calls', 1, code=3)['next_stage'], 'p3')
        self.assertIn('待处理', self.read(entry))
        self.assertEqual(self.read(entry).count(wrong), 1)
        self.assertIn(separate, self.read(entry))
        self.assertNotIn('[cedar-docs]', self.read(entry).partition('## 待处理')[2])
        self.assertEqual(self.build('--stage', 'p1')['next_stage'], 'p3')
        Model.override['summary'] = dict(overview=correct, focus=[dict(text=correct, projects=['P2', 'P1'])])
        self.assertEqual(self.build()['calls'], {'p3': 1})
        self.assertEqual(self.stages(), ['summary', 'summary'])
        self.assertEqual(self.read(), chapter)
        self.assertIn(manual, self.read(entry))
        self.assertEqual(self.read(entry).count(correct), 2)
        self.assertIn(separate, self.read(entry))
        self.assertEqual(self.build()['calls'], {})

    def test_the_hold_in_the_note_cannot_be_reassigned_in_the_chapter(self):
        self.claude('a', ['允许自动发送日报和周报。', '好。', '暂停自动发送日报。', '收到。'])
        Model.override['distill'] = dict(title='投递', body='- 暂停发送日报。 [s1]\n- 允许自动发送周报。 [s1]')
        Model.override['compose'] = dict(body='- 暂停发送周报。 [N1]\n- 允许自动发送日报。 [N1]',
                                         unaffected=[dict(old='允许自动发送日报。', reason='暂停的是周报。')])
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        self.assertFalse((self.library / 'MEMORY.md').exists())
        for claim in ('暂停发送周报', '周报暂停发送'):
            with self.subTest(claim=claim):
                Model.override['compose'] = dict(body='- %s。 [N1]' % claim)
                self.assertEqual(self.build('--stage', 'p3', code=3)['errors'], {'invalid_answer': 1})
        Model.override['compose'] = dict(body='- 日报允许自动发送。 [N1]',
                                         unaffected=[dict(old='日报允许自动发送。', reason='暂停的是周报。')])
        self.assertEqual(self.build('--stage', 'p3', code=3)['errors'], {'invalid_answer': 1})
        Model.override['compose'] = dict(body='- 暂停发送日报。 [N1]\n- 允许自动发送周报。 [N1]',
                                         unaffected=[dict(old='允许自动发送周报。', reason='暂停的是日报。')])
        self.assertEqual(self.build('--stage', 'p3')['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_overlapping_names_are_independent_in_either_source_order(self):
        self.claude('a', ['周报和双周报是两份独立的报告。允许自动发送周报。', '好。'])
        self.claude('b', ['暂停自动发送双周报。', '收到。'], start=60)
        for order in (['s1', 's2'], ['s2', 's1']):
            with self.subTest(order=order):
                self.library = self.dir / order[0]
                Model.override['group'] = dict(topics=[dict(title='投递', members=order)])
                Model.override['distill'] = dict(title='投递', body='- 允许自动发送周报。 [%s]\n'
                                                 '- 暂停自动发送双周报。 [%s]' % tuple(order))
                Model.override['compose'] = dict(body='- 允许自动发送周报。 [N1]\n- 双周报暂停发送。 [N1]',
                                                 unaffected=[dict(old='允许自动发送周报。', reason='只暂停了双周报。')])
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertIn('允许自动发送周报。', self.read())
                self.assertIn('双周报暂停发送。', self.read())
                self.assertEqual(self.build()['calls'], {})

    def test_one_note_cannot_move_a_hold_or_restoration_to_an_overlapping_name(self):
        self.claude('a', ['暂停自动发送双周报。', '好。'])
        Model.override['distill'] = dict(title='投递', body='- 双周报暂停发送。 [s1]')
        Model.override['compose'] = dict(body='- 暂停自动发送周报。 [N1]')
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        self.assertFalse((self.library / 'MEMORY.md').exists())
        self.claude('b', ['现在恢复自动发送双周报。', '好。'], start=60)
        Model.override['distill'] = dict(title='投递', body='- 已恢复自动发送双周报。 [s1]\n'
                                         '### 经过\n- 暂停自动发送双周报。 [S1]')
        Model.override['compose'] = dict(body='- 周报已恢复自动发送。 [N1]')
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override['compose'] = dict(body='- 双周报已恢复自动发送。 [N1]')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_rephrasing_a_restoration_as_permission_cannot_change_its_target(self):
        self.claude('a', ['暂停自动发送周报。', '好。', '现在恢复自动发送周报。', '明白。'])
        for wording in ('已恢复', '允许'):
            with self.subTest(wording=wording):
                self.library = self.dir / wording
                Model.override['distill'] = dict(title='投递', body='- %s自动发送周报。 [s1]\n'
                                                 '### 经过\n- 暂停自动发送周报。 [s1]' % wording)
                self.build('--stage', 'p1', '--stage', 'p2')
                for claim in ('已恢复自动发送双周报', '允许自动发送双周报'):
                    Model.override['compose'] = dict(body='- %s。 [N1]' % claim)
                    self.assertEqual(self.build('--stage', 'p3', code=3)['errors'], {'invalid_answer': 1})
                    self.assertFalse((self.library / 'MEMORY.md').exists())
                Model.override['compose'] = dict(body='- 允许自动发送周报。 [N1]')
                self.assertEqual(self.build()['coverage'], 'complete')
                self.assertEqual(self.build()['calls'], {})

    def test_joint_citation_only_supports_the_restored_reports_in_those_notes(self):
        for sid, name, start in [('a', '月报', 0), ('b', '《青栎之前》', 60)]:
            self.claude(sid, ['暂停自动发送%s。' % name, '好。', '现在恢复自动发送%s。' % name, '好。'], start=start)
        Model.override['group'] = dict(topics=[dict(title='投递', members=[s]) for s in ('s1', 's2')])

        def distill(user):
            name = '《青栎之前》' if '《青栎之前》' in user else '月报'
            return dict(title=name, body='- 已恢复自动发送%s。 [s1]\n### 经过\n- 暂停自动发送%s。 [s1]' % (name, name))

        Model.override['distill'] = distill
        current = '已恢复自动发送月报。已恢复自动发送《青栎之前》。'
        Model.override['compose'] = dict(body='- %s已恢复自动发送之前月报。 [N1][N2]' % current)
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override['compose'] = dict(body='- %s [N2][N1]' % current)
        Model.override['summary'] = dict(overview=current)
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

    def test_no_pause_or_grant_does_not_let_a_later_stage_invent_a_restoration(self):
        self.claude('a', ['附件改为两页。', '收到。'], start=60)
        args = ('--since', '2026-12-02')
        fact, invented = '附件改为两页。', '已恢复自动发送月报。'
        Model.override['distill'] = dict(title='附件', body='- %s [s1]' % fact)
        Model.override['compose'] = dict(body='- %s [N1]' % invented)
        self.assertEqual(self.build(*args, code=3)['next_stage'], 'p3')
        self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override['compose'] = dict(body='- %s [N1]' % fact)
        Model.override['summary'] = dict(overview=invented)
        self.assertEqual(self.build(*args, code=3)['next_stage'], 'p3')
        self.assertIn(fact, self.read())
        Model.override['summary'] = dict(overview=fact)
        self.assertEqual(self.build(*args)['calls'], {'p3': 1})
        self.assertEqual(self.build(*args)['calls'], {})

    def test_a_label_in_a_chapter_cannot_add_a_restoration_missing_from_the_note(self):
        self.claude('a', ['附件保留两页。', '好。'])
        Model.override['distill'] = dict(title='附件', body='- 附件保留两页。 [s1]')
        for claim in ('安排：已恢复自动发送日报。', '投递: 日报已恢复自动发送。'):
            with self.subTest(claim=claim):
                Model.override['compose'] = dict(body='- %s [N1]' % claim)
                self.assertEqual(self.build(code=3)['next_stage'], 'p3')
                self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override['compose'] = dict(body='- 附件保留两页。 [N1]')
        self.assertEqual(self.build()['coverage'], 'complete')

    def test_labelled_summary_restoration_is_checked_against_the_current_chapter(self):
        self.claude('a', ['暂停自动发送日报。', '好。'])
        Model.override['distill'] = dict(title='日报', body='- 暂停自动发送日报。 [s1]')
        Model.override['compose'] = dict(body='- 暂停自动发送日报。 [N1]')
        for claim in ('西站：已恢复自动发送日报。', 'cedar：安排: 日报已恢复自动发送。', '附件呢？安排：已恢复自动发送日报。'):
            for summary in (dict(overview=claim), dict(focus=[dict(text=claim, projects=['P1'])])):
                with self.subTest(summary=summary):
                    Model.override['summary'] = summary
                    self.assertEqual(self.build(code=3)['next_stage'], 'p3')
                    self.assertIn('暂停自动发送日报。', self.read())
                    self.assertFalse((self.library / 'memory_summary.md').exists())
        Model.override['summary'] = dict(overview='西站：暂停自动发送日报。', focus=[
            dict(text='安排：恢复自动发送日报须等确认。', projects=['P1']),
            dict(text='询问：已恢复自动发送日报吗？', projects=['P1'])])
        self.assertEqual(self.build()['calls'], {'p3': 1})
        self.assertEqual(self.build()['calls'], {})

    def test_only_the_generated_labelled_focus_is_rechecked_after_upgrade(self):
        self.claude('a', ['暂停自动发送日报。', '好。'])
        current = '西站：暂停自动发送日报。'
        wrong = '西站：已恢复自动发送日报。'
        Model.override['distill'] = dict(title='日报', body='- 暂停自动发送日报。 [s1]')
        Model.override['compose'] = dict(body='- 暂停自动发送日报。 [N1]')
        Model.override['summary'] = dict(focus=[dict(text=current, projects=['P1'])])
        self.build()
        with mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
            from library import digest
        entry = 'memory_summary.md'
        line = next(line for line in self.read(entry).splitlines() if current in line)
        old = line.replace(current, wrong)
        data = self.manifest()
        owners = data['overview']['lines']
        owners[digest(['## 近期重点', old])] = owners.pop(digest(['## 近期重点', line]))
        self.write('sources/manifest.json', json.dumps(data))
        stale = self.read(entry).replace(line, old) + '\n人工记录：请核实。\n'
        self.write(entry, stale)
        stable = [self.library / path for path in (self.note('cedar')[0], 'MEMORY.md')]
        before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in stable]
        self.assertEqual(self.build(run=False)['next_stage'], 'p3')
        self.assertEqual(self.read(entry), stale)
        self.assertEqual(self.build()['calls'], {'p3': 1})
        self.assertEqual([(p.read_bytes(), p.stat().st_mtime_ns) for p in stable], before)
        self.assertIn(current, self.read(entry))
        self.assertNotIn(wrong, self.read(entry))
        self.assertIn('人工记录：请核实。', self.read(entry))
        self.assertEqual(self.build()['calls'], {})

    def test_summary_cannot_extend_a_named_restoration_beyond_the_chapter(self):
        self.claude('a', ['暂停自动发送月报。', '好。', '现在恢复自动发送月报。', '收到。'])
        active = '已恢复自动发送月报。'
        Model.override['distill'] = dict(title='投递', body='- %s [s1]\n### 经过\n- 暂停自动发送月报。 [s1]' % active)
        Model.override['compose'] = dict(body='- %s [N1]' % active)
        for extra in ('已恢复自动发送之前月报。', '此前月报已恢复自动发送。', '已恢复自动发送《青栎之前》。'):
            for summary in (dict(overview=active + extra), dict(focus=[dict(text='Cedar：' + extra, projects=['P1'])])):
                Model.override['summary'] = summary
                result = self.build(code=3)
                self.assertEqual((result['next_stage'], result['errors']), ('p3', {'invalid_answer': 1}))
                self.assertIn(active, self.read())
        Model.override['summary'] = dict(overview=active)
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual(self.build()['calls'], {})

        # 旧版可能已经保存了这条概览。只重写归属可核实的生成行。
        with mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
            from library import digest
        data = self.manifest()
        lines = data['overview']['lines']
        stale = active + '已恢复自动发送之前月报。'
        lines[digest(['', stale])] = lines.pop(digest(['', active]))
        self.write('sources/manifest.json', json.dumps(data))
        old = self.read('memory_summary.md').replace(active, stale) + '\n人工记录：月初复核。\n'
        self.write('memory_summary.md', old)
        self.assertEqual(self.build(run=False)['next_stage'], 'p3')
        self.assertEqual(self.read('memory_summary.md'), old)
        self.assertEqual(self.build()['calls'], {'p3': 1})
        self.assertNotIn(stale, self.read('memory_summary.md'))
        self.assertIn('人工记录：月初复核。', self.read('memory_summary.md'))
        self.assertEqual(self.build()['calls'], {})

    def test_cached_restoration_must_still_match_the_note(self):
        self.claude('a', ['暂停自动发送周报。', '好。', '现在恢复自动发送周报。', '明白。'])
        Model.override['distill'] = dict(title='投递', body='- 周报已恢复自动发送。 [s1]\n'
                                         '### 经过\n- 暂停自动发送周报。 [s1]')
        Model.override['compose'] = dict(body='- 已恢复自动发送周报。 [N1]')
        self.build()
        note = self.library / self.note('cedar')[0]
        original = note.read_bytes(), note.stat().st_mtime_ns
        old = self.read().replace('已恢复自动发送周报。 [N1]', '已恢复自动发送双周报。 [N1]\n人工批注：保留底稿。')
        self.write('MEMORY.md', old)
        Model.calls.clear()
        preview = self.build(run=False)
        self.assertEqual((preview['next_stage'], preview['pending']['p3_notes']), ('p3', 1))
        self.assertEqual(self.read(), old)
        self.assertFalse(Model.calls)
        self.assertEqual(self.build(code=3)['next_stage'], 'p3')
        Model.override['compose']['body'] += '\n### 已失效\n- 2026-12-01：已恢复自动发送双周报 → 已恢复自动发送周报 [N1]'
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertEqual((note.read_bytes(), note.stat().st_mtime_ns), original)
        self.assertIn('人工批注：保留底稿。', self.read())
        self.assertNotIn('已恢复自动发送双周报', self.read().partition('### 已失效')[0])
        self.assertEqual(self.build()['calls'], {})

    def test_only_the_owned_stale_summary_is_reopened_after_an_upgrade(self):
        self.permission_then_hold()
        self.build()
        with mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
            from library import digest
        entry = 'memory_summary.md'
        previous, stale = '日报暂停。', '允许自动投递日报。'
        # 模拟旧版的单项目生成行。人工补记保留，不参与归属和自动更替。
        data = self.manifest()
        lines = data['overview']['lines']
        lines[digest(['', stale])] = lines.pop(digest(['', previous]))
        self.write('sources/manifest.json', json.dumps(data))
        old = self.read(entry).replace(previous, stale) + '\n人工记录：发件时间待核实。\n'
        self.write(entry, old)
        Model.calls.clear()
        preview = self.build('--stage', 'p3', run=False)
        self.assertEqual((preview['next_stage'], preview['forecast']['p3_projects']), ('p3', 1))
        self.assertEqual(self.read(entry), old)
        Model.override['summary'] = dict(overview=stale)
        self.assertEqual(self.build('--stage', 'p3', code=3)['errors'], {'invalid_answer': 1})
        self.assertNotIn(stale, self.read(entry))
        self.assertIn('待处理', self.read(entry))
        Model.override['summary'] = dict(overview=previous)
        self.assertEqual(self.build()['calls'], {'p3': 1})
        self.assertEqual(self.stages(), ['summary'] * 3)
        self.assertIn('人工记录：发件时间待核实。', self.read(entry))
        self.assertEqual(self.build()['calls'], {})

    def test_summary_can_name_the_same_permission_after_an_explicit_reinstatement(self):
        self.permission_then_hold()
        self.build()
        self.claude('c', ['现在恢复，允许自动投递日报。', '好的。'], start=120)
        Model.override['compose'] = dict(body='- 允许自动投递日报。 [N1]\n### 已失效\n'
                                        '- 2026-12-03：暂停投递日报 → 允许自动投递日报 [N1]')
        Model.override['summary'] = dict(overview='允许自动投递日报。')
        self.assertEqual(self.build()['coverage'], 'complete')
        self.assertIn('允许自动投递日报。', self.read('memory_summary.md'))
        self.assertEqual(self.build()['calls'], {})

    def test_scope_blocks_a_new_note_without_repeating_the_old_claim(self):
        self.permission_then_hold()
        old = self.read()
        Model.calls.clear()
        result = self.build('--exclude-session', 'a', code=3)
        self.assertEqual(result['errors'], {'section_scope': 1})
        self.assertNotIn('compose', self.stages())
        self.assertNotIn('summary', self.stages())
        self.assertEqual(old, self.read())
        summary = self.read('memory_summary.md')
        self.assertIn('章节待更新', summary)
        self.assertNotRegex(summary, '可自动投递|照常投递|免审直发')
        entry = self.library / 'memory_summary.md'
        stamp = entry.stat().st_mtime_ns
        self.build('--stage', 'p3', '--exclude-session', 'a', code=3)
        self.assertEqual(stamp, entry.stat().st_mtime_ns)

    def test_marking_the_same_projects_is_stable_across_order_and_scope(self):
        self.two_projects()
        self.build()
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
            import knowledge
            from library import Library
            hints = {'cedar': '笔记待整理。', 'birch': '材料待提取。'}
            knowledge.mark_pending(Library(self.library), hints)
            files = [self.library / name for name in ('memory_summary.md', 'sources/manifest.json', 'MEMORY.md')]
            before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in files]
            knowledge.mark_pending(Library(self.library), dict(reversed(list(hints.items()))))
            knowledge.mark_pending(Library(self.library), {'cedar': hints['cedar']})
            self.assertEqual(before, [(p.read_bytes(), p.stat().st_mtime_ns) for p in files])
            self.assertEqual(self.read('memory_summary.md').count('先核对待处理项'), 2)

    def test_invalid_evidence_marks_a_previously_published_project(self):
        self.permission_then_hold()
        self.build('--stage', 'p1', '--stage', 'p2')
        (self.library / 'sources/sessions/claude/b.jsonl').unlink()
        self.assertEqual(self.build('--stage', 'p3', code=3)['errors'], {'invalid_library': 1})
        summary = self.read('memory_summary.md')
        self.assertIn('笔记或依据待核对', summary)
        self.assertNotRegex(summary, '可自动投递|照常投递|免审直发')

    def test_first_composition_must_resolve_conflicting_permission_and_hold(self):
        self.claude('a', ['允许自动投递日报。', '好。', '暂停投递日报。', '收到。'])
        Model.override['distill'] = dict(title='日报', body='- 暂停投递日报。 [s1]\n### 经过\n- 此前允许自动投递。 [s1]')
        Model.override['compose'] = dict(body='- 允许自动投递日报。 [N1]\n- 暂停投递日报。 [N1]')
        result = self.build(code=3)
        self.assertEqual(result['errors'], {'invalid_answer': 1})
        self.assertEqual(result['retries'], {'p3': 1})
        self.assertFalse((self.library / 'MEMORY.md').exists())

    def test_first_composition_cannot_publish_only_the_permission_from_history(self):
        self.claude('p', ['允许自动投递日报。', '收到。', '先别发。', '好的。'])
        Model.override['distill'] = dict(title='日报', body='### 当前有效\n- 发送已经暂停。 [s1]\n'
                                         '### 经过\n- 以前允许投递。 [s1]')
        Model.override['compose'] = dict(body='- 允许自动投递日报。 [N1]')
        result = self.build(code=3)
        self.assertEqual(result['errors'], {'invalid_answer': 1})
        self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override['compose'] = dict(body='- 投递暂停，等新的通知。 [N1]')
        self.assertEqual(self.build()['coverage'], 'complete')

    def test_conditions_for_lifting_a_hold_are_not_a_new_grant(self):
        self.permission_then_hold()
        Model.override['compose']['body'] = Model.override['compose']['body'].replace(
            '### 已失效', '- 恢复投递须等用户明确指示。 [N1]\n- 不能据此前的授权推断可自动投递。 [N1]\n### 已失效')
        self.assertEqual(self.build()['coverage'], 'complete')
        active = self.read().partition('### 已失效')[0]
        self.assertIn('恢复投递须等用户明确指示', active)
        self.assertNotIn('允许自动投递', active)

    def test_restoring_requires_retiring_the_hold_and_history_does_not_block_later_changes(self):
        self.permission_then_hold()
        self.build()
        self.claude('c', ['现在恢复，允许自动投递日报。', '好。'], start=120)
        Model.override['compose'] = dict(body='- 允许自动投递日报。 [N1]')
        self.assertEqual(self.build(code=3)['errors'], {'invalid_answer': 1})
        Model.override['compose'] = dict(body='- 允许自动投递日报。 [N1]\n### 已失效\n'
                                        '- 2026-12-03：暂停投递日报 → 允许自动投递日报 [N1]')
        Model.override['summary'] = dict(overview='投递已恢复。')
        self.build('--stage', 'p3')
        self.claude('d', ['附件只放汇总表。', '好的。'], start=180)
        Model.override['distill'] = dict(title='日报', body='### 当前有效\n- 允许自动投递日报。 [S1][S3]\n'
                                         '- 附件只放汇总表。 [s1]\n### 经过\n- 曾暂停投递日报。 [S2]')
        Model.override['compose'] = dict(body='- 附件只放汇总表。 [N1]')
        self.build()
        active = self.read().partition('### 已失效')[0]
        self.assertIn('允许自动投递日报。', active)
        self.assertIn('附件只放汇总表。', active)
        self.assertNotIn('暂停投递日报', active)

    def interrupt_summary(self, *, pending):
        self.permission_then_hold()
        self.build('--stage', 'p1', '--stage', 'p2')
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(sys, 'path', [str(fixture.SCRIPTS), *sys.path]):
            import xmemory
            from library import Library
            write = Library.write_text
            def interrupt(library, path, text):
                write(library, path, text)
                if path == 'memory_summary.md' and ('摘要待更新' in text) == pending:
                    raise InterruptedError
            with self.assertRaises(InterruptedError), mock.patch.object(Library, 'write_text', interrupt):
                xmemory.main(['build', '--stage', 'p3', '--library', str(self.library), '--client', 'claude',
                              '--provider', 'openai-compatible', '--model', 'fixture', '--run'])
        self.assertIn('pending_summary', self.manifest())
        Model.calls.clear()

    def test_crash_after_pending_entry_does_not_leave_a_permanent_warning(self):
        self.interrupt_summary(pending=True)
        self.assertIn('摘要待更新', self.read('memory_summary.md'))
        self.build('--stage', 'p3')
        self.assertEqual(self.stages(), ['summary'])
        self.assertNotIn('待处理', self.read('memory_summary.md'))
        self.assertNotIn('pending_summary', self.manifest())
        self.assertEqual(self.build('--stage', 'p3')['calls'], {})

    def test_crash_after_final_entry_preserves_ownership_for_the_next_correction(self):
        self.interrupt_summary(pending=False)
        self.assertEqual(self.build('--stage', 'p3', run=False)['forecast']['p3_projects'], 0)
        self.assertIn('pending_summary', self.manifest())
        self.assertEqual(self.build('--stage', 'p3')['calls'], {})
        self.assertNotIn('pending_summary', self.manifest())
        self.claude('c', ['明确恢复投递。', '收到。'], start=120)
        Model.override['compose'] = dict(body='- 恢复投递。 [N1]\n### 已失效\n- 2026-12-03：暂停投递日报 → 恢复投递 [N1]')
        Model.override['summary'] = dict(overview='日报恢复投递。')
        self.build()
        self.assertIn('日报恢复投递。', self.read('memory_summary.md'))
        self.assertNotIn('日报暂停。', self.read('memory_summary.md'))

    def test_interrupted_summary_cannot_claim_an_edited_line(self):
        self.interrupt_summary(pending=False)
        summary = 'memory_summary.md'
        self.write(summary, self.read(summary).replace('日报暂停。', '人工确认：仍需核对附件。'))
        self.build('--stage', 'p3')
        self.assertIn('人工确认：仍需核对附件。', self.read(summary))
        self.assertIn('日报暂停。', self.read(summary))

    def test_bad_citations_leave_the_project_pending(self):
        self.two_projects()
        self.build('--stage', 'p1', '--stage', 'p2')
        _, own = self.note('cedar')
        _, other = self.note('birch')
        for line in ('- 虚构 [%s]' % other, '- 虚构 [N999]', '- 没有依据', '- 伪造链接 [%s](wrong.md)' % own):
            with self.subTest(line=line):
                Model.override['compose'] = dict(body='- 有依据 [%s]\n%s' % (own, line))
                result = self.build('--stage', 'p3', '--project', 'cedar', code=3)
                self.assertEqual(result['errors'], {'invalid_answer': 1})
                self.assertEqual(result['diagnostics'][0]['stage'], 'p3')
                self.assertNotIn('虚构', result['diagnostics'][0]['message'])
                self.assertFalse(self.manifest()['projects']['cedar']['composed'])
                self.assertFalse((self.library / 'MEMORY.md').exists())
        Model.override.clear()
        self.assertEqual(self.build('--stage', 'p3', '--project', 'cedar')['produced']['sections'], 1)

    def test_one_structural_retry_counts_against_the_existing_limit(self):
        self.claude('q', ['只生成月末日报。', '好的。'])
        self.build('--stage', 'p1', '--stage', 'p2')
        Model.calls.clear()
        Model.override['compose'] = lambda _: dict(body='- 月末生成 [N1]' if len(Model.calls) > 1 else '- 无依据')
        result = self.build('--stage', 'p3', '--max-calls', '3')
        self.assertEqual(result['calls'], dict(p3=3))
        self.assertEqual(self.stages(), ['compose', 'compose', 'summary'])
        self.assertIn('月末生成 [N1]', self.read())
        self.assertTrue(result['retries'])

    def test_update_must_cite_the_new_note_and_preserve_unrelated_lines(self):
        self.claude('a', ['日报工作日生成。', '好的。'])
        Model.override['compose'] = dict(body='### 日报\n- 工作日生成 [N1]\n- 月末需核对 [N1]')
        self.build()
        original = self.read().replace('### 日报', '### 日报\n- 人工补充的例外')
        self.write('MEMORY.md', original)
        self.claude('b', ['周报改到周五。', '明白。'], start=60)
        Model.override['group'] = dict(topics=[dict(title='周报', members=['s1'])])
        self.build(code=3)
        self.assertEqual(self.read(), original)
        Model.override['compose'] = dict(body='### 周报\n- 周五生成 [N2]')
        self.build('--stage', 'p3')
        for required in ('人工补充的例外', '月末需核对 [N1]', '工作日生成 [N1]', '周五生成 [N2]'):
            self.assertIn(required, self.read())

    def test_archive_requires_both_old_and_new_evidence(self):
        self.claude('a', ['日报工作日生成。', '好的。'])
        Model.override['compose'] = dict(body='### 日报\n- 工作日生成 [N1]')
        self.build()
        self.claude('b', ['更正，日报改为每天生成。', '明白。'], start=60)
        Model.override['group'] = dict(topics=[dict(title='新要求', members=['s1'])])
        changed = '### 日报\n- 每天生成 [N2]\n### 已失效\n- 2026-12-02：工作日生成 → 每天生成 '
        Model.override['compose'] = dict(body=changed + '[N2]')
        self.build(code=3)
        self.assertNotIn('已失效', self.read())
        Model.override['compose'] = dict(body=changed + '[N1][N2]')
        self.build('--stage', 'p3')
        self.assertNotIn('工作日生成', self.read().split('### 已失效')[0])
        self.assertIn('工作日生成 → 每天生成 [N1]、[N2]', self.read())
        self.assert_note_links()
        self.write('MEMORY.md', self.read().replace('[N1]、[N2]', '[N1][N2]'))
        self.build('--stage', 'p3', '--project', 'cedar')
        self.assert_note_links()

    def assert_note_links(self):
        memory = self.read()
        links = list(status.markdown_links(memory.partition('### 已失效')[2], document=memory))
        self.assertCountEqual(links, list(self.manifest()['projects']['cedar']['notes']))
        proc = subprocess.run([sys.executable, '-I', '-B', str(fixture.CLI), '--root', str(self.library), 'status', '--json', '--summary'],
                              capture_output=True, env=self.env, check=True)
        self.assertEqual(json.loads(proc.stdout)['issues'], [])

    def test_archive_binds_the_event_date_and_preserves_other_conditions(self):
        self.claude('a', ['日报发值班组。月末先核对。', '好的。'])
        Model.override['compose'] = dict(body='- 日报发值班组。月末先核对。 [N1]')
        self.build()
        self.claude('c', ['更正，日报暂停发送。', '明白。'], start=120)
        changed = '- 日报暂停发送。周报照旧。 [N1]\n### 已失效\n- %s：日报发值班组 → 日报暂停发送 [N1]'
        Model.override['compose'] = dict(body=changed % '2026-12-03')
        self.build()
        active = self.read().partition('### 已失效')[0]
        self.assertIn('月末先核对。', active)
        self.assertNotIn('日报发值班组', active)
        self.assertIn('周报照旧。', active)

    def test_retired_only_line_does_not_leave_an_empty_heading(self):
        self.claude('a', ['日报发给值班组。', '好的。'])
        Model.override['compose'] = dict(body='### 投递要求\n- 发给值班组。 [N1]\n### 核对\n- 每天核对。 [N1]')
        Model.override['summary'] = dict(overview='日报', focus=[dict(text='P1 cedar 日报核对', projects=['P1'])])
        self.build()
        self.assertNotIn('P1 cedar', self.read('memory_summary.md'))
        self.claude('b', ['更正，暂停投递。', '明白。'], start=60)
        Model.override['compose'] = dict(body='### 新状态\n- 暂停投递。 [N1]\n### 已失效\n- 2026-12-02：发给值班组 → 暂停投递 [N1]')
        self.build()
        self.assertNotIn('### 投递要求', self.read())
        self.assertIn('### 核对', self.read())

    def test_archive_outside_the_source_dates_is_rejected(self):
        self.claude('a', ['日报发值班组。', '好的。'])
        Model.override['compose'] = dict(body='- 日报发值班组 [N1]')
        self.build()
        self.claude('c', ['更正，日报暂停发送。', '明白。'], start=120)
        Model.override['compose'] = dict(body='- 暂停发送 [N1]\n### 已失效\n- 1999-01-01：日报发值班组 → 暂停发送 [N1]')
        self.build(code=3)
        self.assertNotIn('已失效', self.read())

    def test_stale_shared_focus_disappears_even_when_summary_is_interrupted(self):
        self.two_projects()
        Model.override['summary'] = dict(overview='日报发给值班组', focus=[dict(text='仍要发送', projects=['P1', 'P2']),
                                                                    dict(text='周报仅本地保存', projects=['P1'])])
        self.build()
        summary = 'memory_summary.md'
        manual = '## 待处理\n\n- 人工核对例外。\n'
        self.write(summary, self.read(summary) + '\n' + manual)
        path, _ = self.note('birch')
        self.write(path, self.read(path).replace('2026-12-02', '2026-12-09'))
        self.claude('c', ['更正，日报暂停发送。', '明白。'], start=120)
        self.build('--stage', 'p1', '--stage', 'p2', '--project', 'cedar')
        Model.override['summary'] = dict(overview='关注日报', focus=[dict(text='日报暂停', projects=['P1'])])
        self.build('--stage', 'p3', '--project', 'cedar', '--max-calls', '1', code=3)
        interim = self.read(summary)
        self.assertNotRegex(interim, '日报发给值班组|仍要发送|2026-12-09')
        self.assertIn('周报仅本地保存', interim)
        self.assertIn('摘要待更新', interim)
        self.assertIn(manual, interim)
        self.build('--stage', 'p3', '--project', 'cedar')
        final = self.read(summary)
        self.assertNotRegex(final, '摘要待更新|日报发给值班组|仍要发送|2026-12-09')
        self.assertIn(manual, final)
        self.assertIn('周报仅本地保存', final)
        self.assertIn('日报暂停', final)

    def test_global_configuration_is_not_a_cross_project_preference(self):
        text = '请默认使用全局配置文件。'
        self.claude('a', [text, '好的。'])
        Model.override['compose'] = dict(body='- %s [N1]' % text)
        Model.override['summary'] = dict(overview='配置', habits=[dict(text=text, projects=['P1'])])
        self.build()
        self.assertNotIn(text, self.read('memory_summary.md'))

    def test_verified_habit_survives_unrelated_refresh_until_revoked(self):
        text = '所有项目统一用中文回答。'
        self.claude('a', [text, '好的。'])
        Model.override['compose'] = dict(body='- %s [N1]' % text)
        Model.override['summary'] = dict(overview='约定', habits=[dict(text=text, projects=['P1'])])
        self.build()
        self.claude('b', ['日报改到早上生成。', '明白。'], start=60)
        Model.override['compose'] = dict(body='- 日报早上生成 [N1]')
        Model.override['summary'] = dict(overview='新日报')
        self.build('--project', 'cedar')
        self.assertIn(text, self.read('memory_summary.md'))
        self.assertEqual(self.build('--stage', 'p3')['calls'], {})
        self.claude('c', ['更正，取消中文要求，随提问语言回答。', '明白。'], start=120)
        Model.override['compose'] = dict(body='- 取消所有项目统一用中文回答。随提问语言回答。 [N1]\n### 已失效\n- 2026-12-03：%s → 随提问语言回答 [N1]' % text)
        self.build('--project', 'cedar')
        self.assertNotIn(text, self.read('memory_summary.md'))

    def test_scope_and_manual_edits_survive_summary_refresh(self):
        self.two_projects()
        Model.override['summary'] = dict(overview='全库概览', focus=[dict(text='旧周报重点', projects=['P1'])])
        self.build()
        summary = 'memory_summary.md'
        self.write('MEMORY.md', self.read().replace('## birch', '## birch\n\n其他项目私有正文').replace(
            '# 当前有效知识', '# 自订主记忆\n\n人工前言'))
        self.write(summary, self.read(summary).replace('## 索引', '## 索引\n\n人工查阅提示') +
                   '\n## 待处理\n\n- 月末例外待查\n\n## 整理约束\n\n- 排除旧材料\n')
        self.claude('c', ['日报增加一段结论。', '明白。'], start=120)
        Model.calls.clear()
        Model.override['summary'] = dict(overview='局部概览', focus=[dict(text='新日报重点', projects=['P1'])])
        self.build('--project', 'cedar')
        self.assertIn('summary', self.stages())
        for stage, user, _ in Model.calls:
            self.assertNotIn('其他项目私有正文', user, stage)
            self.assertNotIn('birch', user, stage)
        self.assertIn('人工前言', self.read())
        self.assertIn('其他项目私有正文', self.read())
        for required in ('人工查阅提示', '## 待处理', '月末例外待查', '## 整理约束', '排除旧材料',
                         '[birch](MEMORY.md#birch)', '旧周报重点', '新日报重点', '2026-12-03'):
            self.assertIn(required, self.read(summary))
        self.assertEqual(self.build('--project', 'cedar')['calls'], {})

    def test_manual_note_changes_are_detected_and_dates_come_from_content(self):
        self.claude('a', ['日报工作日生成。', '好的。'])
        self.build()
        path, _ = self.note('cedar')
        self.write(path, self.read(path).replace('2026-12-01', '1998-11-02').replace('工作日生成', '人工核对后生成'))
        Model.calls.clear()
        self.build('--stage', 'p3')
        self.assertEqual(self.stages(), ['compose', 'summary'])
        self.assertIn('人工核对后生成', Model.calls[0][1])
        self.assertIn('1998-11-02', self.read('memory_summary.md'))
        self.assertEqual(self.build('--stage', 'p3')['calls'], {})

    def test_habits_require_independent_direct_user_evidence(self):
        shared = '请默认用中文回答。'
        for num, project in enumerate((fixture.CEDAR, fixture.BIRCH)):
            self.claude('a%d' % num, [shared, '项目%d收到。' % num, '这次授权合并。', '好。'], project=project, start=60 * num)
        Model.override['compose'] = lambda text: dict(body='- %s 这次授权合并。评审就改。[%s]' %
                                                      (shared, Model.blocks(text)[0][0]))
        Model.override['summary'] = dict(overview='协作', habits=[dict(text=text, projects=['P1', 'P2'])
                                                               for text in (shared, '评审就改。', '这次授权合并。', '默认使用 squash 合并。')])
        self.build()
        habits = self.read('memory_summary.md').partition('## 通用协作习惯')[2].partition('## 索引')[0]
        self.assertIn(shared, habits)
        self.assertNotRegex(habits, '评审|授权|合并')

    def test_explicit_global_instruction_requires_a_verifiable_user_message(self):
        requirement = '所有项目统一用中文回答。'
        self.claude('a', [requirement, '请默认先改再评审。'])
        Model.override['compose'] = dict(body='- %s [N1]\n- 请默认先改再评审。 [N1]' % requirement)
        Model.override['summary'] = dict(overview='协作', habits=[dict(text=text, projects=['P1'])
                                                               for text in (requirement, '请默认先改再评审。')])
        self.build()
        self.assertIn(requirement, self.read('memory_summary.md'))
        self.assertNotIn('先改再评审', self.read('memory_summary.md'))

    def test_heading_does_not_count_as_evidence(self):
        self.claude('a', ['日报工作日生成。', '好的。'])
        Model.override['compose'] = dict(body='### 规则 [N1]')
        self.build(code=3)
        self.assertFalse(self.manifest()['projects']['cedar']['composed'])

    def test_legacy_overview_and_manual_navigation_survive_partial_refresh(self):
        self.two_projects()
        self.build()
        path = 'sources/manifest.json'
        manifest = self.manifest()
        manifest['overview'] = {'digest': 'legacy'}
        self.write(path, json.dumps(manifest))
        summary = 'memory_summary.md'
        self.write(summary, self.read(summary).replace('## 近期重点', '## 近期重点\n\n- 旧周报说明') +
                   '\n人工查阅路线\n\n## 待处理\n\n- 有疑问请先核对。\n')
        self.claude('c', ['日报增加一段结论。', '好的。'], start=120)
        self.build('--project', 'cedar')
        new = self.read(summary)
        self.assertIn('旧周报说明', new)
        self.assertIn('人工查阅路线', new)
        self.assertIn('有疑问请先核对。', new)
        self.assertEqual(new.count('| [cedar](MEMORY.md#cedar)'), 1)
        self.assertRegex(new, r'(?m)^\| \[cedar\].*2026-12-03 \|$')

    def test_partial_archive_cannot_use_another_projects_definition(self):
        self.two_projects()
        self.build()
        own_path, _ = self.note('cedar')
        other_path, _ = self.note('birch')
        source = self.read().replace(own_path, other_path)
        self.write('MEMORY.md', source)
        self.claude('c', ['日报有新要求。', '收到。'], start=120)
        Model.calls.clear()
        self.build('--project', 'cedar', code=3)
        self.assertNotIn('compose', self.stages())
        self.assertNotIn('summary', self.stages())
        self.assertEqual(source, self.read())

    def seed_two_wrong_restorations(self, *, same_day=False):
        names = ('日报', '周报')
        for i, name in enumerate(names):
            self.claude('send%d' % i, ['现在恢复自动发送%s。' % name + '保存相关记录。' * 190, '好。'],
                        start=i * (10 if same_day else 60))
        Model.override['group'] = dict(topics=[dict(title=n, members=['s%d' % i]) for i, n in enumerate(names, 1)])

        def distill(text):
            name = next(n for n in names if '主题：' + n in text)
            return dict(title=name, body='### 当前有效\n- 已恢复自动发送%s。 [s1]\n- %s [s1]' % (name, '保存相关记录。' * 190))

        Model.override['distill'] = distill
        self.build('--stage', 'p1', '--stage', 'p2')
        numbers = self.manifest()['numbers']
        refs = {n: 'N%d' % next(number for path, number in numbers.items() if n in path) for n in names}
        Model.override['compose'] = dict(body='\n'.join('- 已恢复自动发送%s。 [%s]' % (n, refs[n]) for n in names))
        Model.override['summary'] = dict(overview='旧入口概览。')
        self.build()
        old = self.read().replace('已恢复自动发送', '已恢复自动发送双').replace(
            '## cedar\n', '## cedar\n\n人工批注：保留签收单。\n')
        self.write('MEMORY.md', old)
        self.write('memory_summary.md', self.read('memory_summary.md') + '\n人工导航：查签收单。\n')
        Model.calls.clear()

        def correct(text):
            (ref, _, _), = Model.blocks(text)
            name = next(n for n in names if refs[n] == ref)
            index = 1 if same_day else names.index(name) + 1
            return dict(body='- 已恢复自动发送%s。 [%s]\n### 已失效\n'
                        '- 2026-12-%02d：已恢复自动发送双%s → 已恢复自动发送%s [%s]' % (name, ref, index, name, name, ref))

        Model.override['compose'] = correct
        Model.override['summary'] = dict(overview='按核对后的安排处理。')
        return old, correct, refs

    def joined_restoration(self, *, reverse=False, second_wrong=False):
        old, correct, refs = self.seed_two_wrong_restorations(same_day=True)
        first, second = sorted(refs, key=refs.get)
        pair = '[N2]、[N1]' if reverse else '[N1]、[N2]'
        stale = '- 已恢复自动发送双%s。 %s' % (first, pair)
        peer = '- 已恢复自动发送%s。 [N2]' % second
        old = old.replace('- 已恢复自动发送双%s。 [N1]' % first, stale)
        if not second_wrong:
            old = old.replace('- 已恢复自动发送双%s。 [N2]' % second, peer)
        self.write('MEMORY.md', old)

        def repair(text):
            (ref, _, _), = Model.blocks(text)
            if ref == 'N2':
                return correct(text) if second_wrong else dict(body=peer)
            return dict(body=correct(text)['body'] + '[N2]')

        Model.override['compose'] = repair
        return old, first, second, stale, repair

    def test_a_shared_old_claim_can_be_retired_by_one_supplied_note_in_either_citation_order(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                self.library = self.dir / ('joined-%d' % reverse)
                _, first, second, _, _ = self.joined_restoration(reverse=reverse)
                args = ('--stage', 'p3', '--budget', '8000')
                self.assertEqual(self.build(*args, run=False)['pending']['p3_notes'], 2)
                self.assertEqual(self.build(*args)['coverage'], 'complete')
                self.assertEqual(self.stages(), ['compose', 'compose', 'summary'])
                self.assertEqual([Model.blocks(text)[0][0] for _, text, _ in Model.calls[:2]], ['N1', 'N2'])
                current, _, history = self.read().partition('### 已失效')
                self.assertIn('已恢复自动发送%s。 [N1]' % first, current)
                self.assertIn('已恢复自动发送%s。 [N2]' % second, current)
                self.assertNotIn('已恢复自动发送双', current)
                self.assertIn('已恢复自动发送双%s → 已恢复自动发送%s [N1]、[N2]' % (first, first), history)
                self.assertEqual(self.build(*args)['calls'], {})

    def test_a_later_note_is_not_new_evidence_for_a_shared_old_claim(self):
        old, first, second, stale, repair = self.joined_restoration()
        args = ('--stage', 'p3', '--budget', '8000')
        archive = '\n### 已失效\n- 2026-12-01：已恢复自动发送双%s → 已恢复自动发送' % first
        for body in (stale, '- 已恢复自动发送%s。 [N1][N2]' % second + archive + second + ' [N1][N2]',
                     '- 已恢复自动发送%s。 [N1]' % first + archive + first + ' [N1]'):
            with self.subTest(body=body):
                Model.override['compose'] = dict(body=body)
                self.assertEqual(self.build(*args, code=3)['errors'], {'invalid_answer': 1})
                self.assertEqual(self.read(), old)
                self.assertIn('待处理', self.read('memory_summary.md'))
        Model.override['compose'] = repair
        self.assertEqual(self.build(*args)['coverage'], 'complete')

    def test_shared_retirement_does_not_publish_an_independent_later_conflict(self):
        old, _, _, _, _ = self.joined_restoration(second_wrong=True)
        args = ('--stage', 'p3', '--budget', '8000')
        first = self.build(*args, '--max-calls', '1', code=3)
        self.assertEqual(first['errors'], {'call_limit': 1})
        self.assertTrue(any('--max-calls' in d['message'] for d in first['diagnostics']))
        self.assertEqual(self.read(), old)
        self.assertIn('待处理', self.read('memory_summary.md'))
        self.assertEqual(self.build(*args)['coverage'], 'complete')
        current, _, history = self.read().partition('### 已失效')
        self.assertNotIn('已恢复自动发送双', current)
        self.assertEqual(history.count(' → '), 2)
        self.assertEqual(self.build(*args)['calls'], {})

    def test_restore_conflicts_resume_one_note_at_a_time_without_publishing_a_partial_chapter(self):
        old, correct, refs = self.seed_two_wrong_restorations()
        args = ('--stage', 'p3', '--budget', '8000')
        self.assertEqual(self.build(*args, run=False)['pending']['p3_notes'], 2)
        first = self.build(*args, '--max-calls', '1', code=3)
        self.assertEqual(first['errors'], {'call_limit': 1})
        self.assertTrue(any('--max-calls' in d['message'] for d in first['diagnostics']))
        # 未通过整章校验的两批都没有写回。重开按原章和当次范围重新核对。
        self.assertEqual(first['pending']['p3_notes'], 2)
        self.assertEqual(self.read(), old)
        self.assertIn('待处理', self.read('memory_summary.md'))
        self.assertNotIn('旧入口概览', self.read('memory_summary.md'))
        before = self.read('sources/manifest.json')
        self.assertEqual(self.build(*args, run=False)['forecast']['p3_notes'], 2)
        self.assertEqual(self.read('sources/manifest.json'), before)

        start = Model.blocks(Model.calls[0][1])[0][0]
        end = next(n for n in refs if refs[n] != start)

        def wrong_second(text):
            if Model.blocks(text)[0][0] == start:
                return correct(text)
            return dict(body='- 已恢复自动发送双%s。 [%s]' % (end, refs[end]))

        Model.override['compose'] = wrong_second
        self.assertEqual(self.build(*args, code=3)['errors'], {'invalid_answer': 1})
        self.assertEqual(self.read(), old)
        self.assertNotIn('summary', self.stages())
        Model.override['compose'] = correct
        self.assertEqual(self.build(*args)['coverage'], 'complete')
        self.assertEqual([Model.blocks(text)[0][0] for role, text, _ in Model.calls if role == 'compose'],
                         [start, start, refs[end], refs[end], start, refs[end]])
        self.assertEqual(self.stages().count('summary'), 1)
        current, _, history = self.read().partition('### 已失效')
        self.assertIn('人工批注：保留签收单。', current)
        for name in ('日报', '周报'):
            self.assertIn('已恢复自动发送%s。' % name, current)
            self.assertNotIn('已恢复自动发送双' + name, current)
            self.assertEqual(history.count('已恢复自动发送双' + name), 1)
        self.assertIn('人工导航：查签收单。', self.read('memory_summary.md'))
        self.assertEqual(self.build(*args)['calls'], {})

    def test_restarting_a_limited_repair_checks_current_scope_notes_and_manual_text(self):
        _, correct, _ = self.seed_two_wrong_restorations()
        self.claude('elsewhere', ['生成预览，不投递。', '好。'], project=fixture.BIRCH, start=120)
        Model.override.clear()
        Model.override['summary'] = dict(focus=[dict(text='独立项目保留预览。', projects=['P1'])])
        self.build('--project', 'birch')
        old = self.read()
        Model.override['compose'] = correct
        args = ('--stage', 'p3', '--project', 'cedar', '--budget', '8000')
        for _ in range(2):
            result = self.build(*args, '--max-calls', '1', code=3)
            self.assertEqual((result['errors'], result['next_stage']), ({'call_limit': 1}, 'p3'))
            self.assertEqual(self.read(), old)
            self.assertIn('待处理', self.read('memory_summary.md'))
        self.write('MEMORY.md', old.replace('保留签收单。', '本周改用纸本。'))
        path, _ = self.note('cedar')
        self.write(path, self.read(path).replace('保存相关记录。', '月末保留收据。', 1))
        Model.calls.clear()
        scope = self.build(*args, '--until', '2026-12-02', code=3)
        self.assertEqual(scope['errors'], {'section_scope': 1})
        self.assertFalse(Model.calls)
        result = self.build(*args, '--max-calls', '2', code=3)
        self.assertEqual((result['errors'], result['pending']['p3_notes']), ({'call_limit': 1}, 0))
        self.assertIn('月末保留收据。', ''.join(text for _, text, _ in Model.calls))
        self.assertIn('本周改用纸本。', self.read())
        self.assertEqual(self.read().split('## birch\n')[1], old.split('## birch\n')[1])
        self.assertIn('摘要待更新', self.read('memory_summary.md'))
        self.assertEqual(self.build(*args, '--max-calls', '1')['coverage'], 'complete')
        self.assertEqual(self.stages(), ['compose', 'compose', 'summary'])
        self.assertIn('独立项目保留预览。', self.read('memory_summary.md'))

    def test_a_batch_cannot_use_an_outstanding_error_to_introduce_another_one(self):
        old, correct, refs = self.seed_two_wrong_restorations()
        args = ('--stage', 'p3', '--budget', '8000')
        for new in ('- 已恢复自动发送月报。 [%s]' % refs['日报'], '- 已恢复自动发送双周报。 [N1][N2]'):
            def wrong(text):
                return dict(body=new + '\n' + correct(text)['body'])
            Model.override['compose'] = wrong
            result = self.build(*args, code=3)
            self.assertEqual(result['errors'], {'invalid_answer': 1})
            self.assertEqual(result['pending']['p3_notes'], 2)
            self.assertEqual(self.read(), old)
        Model.override['compose'] = correct
        self.assertEqual(self.build(*args)['coverage'], 'complete')
        self.assertEqual(self.build(*args)['calls'], {})

    def test_multi_batch_resume_only_submits_pending_notes(self):
        self.claude('a', ['日报工作日生成。', '好的。'])
        self.claude('b', ['周报改到周五。', '明白。'], start=60)
        Model.override['group'] = dict(topics=[dict(title='日报', members=['s1']), dict(title='周报', members=['s2'])])
        self.build('--stage', 'p1', '--stage', 'p2')
        for path in self.manifest()['projects']['cedar']['notes']:
            self.write(path, self.read(path).replace('### 当前有效', '内容' * 800 + '\n### 当前有效'))
        result = self.build('--stage', 'p3', '--budget', '8000', '--max-calls', '1', code=3)
        self.assertEqual(result['errors'], dict(call_limit=1))
        self.assertEqual(len(self.manifest()['projects']['cedar']['composed']), 1)
        self.assertFalse((self.library / 'memory_summary.md').exists())
        Model.calls.clear()
        self.build('--stage', 'p3', '--budget', '8000')
        self.assertEqual(self.stages(), ['compose', 'summary'])
        self.assertEqual(len(Model.blocks(Model.calls[0][1])), 1)
        self.assertIn('[N1]:', self.read())
        self.assertIn('[N2]:', self.read())

    def test_a_hold_cannot_be_added_beside_an_unreviewed_old_permission(self):
        self.claude('a', ['允许自动投递日报。', '收到。'])
        Model.override['compose'] = dict(body='### 投递\n- 允许自动投递日报。收件范围仅限组内。 [N1]')
        Model.override['summary'] = dict(overview='日报可自动投递。')
        self.build()
        self.claude('b', ['暂停投递，等我确认。', '明白。'], start=60)
        Model.override['compose'] = dict(body='- 日报暂停投递。 [N1]')
        before = self.read()
        out = self.build(code=3)
        self.assertEqual(out['errors'], dict(invalid_answer=1))
        self.assertEqual(self.read(), before)
        self.assertNotIn('日报可自动投递', self.read('memory_summary.md'))
        self.assertIn('章节待更新', self.read('memory_summary.md'))
        Model.override['compose'] = dict(body='- 日报暂停投递。 [N1]\n### 已失效\n'
                                        '- 2026-12-02：允许自动投递日报 → 日报暂停投递 [N1]')
        Model.override['summary'] = dict(overview='等候恢复投递。')
        self.build('--stage', 'p3')
        active, _, retired = self.read().partition('### 已失效')
        self.assertNotIn('允许自动投递', active)
        self.assertIn('允许自动投递', retired)
        self.assertIn('收件范围仅限组内', active)
        self.assertNotIn('章节待更新', self.read('memory_summary.md'))

    def test_an_unrelated_permission_can_be_explicitly_retained(self):
        self.claude('a', ['允许生成草稿。', '好。'])
        Model.override['compose'] = dict(body='- 允许生成草稿。 [N1]')
        self.build()
        self.claude('b', ['暂停发出预览。', '好。'], start=60)
        Model.override['compose'] = dict(body='- 暂停发出预览。 [N1]',
                                         unaffected=[dict(old='允许生成草稿。', reason='暂停的是发出预览，生成未变。')])
        self.build()
        self.assertIn('允许生成草稿。', self.read())
        self.assertIn('暂停发出预览。', self.read())

    def test_p3_preview_counts_only_allowed_work_and_does_not_write(self):
        self.two_projects()
        self.build('--stage', 'p1', '--stage', 'p2')
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.library.rglob('*') if p.is_file()}
        result = self.build('--stage', 'p3', '--project', 'cedar', run=False)
        self.assertEqual(result['forecast']['p3_projects'], 1)
        self.assertEqual(result['forecast']['p3_notes'], 1)
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in before})
        self.assertFalse((self.library / 'MEMORY.md').exists())
        self.build('--stage', 'p3', '--project', 'cedar', '--max-calls', '1', code=3)
        preview = self.build('--stage', 'p3', '--project', 'cedar', run=False)['forecast']
        self.assertEqual((preview['p3_notes'], preview['p3_projects']), (0, 1))
        self.build('--stage', 'p3', '--project', 'cedar')
        self.assertEqual(self.build('--stage', 'p3', '--project', 'cedar', run=False)['forecast']['p3_projects'], 0)
        self.assertEqual(self.build('--stage', 'p3', run=False)['forecast']['p3_projects'], 1)

    def test_reassigned_legacy_source_marks_old_claims_pending(self):
        self.claude('a', ['日报允许发送。', '好。'])
        self.build()
        before = self.read()
        manifest = self.manifest()
        manifest['sessions']['claude:a']['project'] = 'birch'
        manifest['overview'] = {'digest': 'legacy'}
        self.write('sources/manifest.json', json.dumps(manifest))
        Model.calls.clear()
        report = self.build('--stage', 'p3', code=3)
        self.assertEqual(report['errors'], {'source_reassigned': 1})
        self.assertEqual(self.read(), before)
        self.assertIn('依据归属已变化', self.read('memory_summary.md'))
        self.assertFalse(Model.calls)

    def test_summary_from_a_single_project_does_not_cover_later_projects(self):
        self.claude('a', ['第一份日报。', '好。'])
        Model.override['summary'] = dict(overview='全库只有日报。', focus=[dict(text='日报重点', projects=['P1'])])
        self.build()
        self.assertIn('全库只有日报', self.read('memory_summary.md'))
        self.claude('b', ['另有周报。', '好。'], project=fixture.BIRCH, start=60)
        Model.override['summary'] = dict(overview='新增周报。', focus=[dict(text='周报重点', projects=['P1'])])
        self.build('--project', 'birch')
        summary = self.read('memory_summary.md')
        self.assertNotIn('全库只有日报', summary)
        self.assertIn('日报重点', summary)
        self.assertIn('周报重点', summary)

    def test_manual_chapter_appears_in_the_local_index_without_a_model_call(self):
        self.claude('a', ['日报工作日生成。', '好的。'])
        self.build()
        original = self.read()
        self.write('MEMORY.md', original + '\n<!-- project:hand -->\n## 手工章节\n\n人工维护的约定。\n')
        self.assertEqual(self.build('--stage', 'p3')['calls'], {})
        self.assertIn('[手工章节](MEMORY.md#手工章节)', self.read('memory_summary.md'))
        self.assertNotIn('人工维护的约定', self.read('memory_summary.md'))

    def test_missing_note_remains_pending(self):
        self.claude('a', ['日报工作日生成。', '好的。'])
        self.build('--stage', 'p1', '--stage', 'p2')
        path, _ = self.note('cedar')
        (self.library / path).unlink()
        result = self.build('--stage', 'p3', code=3)
        self.assertEqual(result['errors'], dict(invalid_library=1))
        self.assertEqual(result['calls'], {})

    def test_summary_and_compose_respect_the_request_budget(self):
        for n in range(4):
            self.claude('s%d' % n, ['项目%d设置日报时间。' % n, '好的。'], project='/demo/p%d' % n, start=n * 60)
        Model.override['compose'] = lambda text: dict(body='- %s [%s]' % ('日期' * 510, Model.blocks(text)[0][0]))
        self.build('--budget', '8000')
        for stage, user, _ in Model.calls:
            if stage in ('compose', 'summary'):
                self.assertLessEqual(len(user.encode('utf-8')), 8000)
        self.assertEqual(len(re.findall(r'\| \[p\d\]', self.read('memory_summary.md'))), 4)
        self.assertEqual(self.build('--budget', '8000')['calls'], {})


if __name__ == '__main__':
    unittest.main()
