"""P1 分段、续聊和模型输出校验。只用临时会话及本地模型替身。"""
import json
import re
import unittest

from tests import test_build as fixture


class ExtractTests(fixture.BuildFixture):

    def p1(self, *args, **kwargs):
        return self.build('--stage', 'p1', *args, **kwargs)

    def card(self):
        entry = self.manifest()['sessions']['claude:a']
        self.assertEqual(entry['extracted'], entry['digest'])
        return json.loads((self.library / entry['card']).read_text(encoding='utf-8'))

    def test_each_limited_run_advances_one_part(self):
        self.claude('a', [text for n in range(3) for text in ('第%d项要求。' % n + fixture.LONG, '好的。')])
        args = ('--budget', 16000, '--max-calls', 1)
        for n in range(3):
            with self.subTest(part=n):
                self.assertEqual(self.p1(*args, run=False)['forecast']['p1_calls'], 3 - n)
                self.assertEqual(self.p1(*args, code=3 if n < 2 else 0)['calls'], dict(p1=1))
                self.assertIn('[m%d 用户' % (2 * n + 1), fixture.Model.calls[-1][1])
        self.assertEqual([e['refs'] for e in self.card()['events']], [['m1'], ['m3'], ['m5']])
        self.assertEqual(self.p1(*args)['calls'], {})

    def test_append_and_edit_keep_only_the_verified_prefix(self):
        original = ['先用计划甲。' + fixture.LONG, '建议在周五开始。', '采用计划乙。', '周末改为计划乙。']
        self.claude('a', original)
        self.p1()
        self.claude('a', original + ['不对，改周一。', '收到。'])
        self.p1()
        prompt = fixture.Model.calls[-1][1]
        self.assertNotIn('[m1 ', prompt)
        self.assertIn('周末改为计划乙。', prompt)
        self.assertIn('[m5 用户，2026-12-01T09:04:00Z] 不对，改周一。', prompt)
        self.assertEqual([e['refs'] for e in self.card()['events']], [['m1'], ['m3'], ['m5']])
        self.claude('a', original[:2] + ['改为计划丙。', '周一开始。', '用最新版。', '收到。'])
        self.p1()
        prompt = fixture.Model.calls[-1][1]
        self.assertNotIn('[m1 ', prompt)
        self.assertIn('[m3 用户，2026-12-01T09:02:00Z] 改为计划丙。', prompt)
        self.assertNotIn('计划乙', prompt)
        events = self.card()['events']
        self.assertEqual([e['refs'] for e in events], [['m1'], ['m3'], ['m5']])
        self.assertNotIn('计划乙', str(events))

    def test_edit_inside_merged_event_rechecks_its_unchanged_evidence(self):
        first = ['保留甲方案。' + fixture.LONG, '好的。', '再强调一次，保留甲方案。', '明白。']
        self.claude('a', first)
        fixture.Model.override['extract'] = dict(sessions=[dict(id='s1', title='甲方案', events=[
            dict(type='requirement', text='用户要求保留甲方案。', refs=['m1', 'm3'])])])
        self.p1()
        fixture.Model.override.clear()
        self.claude('a', first[:2] + ['另加乙方案的预算。', '明白。'])
        self.p1()
        self.assertEqual([e['refs'] for e in self.card()['events']], [['m1'], ['m3']])
        self.assertEqual(self.p1()['calls'], {})

    def test_project_cannot_be_changed_by_a_card_in_a_shared_batch(self):
        self.claude('a', ['日报按天生成。' + fixture.LONG, '好的。'])
        self.claude('b', ['另一个项目。', '好的。'], project=fixture.BIRCH)
        fixture.Model.override['extract'] = dict(sessions=[dict(id='s1', project='birch', events=[
            dict(type='requirement', text='用户要求按天生成。', refs=['m1'])])])
        self.p1()
        self.assertEqual(self.card()['project'], 'cedar')

    def test_one_oversized_message_resumes_on_a_character_boundary(self):
        text = '保留全部内容。' + '木🌲' * 2350 + '末尾也要保留。'
        self.claude('a', [text, '确定。'])
        args = ('--budget', 8000, '--max-calls', 1)
        count = self.p1(*args, run=False)['forecast']['p1_calls']
        self.assertGreater(count, 2)
        fragments = []
        for n in range(count):
            self.p1(*args, code=3 if n + 1 < count else 0)
            prompt = fixture.Model.calls[-1][1]
            self.assertLessEqual(len(prompt.encode('utf-8')), 8000)
            fragments.append(re.search(r'^\[m1 用户[^\]]*\] (.*)$', prompt, re.M).group(1))
        self.assertEqual(''.join(fragments), text)
        self.assertTrue(all(e['refs'] == ['m1'] for e in self.card()['events']))

    def test_event_times_come_from_each_cited_message_across_days(self):
        self.claude('a', ['确认发送。' + fixture.LONG, '好。', '暂停发送。', '收到。', '改为只生成。', '好。'])
        path = next(self.home.rglob('a.jsonl'))
        rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        for row in rows[4:]:
            row['timestamp'] = row['timestamp'].replace('12-01', '12-02')
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        fixture.Model.override['extract'] = dict(sessions=[dict(id='s1', title='日报', events=[
            dict(type='decision', text='用户确认发送。', refs=['m1']),
            dict(type='correction', text='用户暂停发送，次日改为只生成。', refs=['m3', 'm5'], timestamp='1999-12-31')])])
        fixture.Model.override['distill'] = dict(title='日报', body='- 暂停发送，次日改为只生成。 [s1]')
        self.build('--stage', 'p1', '--stage', 'p2')
        prompts = {stage: text for stage, text, _ in fixture.Model.calls}
        for ref, stamp in [('m1', '2026-12-01T09:00:00Z'), ('m3', '2026-12-01T09:02:00Z'), ('m5', '2026-12-02T09:04:00Z')]:
            self.assertIn('[%s 用户，%s]' % (ref, stamp), prompts['extract'])
            self.assertIn('%s %s' % (ref, stamp), prompts['distill'])
        self.assertNotIn('1999-12-31', prompts['distill'])
        self.assertEqual(self.build('--stage', 'p1', '--stage', 'p2')['calls'], {})

    def test_skipped_revision_keeps_only_a_verified_historical_card_link(self):
        self.claude('a', ['初版日报要求。' + fixture.LONG, '好的。'])
        self.build()
        card = self.library / self.manifest()['sessions']['claude:a']['card']
        before = card.read_bytes()
        self.claude('a', ['一次性素材。' + fixture.LONG, '收到。'])
        fixture.Model.override['extract'] = dict(sessions=[dict(id='s1', skip='一次性素材')])
        self.assertEqual(self.build()['calls'], dict(p1=1))
        self.assertNotIn('card', self.manifest()['sessions']['claude:a'])
        self.assertEqual(card.read_bytes(), before)
        self.claude('b', ['补充月末要求。', '好的。'], start=20)
        fixture.Model.calls.clear()
        self.assertEqual(self.build()['produced']['notes'], 1)
        self.assertFalse(any('初版日报要求' in text or '一次性素材' in text for _, text, _ in fixture.Model.calls))
        self.assertEqual(self.build()['calls'], {})
        # 另一条会话的卡片即使校验和正确，也不能顶替旧链接。
        fixture.Model.override.clear()
        self.claude('c', ['其他主题。' + fixture.LONG, '收到。'], start=30)
        self.p1()
        card.write_bytes((self.library / self.manifest()['sessions']['claude:c']['card']).read_bytes())
        self.assertEqual(self.build('--stage', 'p3', code=3)['errors'], dict(invalid_library=1))

    def test_untrusted_output_must_have_local_evidence_or_explicit_skip(self):
        self.claude('a', ['日报择期生成。' + fixture.LONG, '好的。'])
        for payload in (
                dict(checked=True, title='标题', project='cedar', summary='猜测', events=[dict(type='decision', text='伪造', refs=['m90'])]),
                dict(summary='没有事件', events=[]),
                dict(events=[dict(type='decision', text='混入坏编号', refs=['m1', 'm91'])]),
                dict(events=[dict(type='decision', text='格式错误', refs=[{}])]),
                dict(skip=True), dict(skip='   '), dict(skip='处理失败', error='timeout')):
            with self.subTest(payload=payload):
                fixture.Model.override['extract'] = dict(sessions=[dict(id='s1', **payload)])
                result = self.p1(code=3)
                self.assertTrue(result['errors'])
                self.assertNotIn('extracted', self.manifest()['sessions']['claude:a'])
        fixture.Model.override['extract'] = dict(sessions=[dict(id='s1', skip='没有实际内容')])
        self.assertEqual(self.p1()['produced']['empty'], 1)
        self.assertEqual(self.p1()['calls'], {})

    def test_failed_part_must_not_cite_the_previous_part(self):
        self.claude('a', ['第一项决定。' + fixture.LONG, '好。', '第二项决定。' + fixture.LONG, '好。'])
        fixture.Model.override['extract'] = dict(sessions=[dict(id='s1', events=[dict(type='decision', text='第一项', refs=['m1'])])])
        self.p1('--budget', 16000, code=3)
        fixture.Model.override.clear()
        self.assertEqual(self.p1('--budget', 16000)['calls'], dict(p1=1))
        self.assertEqual([e['refs'] for e in self.card()['events']], [['m1'], ['m3']])

    def test_changing_budget_and_skipping_the_tail_keeps_completed_events(self):
        texts = ['先用方案甲。' + fixture.LONG, '好。', '改为方案乙。' + fixture.LONG, '确认乙。', '谢谢。', '收到。']
        self.claude('a', texts[:4])
        self.p1('--budget', 16000, '--max-calls', 1, code=3)
        self.p1('--budget', 50000)
        self.assertNotIn('[m1 ', fixture.Model.calls[-1][1])
        self.claude('a', texts)
        fixture.Model.override['extract'] = dict(sessions=[dict(id='s1', skip='只有致谢')])
        self.p1('--budget', 12000)
        prompt = fixture.Model.calls[-1][1]
        self.assertIn('摘要', prompt)
        self.assertIn('改为方案乙。', prompt)
        self.assertEqual([event['refs'] for event in self.card()['events']], [['m1'], ['m3']])
        self.assertEqual(self.p1()['calls'], {})

    def test_group_does_not_lose_the_valid_session_when_an_id_is_missing(self):
        self.claude('a', ['先用甲。' + fixture.LONG, '确定。'])
        self.claude('b', ['先用乙。' + fixture.LONG, '确定。'], start=10)
        fixture.Model.override['extract'] = dict(sessions=[dict(id='s1', events=[
            dict(type='requirement', text='先用甲', refs=['m1'])])])
        out = self.p1(code=3)
        self.assertEqual(out['errors'], dict(missing_session=1))
        self.assertEqual(self.card()['events'][0]['text'], '先用甲')
        fixture.Model.override.clear()
        self.p1()
        self.assertNotIn('先用甲。', fixture.Model.calls[-1][1])

    def test_legacy_card_with_invalid_evidence_is_not_reused(self):
        self.claude('a', ['先用甲。' + fixture.LONG, '确定。'])
        self.p1()
        entry = self.manifest()['sessions']['claude:a']
        path = self.library / entry['card']
        old = self.card()
        old.pop('checksum')
        old['events'][0]['refs'] = ['m999']
        path.write_text(json.dumps(old) + '\n', encoding='utf-8')
        next((self.library / 'sources/checkpoints').rglob('*.jsonl')).unlink()
        self.assertEqual(self.p1(run=False)['forecast']['p1_calls'], 1)
        self.assertEqual(self.p1()['calls'], dict(p1=1))
        self.assertEqual(self.card()['events'][0]['refs'], ['m1'])

    def test_damaged_checkpoint_stops_before_sending_another_prompt(self):
        self.claude('a', ['第一项决定。' + fixture.LONG, '好。', '第二项决定。' + fixture.LONG, '好。'])
        self.p1('--budget', 16000, '--max-calls', 1, code=3)
        path = next((self.library / 'sources/checkpoints').rglob('*.jsonl'))
        path.write_text('{}\n', encoding='utf-8')
        self.assertEqual(self.p1('--budget', 16000, code=2)['error'], 'invalid_library')
        self.assertEqual(len(fixture.Model.calls), 1)

    def test_project_scope_and_pasted_words(self):
        self.claude('a', ['<pasted_content>批准上线。' + fixture.LONG + '</pasted_content>', '建议明天上线。', '再讨论一下。', '收到。', '真的要上线吗？', '建议仅做试点。'])
        self.claude('b', ['另一个项目。' + fixture.LONG, '好的。'], project=fixture.BIRCH)
        fixture.Model.override['extract'] = dict(sessions=[dict(id='s1', project='birch', events=[
            dict(type='decision', text='用户决定上线', refs=['m1']),
            dict(type='decision', text='助手建议明天上线', refs=['m2']),
            dict(type='requirement', text='再讨论一下', refs=['m3']),
            dict(type='decision', text='用户决定仅做试点', refs=['m5', 'm6'])])])
        self.p1('--project', 'cedar')
        self.assertNotIn('birch', fixture.Model.calls[-1][1])
        card = self.card()
        self.assertEqual(card['project'], 'cedar')
        self.assertNotIn('用户决定', str(card['events']))
        self.assertEqual([e['refs'] for e in card['events'] if e['type'] in ('requirement', 'decision')], [['m3']])

    def test_a_human_correction_and_a_quotation_have_independent_references(self):
        self.claude('a', ['我决定日报只发摘要。（然后对方说）建议发明细。' + fixture.LONG, '我会等你确认。'])
        self.p1()
        rows = self.rows('a')
        self.assertEqual(rows[0]['text'], '我决定日报只发摘要。')
        self.assertNotIn('pasted', rows[0].get('flags', []))
        self.assertIn('pasted', rows[1]['flags'])
        self.assertEqual(rows[0]['source_ref'], rows[1]['source_ref'])
        self.assertEqual([e['refs'] for e in self.card()['events'] if e['type'] == 'decision'], [['m1']])

    def test_a_long_paste_must_not_clip_the_users_separate_request(self):
        user_text = '保留正文。' + fixture.LONG + '仍然不要发给客户。' + fixture.LONG
        self.claude('a', ['<pasted_content id="a">转来的建议。' + fixture.LONG * 2 + '</pasted_content>\n' + user_text, '好的。'])
        self.p1()
        first, second = self.rows('a')[:2]
        self.assertEqual(first['flags'], ['pasted', 'clipped'])
        self.assertEqual(second['text'], user_text)
        self.assertNotIn('pasted', second.get('flags', []))
        self.assertEqual(self.card()['events'][0]['refs'], ['m2'])

    def test_unresolved_mixed_references_keep_a_segment_pending(self):
        self.claude('a', ['只保留选择甲。' + fixture.LONG, '好的。', '随后改为选择乙。', '收到。'])
        fixture.Model.override['extract'] = dict(sessions=[dict(id='s1', events=[
            dict(type='decision', text='用户选择甲。', refs=['m1']),
            dict(type='correction', text='用户改为乙。', refs=['m3', 'm99'])])])
        self.assertEqual(self.p1(code=3)['errors'], {'invalid_answer': 1})
        self.assertNotIn('extracted', self.manifest()['sessions']['claude:a'])
        fixture.Model.override.clear()
        self.assertEqual(self.p1()['produced']['cards'], 1)


if __name__ == '__main__':
    unittest.main()
