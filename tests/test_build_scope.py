"""从 CLI 检查已存资料与本轮可用材料的边界。"""
import json

from tests.test_build import BIRCH, BuildFixture, LONG, Model


class BuildScopeTests(BuildFixture):
    def test_exclusion_reaches_pending_cards_notes_and_preview(self):
        self.claude('short', ['不应加工的短记录。', '收到。'])
        self.claude('long', ['单会话提取也不能见到我。' + LONG, '明白。'])
        self.fact('side', '排除会话衍生出的记忆。', origin='short')
        self.build('--no-model')
        args = ('--exclude-session', 'short', '--exclude-session', 'claude:jsonl:long')
        preview = self.build(*args, run=False)
        self.assertEqual((preview['forecast']['p1_sessions'], preview['forecast']['p2_projects']), (0, 0))
        self.assertEqual(self.build(*args)['calls'], {})
        self.assertEqual(self.build('--stage', 'p2', *args)['calls'], {})
        self.assertEqual(Model.calls, [])
        self.assertEqual(len(self.manifest()['sessions']), 2)
        self.assertTrue(self.build()['calls'])

    def test_sessions_only_also_limits_previously_collected_native_material(self):
        self.claude('one', ['会话原文只看日报。', '好。'])
        self.fact('first', '原生笔记仅含周报。', origin='one')
        self.build('--sessions-only', '--no-model')
        self.assertEqual(self.manifest()['natives'], {})
        self.assertEqual(len(self.manifest()['sessions']), 1)
        self.build('--no-model')
        self.assertEqual(len(self.manifest()['natives']), 1)
        self.build('--sessions-only', '--stage', 'p2')
        self.assertIn('会话原文只看日报', str(Model.calls))
        self.assertNotIn('原生笔记仅含周报', str(Model.calls))
        self.assertEqual(len(self.manifest()['natives']), 1)
        Model.calls.clear()
        self.build('--stage', 'p2')
        self.assertIn('原生笔记仅含周报', str(Model.calls))

    def test_no_change_keeps_manifest_and_content_files_untouched(self):
        self.claude('s', ['每个月末核对编号。', '明白。'])
        self.build()
        def snapshot():
            return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.library.rglob('*') if p.is_file()}
        before = snapshot()
        self.assertEqual(self.build()['calls'], {})
        self.assertEqual(before, snapshot())

    def test_grouping_does_not_receive_private_source_tables(self):
        self.claude('s', ['只在月末处理。', '收到。'])
        self.build()
        self.claude('t', ['处理前先核对员工编号。', '收到。'], start=10)
        Model.calls.clear()
        self.build()
        self.assertIn('group', self.stages())
        for _, text, _ in Model.calls:
            self.assertNotIn('../../sources/', text)
            self.assertNotIn('<!-- ref-', text)

    def test_cached_sources_are_filtered_when_collection_is_skipped(self):
        self.claude('one', ['日报生成前人工复核。', '好。'])
        self.build('--no-model')
        for args, client in [((), 'zcode'), (('--until', '2026-12-01T08:59:00Z'), 'claude'),
                             (('--project', 'birch'), 'claude')]:
            with self.subTest(args=args, client=client):
                self.assertEqual(self.build('--stage', 'p2', *args, client=client)['calls'], {})
        self.assertEqual(Model.calls, [])
        self.assertTrue(self.build('--stage', 'p2')['calls'])

    def test_previous_note_with_an_exclusion_is_not_model_input(self):
        self.claude('exclude', ['海棠例外只在旧流程生效。', '收到。'])
        self.build()
        self.claude('next', ['日报改到下午两点。', '好。'], start=10)
        Model.calls.clear()
        self.build('--stage', 'p1', '--stage', 'p2', '--exclude-session', 'exclude')
        self.assertIn('distill', self.stages())
        self.assertFalse(any('海棠例外' in text for _, text, _ in Model.calls))
        self.assertIn('海棠例外', ''.join(f.read_text(encoding='utf-8') for f in self.library.rglob('*.md')))

    def test_rollup_marks_partial_when_one_source_fails(self):
        self.claude('other', ['正常的工作日安排。', '收到。'], project=BIRCH)
        self.claude('broken', ['这条原件的身份不一致。', '好。'])
        path = next(self.home.rglob('broken.jsonl'))
        row = json.loads(path.read_text(encoding='utf-8').splitlines()[-1])
        with path.open('a', encoding='utf-8') as file:
            file.write(json.dumps(dict(row, sessionId='another')) + '\n')
        out = self.build('--no-model', code=3)
        self.assertEqual(out['status'], 'partial')
        self.assertEqual(out['gathered']['claude']['sessions'], 1)
        self.assertTrue(out['errors'])
        self.assertEqual(out['errors'], out['gathered']['claude']['errors'])

    def test_real_jsonl_separators_round_trip(self):
        text = '复制文本里的分隔符 A\u2028B\u2029C\u0085D 仍属于一条消息。'
        self.claude('unicode', [text, '明白。'])
        self.build('--no-model')
        self.assertEqual(self.rows('unicode')[0]['text'], text)
        self.assertEqual(self.build('--stage', 'p2', run=False)['forecast']['p2_projects'], 1)
        self.assertEqual(self.build('--no-model')['gathered']['claude']['errors'], {})
        self.assertTrue(self.build()['calls'])

    def test_invalid_note_blocks_only_its_own_project(self):
        self.claude('a', ['日报每周复核。', '好。'])
        self.build('--stage', 'p1', '--stage', 'p2')
        note = next((self.library / 'notes').rglob('*.md'))
        damaged = note.read_text(encoding='utf-8').replace('## 来源', '## 待修复')
        note.write_text(damaged, encoding='utf-8')
        self.claude('b', ['受影响的后续说明。', '好。'], start=10)
        self.claude('c', ['另一个项目正常生成。', '好。'], project=BIRCH, start=20)
        Model.calls.clear()
        result = self.build('--stage', 'p1', '--stage', 'p2', code=3)
        self.assertEqual(result['errors'], {'invalid_library': 1})
        self.assertEqual(result['produced']['notes'], 1)
        self.assertEqual(note.read_text(encoding='utf-8'), damaged)
        self.assertNotIn('受影响的后续说明', str(Model.calls))
        self.assertNotIn('s:claude:b', self.manifest()['packs'])

    def test_invalid_source_shape_is_reported_as_a_library_error(self):
        self.claude('a', ['只保留月报。', '明白。'])
        self.build('--no-model')
        source = self.library / 'sources/sessions/claude/a.jsonl'
        for content in ('', '{}\n', '{"id":"m1","role":"unknown","text":"x"}\n'):
            with self.subTest(content=content):
                source.write_text(content, encoding='utf-8')
                self.assertEqual(self.build('--stage', 'p2', run=False, code=2)['error'], 'invalid_library')
        self.assertFalse(Model.calls)

    def test_recover_missing_sources_by_collecting_the_same_input(self):
        self.claude('x', ['周末只整理笔记。', '明白。'])
        self.fact('original', '约定仍然有效。')
        self.build('--no-model')
        originals = {path: path.read_bytes() for path in (self.library / 'sources').rglob('*.jsonl')}
        self.assertEqual(len(originals), 2)
        for path in originals:
            path.unlink()
        report = self.build('--no-model')['gathered']['claude']
        self.assertEqual((report['sessions'], report['natives']), (1, 1))
        self.assertEqual(originals, {path: path.read_bytes() for path in originals})

    def test_reject_invalid_window_before_opening_library(self):
        for options in [('--since', 'not-a-date'), ('--until', '2026-02-29'),
                        ('--since', '2026-12-02', '--until', '2026-12-02T00:00:00Z')]:
            with self.subTest(options=options):
                out = self.build(*options, '--no-model', code=2)
                self.assertEqual(out['error'], 'invalid_period')
                self.assertFalse(self.library.exists())

    def test_unreadable_note_is_reported_without_overwriting_it(self):
        self.claude('a', ['当月只核对两次。', '收到。'])
        self.build('--stage', 'p1', '--stage', 'p2')
        note = next((self.library / 'notes').rglob('*.md'))
        note.write_bytes(b'\xff\xfe')
        result = self.build('--stage', 'p3', code=3)
        self.assertEqual(result['errors'], {'invalid_library': 1})
        self.assertEqual(note.read_bytes(), b'\xff\xfe')
        self.assertEqual(result['calls'], {})

    def test_changed_or_missing_evidence_never_reaches_composition(self):
        self.claude('a', ['每周一复核数量。', '好的。'])
        self.build('--stage', 'p1', '--stage', 'p2')
        Model.calls.clear()
        note = next((self.library / 'notes').rglob('*.md'))
        original = note.read_text(encoding='utf-8')
        for old, new in [('[S1]', '[S90]'), ('a.jsonl', 'other.jsonl'), ('## 来源', '## 丢失的来源')]:
            with self.subTest(change=old):
                self.assertIn(old, original)
                note.write_text(original.replace(old, new), encoding='utf-8')
                result = self.build('--stage', 'p3', code=3)
                self.assertIn('invalid_library', result['errors'])
                self.assertFalse(self.manifest()['projects']['cedar']['composed'])
        note.write_text(original, encoding='utf-8')
        (self.library/'sources/sessions/claude/a.jsonl').unlink()
        self.assertEqual(self.build('--stage', 'p3', code=3)['errors'], {'invalid_library': 1})
        self.assertFalse(Model.calls)
