"""候选预算、来源身份、跨页续读及项目范围回归。仅使用隔离合成来源。"""
from contextlib import closing, redirect_stdout, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
from unittest import mock

from tests.test_client_memory import MemoryFixture
from client_readers import cli, common, memory, projects, sessions
from client_readers.clients import antigravity, zcode


def uid(n):
    return f'00000000-0000-4000-8000-{n:012d}'


class ReaderScopeTests(MemoryFixture):
    def test_zcode_large_inventory_opens_only_selected_notes(self):
        root = self.home / '.zcode/cli/memories/projects' / zcode.key(str(self.project)) / 'memory'
        paths = [self.put(root / f'{n:03}.md', f'Maple {n}') for n in range(565)]
        self.zdb([('demo', str(self.project), None)])
        with mock.patch.object(zcode, 'database', wraps=zcode.database) as db, \
                mock.patch.object(memory, 'read_file_bytes', wraps=memory.read_file_bytes) as read:
            pages = list(self.run_memory('zcode', 'files', '--format', 'jsonl'))
            self.assertEqual([len(page['items']) for page in pages], [40] * 14 + [5])
            self.assertIsNone(pages[-1]['next_offset'])
            read.assert_not_called()
            chosen = [paths[i] for i in (0, 39, 40, 564)]
            result = self.run_memory('zcode', 'read', '--path', *chosen)
            self.assertEqual(len(result['items']), 4)
            self.assertEqual([c.args[0]['path'] for c in read.call_args_list], [str(p) for p in chosen])
            db.assert_not_called()
            owners = list(self.run_memory('zcode', 'files', '--format', 'jsonl', '--resolve-project'))
            db.assert_called_once()
            self.assertEqual(read.call_count, 4)
            self.assertEqual(owners[-1]['items'][-1]['project']['path'], str(self.project))

    def test_maple_memory_only_sources_skip_history_even_with_session_files(self):
        samples = Path(__file__).resolve().parents[1] / 'evals/v1.10.0'
        paths = {
            'codex': {'codex-v1': '.codex/memories/rollout_summaries/maple.md',
                      'codex-v2': '.codex/memories_v2/rollout_summaries/maple.md',
                      'maintenance': '.codex/memories/rollout_summaries/maintenance.md'},
            'zcode': {'zcode': '.zcode/cli/memories/projects/maple/memory/export.md'},
            'claude': {'claude': '.claude/projects/Maple/memory/export.md'},
            'qodercn': {'qodercn': '.qoder-cn/memory/topic.md'},
            'workbuddy': {'workbuddy': '.workbuddy/memory/2026-01-01.md'},
            'antigravity': {},
        }
        for client, files in paths.items():
            for name, path in files.items():
                source = samples / (name + '.md')
                self.put(path, '无关主题' if client in ('qodercn', 'workbuddy') else source.read_text(encoding='utf-8'))
        history = self.jsonl('.claude/projects/Maple/one.jsonl', [
            dict(type='user', sessionId='demo', cwd='/work/Maple', uuid='u', message=dict(content='history'))])
        self.put('.gemini/antigravity-cli/brain/demo/transcript.jsonl', 'history')
        self.put('.zcode/cli/db/db.sqlite', 'not a real database')
        before = self.snapshot()
        original = Path.open
        seen = []
        def record(path, *args, **kwargs):
            seen.append(path)
            return original(path, *args, **kwargs)
        with mock.patch.object(Path, 'open', record), \
                mock.patch.object(sqlite3, 'connect', side_effect=AssertionError('unexpected SQL')), \
                mock.patch.object(zcode, 'database', side_effect=AssertionError('unexpected DB')):
            for client, files in paths.items():
                seen.clear()
                inventory = self.run_memory(client, 'files')
                self.assertEqual(seen, [], client)
                self.assertEqual({Path(i['path']) for i in inventory['items']},
                                 {self.home / p for p in files.values()}, client)
                selected = [self.home / p for name, p in files.items() if name != 'maintenance']
                if not selected:
                    continue
                out = self.run_memory(client, 'read', '--path', *selected)
                self.assertEqual([p.resolve() for p in seen], [p.resolve() for p in selected])
                self.assertEqual(out['warnings'], [])
                if client == 'codex':
                    self.assertEqual([i['native_session']['id'] for i in out['items']], ['maple-export'] * 2)
                self.assertTrue(all(i['text'] for i in out['items']))
            # 负对照：同样是 memory 命令，显式归属解析会读 Claude 会话。
            self.run_memory('claude', 'files', '--resolve-project')
            self.assertIn(history, seen)
        self.assertEqual(before, self.snapshot())

    def test_codex_media_removed_before_view_search_and_paging(self):
        payload = 'QWJj' * 50000
        blocks = [{'type': 'input_text', 'text': '开始检查'},
                  {'type': 'input_image', 'image_url': 'data:image/png;base64,' + payload},
                  {'type': 'input_text', 'text': '仅限外发'}]
        rows = [dict(type='session_meta', payload=dict(id='demo'))]
        for i, (kind, output) in enumerate([('function_call_output', blocks),
                                            ('custom_tool_call_output', json.dumps(blocks))]):
            rows.append(dict(type='response_item', payload=dict(type=kind, call_id=str(i), output=output)))
        source = self.jsonl('rollout-demo.jsonl', rows)
        for view in ('process', 'full'):
            out = self.query('codex', 'read', '--root', source, '--view', view)
            self.assertEqual([item['call_id'] for item in out['items']], ['0', '1'])
            for item in out['items']:
                self.assertIsNone(item['next_text_offset'])
                self.assertEqual(item['text_chars'], len(item['text']))
                data = json.loads(item['text'])
                self.assertEqual(data, [blocks[0], common.MEDIA_PLACEHOLDER, blocks[2]])
            self.assertNotIn('QWJj', json.dumps(out))
        self.assertFalse(self.query('codex', 'read', '--root', source, '--view', 'dialogue')['items'])
        for term, count in [('QWJj', 0), ('仅限外发', 2)]:
            hits = self.query('codex', 'search', '--root', source, '--view', 'process', '--query', term)
            self.assertEqual(len(hits['items']), count)
            self.assertNotIn('QWJj', json.dumps(hits))

    def test_claude_distinct_media_survive_deduplication(self):
        def row(payload):
            image = dict(type='image', source=dict(type='base64', media_type='image/png', data=payload))
            block = dict(type='tool_result', tool_use_id='c', content=[image])
            return dict(type='user', uuid='same', sessionId='demo', message=dict(content=[block]))
        source = self.jsonl('demo.jsonl', [row('QUFB'), row('QkJC'), row('QkJC')])
        out = self.query('claude', 'read', '--root', source, '--view', 'process')
        self.assertEqual(len(out['items']), 2)
        self.assertEqual(len({item['source_ref'] for item in out['items']}), 2)
        for item in out['items']:
            self.assertEqual(json.loads(item['text']), [common.MEDIA_PLACEHOLDER])

    def test_tool_media_and_credentials_preserve_business_data(self):
        normal = dict(data='QWJj' * 500, url='https://example.org/plot.png', label='密钥轮换说明')
        value = dict(normal=normal, reasoning='hidden', nested=[
            dict(type='input_audio', input_audio=dict(data='AUDIO_DEMO', format='wav')),
            dict(source=dict(type='base64', media_type='image/png', data='IMAGE_DEMO')),
            dict(type='thinking', text='hidden'), {'服务器登录口令': ['SECRET_DEMO']},
            {'密钥': dict(value='SECRET_DEMO')}, '前 data:audio/ogg;base64,QUJD 后'])
        for raw in (value, json.dumps(value)):
            parsed = json.loads(common.tool_text(raw))
            self.assertEqual(parsed, {'normal': normal, 'nested': [
                common.MEDIA_PLACEHOLDER, common.MEDIA_PLACEHOLDER,
                {'服务器登录口令': '[REDACTED]'}, {'密钥': '[REDACTED]'},
                '前 ' + common.MEDIA_PLACEHOLDER + ' 后']})

    def test_chinese_preflight_before_sections_search_and_jsonl(self):
        source = self.put('.codex/memories/MEMORY.md',
                          '---\n密钥: [SYNTHETIC_A, SYNTHETIC_B]\n---\n'
                          '# 服务器登录口令：SYNTHETIC_C\n数据库密码 = "SYNTHETIC_D\nSYNTHETIC_E"\n'
                          '开始 ![预览](data:image/png;base64,QUJDRA==) 结束\n# 保留\n结论\n')
        pages = list(self.run_memory('codex', 'read', '--path', source, '--format', 'jsonl',
                                     '--outline', '--max-chars', 7))
        joined = ''.join(p['items'][0]['text'] for p in pages)
        self.assertNotIn('SYNTHETIC_', json.dumps(pages) + joined)
        self.assertNotIn('QUJDRA', joined)
        self.assertIn('开始', joined)
        self.assertIn('结束', joined)
        self.assertEqual(pages[0]['items'][0]['frontmatter']['密钥'], '[REDACTED]')
        for extra in ([], ['--catalog-metadata']):
            part = self.run_memory('codex', 'read', '--path', source, '--section', 1, *extra)['items'][0]
            self.assertEqual(part['text_offset'], joined.index('# 保留'))
            self.assertEqual(part['text'], '# 保留\n结论\n')
            self.assertFalse(self.run_memory('codex', 'search', '--query', 'SYNTHETIC_', *extra)['items'])

    def test_embedded_tool_json_and_broken_media(self):
        inner = dict(source=dict(type='base64', data='SYNTHETIC_IMAGE'), text='说明',
                     password=['SYNTHETIC_PASSWORD'])
        result = json.loads(common.tool_text(dict(content=json.dumps(inner))))
        self.assertEqual(json.loads(result['content']), dict(source=common.MEDIA_PLACEHOLDER,
                         text='说明', password='[REDACTED]'))
        self.assertEqual(common.tool_text(json.dumps(json.dumps(inner))), result['content'])
        self.assertEqual(common.tool_text('data:image/png;base64,QUJD. End'), common.MEDIA_PLACEHOLDER + '. End')
        self.assertEqual(common.tool_text('图 data:image/png;base64,QUJD，结束'),
                         '图 ' + common.MEDIA_PLACEHOLDER + '，结束')
        for value in ('data:image/png;base64,QUJD\nREVGRw==', 'data:image/png;base64,',
                      '{"type":"input_audio","data":"SYNTHETIC_CLIP'):
            with self.subTest(value=value), self.assertRaises(common.PreflightError):
                common.tool_text(value)

    def test_markdown_secret_labels_and_error_output(self):
        for label in ('**登录密码**：', 'API Key: ', '访问令牌=', '服务器口令：'):
            text = f'{label}“SYNTHETIC_ONLY”，保留后文'
            self.assertEqual(common.redact(text), f'{label}“[REDACTED]”，保留后文')
        out, err = StringIO(), StringIO()
        with mock.patch.object(Path, 'home', return_value=self.home), redirect_stdout(out), redirect_stderr(err), \
                mock.patch.object(memory, 'run', side_effect=OSError('密钥：SYNTHETIC_ERROR')):
            code = cli.main('codex', ['memory', 'files'])
        self.assertEqual(code, 2)
        self.assertNotIn('SYNTHETIC_', out.getvalue() + err.getvalue())
        self.assertIn('[REDACTED]', json.loads(out.getvalue())['error'])

    def test_preflight_failure_stops_batch_without_echo(self):
        bad = self.put('.codex/memories/MEMORY.md', '密钥："SYNTHETIC_HEAD\nSYNTHETIC_TAIL')
        next_file = self.put('.codex/memories/memory_summary.md', 'SHOULD_NOT_BE_READ')
        out, err = StringIO(), StringIO()
        with mock.patch.object(Path, 'home', return_value=self.home), redirect_stdout(out), redirect_stderr(err), \
                mock.patch.object(memory, 'read_file_bytes', wraps=memory.read_file_bytes) as opened:
            code = cli.main('codex', ['memory', 'read', '--path', str(bad), str(next_file)])
        self.assertEqual(code, 2)
        self.assertEqual(opened.call_count, 1)
        self.assertTrue(json.loads(out.getvalue())['error'].startswith('privacy_precheck_failed'))
        self.assertNotIn('SYNTHETIC_', out.getvalue() + err.getvalue())
        self.assertNotIn('SHOULD_NOT_BE_READ', out.getvalue() + err.getvalue())

    def test_preflight_error_does_not_print_internal_exception(self):
        path = self.put('.codex/memories/MEMORY.md', 'SYNTHETIC_ONLY')
        out, err = StringIO(), StringIO()
        with mock.patch.object(Path, 'home', return_value=self.home), redirect_stdout(out), redirect_stderr(err), \
                mock.patch.object(common, '_redact_text', side_effect=RuntimeError('SYNTHETIC_ONLY')):
            code = cli.main('codex', ['memory', 'read', '--path', str(path), '--format', 'jsonl'])
        self.assertEqual(code, 2)
        self.assertIn('privacy_precheck_failed', json.loads(out.getvalue())['error'])
        self.assertNotIn('SYNTHETIC_ONLY', out.getvalue() + err.getvalue())

    def test_memory_size_limit_covers_catalogue_search_read_and_warnings(self):
        big = self.put('.codex/memories/extensions/ad_hoc/notes/密钥=SYNTHETIC_FILE.md', '')
        with big.open('wb') as stream:
            stream.truncate(64 * 1024**2)
        small = self.put('.codex/memories/memory_summary.md', '可用')
        original = Path.open
        def guarded(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            if path.resolve() == big.resolve():
                result.read = mock.Mock(side_effect=AssertionError('oversized body read'))
            return result
        with mock.patch.object(Path, 'open', guarded):
            inventory = self.run_memory('codex', 'files')
            self.assertTrue(inventory['coverage']['scan_complete'])
            self.assertIn(64 * 1024**2, [x['size'] for x in inventory['items']])
            for action in [('read', '--path', big, small), ('read', '--path', big, '--catalog-metadata'),
                           ('search', '--query', '可用'), ('search', '--query', '不存在', '--catalog-metadata'),
                           ('list', '--store', small.parent), ('locate',)]:
                with self.subTest(action=action[0]):
                    out = self.run_memory('codex', *action)
                    self.assertFalse(out['coverage']['scan_complete'])
                    self.assertTrue(any(w.startswith('memory_file_too_large:') for w in out['warnings']))
                    self.assertNotIn('SYNTHETIC_FILE', json.dumps(out))
                    if action[0] == 'read':
                        self.assertNotIn('text', out['items'][0])
                        if len(out['items']) == 2:
                            self.assertEqual(out['items'][1]['text'], '可用')

    def test_memory_exact_limit_and_growth_are_bounded(self):
        path = self.home / '.codex/memories/MEMORY.md'
        limit = memory.MAX_MEMORY_BYTES
        self.assertEqual(limit, 8 * 1024**2)
        for size in (2160000, limit - 1, limit, limit + 1):
            self.put(path, 'a' * size)
            entry = dict(path=str(path), _store=str(path.parent), _version=memory.file_version(path.stat()))
            if size <= limit:
                self.assertEqual(len(memory.read_file_bytes(entry)), size)
            else:
                with self.assertRaisesRegex(OSError, 'memory_file_too_large'):
                    memory.read_file_bytes(entry)
        original = Path.open
        self.put(path, 'old')
        def growing(p, *args, **kwargs):
            stream = original(p, *args, **kwargs)
            read = stream.read
            def grow(bound):
                self.assertLessEqual(bound, limit + 1)
                with original(p, 'ab') as writer:
                    writer.truncate(limit + 1000)
                return read(bound)
            stream.read = grow
            return stream
        with mock.patch.object(Path, 'open', growing):
            result = self.run_memory('codex', 'read', '--path', path)
        self.assertFalse(result['coverage']['scan_complete'])
        self.assertNotIn('text', result['items'][0])

    def query(self, client, *flags):
        args = sessions.parser(client).parse_args(list(map(str, flags)))
        with mock.patch.object(Path, 'home', return_value=self.home.resolve()):
            return sessions.run(client, args)

    def overview(self, client, *flags):
        args = cli.parser(client).parse_args(['projects', *flags])
        return projects.run(self.ctx(client), args)

    def test_antigravity_filters_index_before_budget_without_filtering_body_search(self):
        root = self.home / '.gemini/antigravity-cli'
        root.mkdir(parents=True)
        with closing(sqlite3.connect(root / antigravity.INDEX)) as db, db:
            db.execute('CREATE TABLE conversation_summaries(conversation_id,title,workspace_uris,last_modified_time,parent_conversation_id)')
            for n in range(201):
                stamp = common.iso(1767225600 + n)
                db.execute('INSERT INTO conversation_summaries VALUES(?,?,?,?,NULL)',
                           (uid(n), 'Straße_100%' if n == 0 else 'Recent', '[]', stamp))
                p = self.jsonl(root / 'brain' / uid(n) / '.system_generated/logs/transcript_full.jsonl', [
                    dict(step_index=0, source='USER_EXPLICIT', type='USER_INPUT', created_at=stamp, content='only body')])
                os.utime(p, (1767225600 + n,) * 2)
        for flag, value, expected in [('--query', 'STRASSE_100%', 0), ('--query', uid(0), 0),
                                      ('--since', common.iso(1767225800), 200)]:
            with self.subTest(value=value):
                result = self.query('antigravity', 'list', flag, value)
                self.assertEqual([s['session_id'] for s in result['items']], [uid(expected)])
                self.assertTrue(result['coverage']['scan_complete'], result['warnings'])
        result = self.query('antigravity', 'search', '--session', uid(0), '--query', 'only body')
        self.assertEqual([s['text'] for s in result['items']], ['only body'])

    def test_antigravity_checks_recent_transcript_and_retains_unknown(self):
        root = self.home / '.gemini/antigravity-cli'
        root.mkdir(parents=True)
        with closing(sqlite3.connect(root / antigravity.INDEX)) as db, db:
            db.execute('CREATE TABLE conversation_summaries(conversation_id,title,workspace_uris,last_modified_time,parent_conversation_id)')
            for n in (1, 2):
                db.execute('INSERT INTO conversation_summaries VALUES(?,?,?,?,NULL)',
                           (uid(n), 'Maple', '["file:///work/Maple"]', '2026-01-01'))
                p = self.jsonl(root / 'brain' / uid(n) / '.system_generated/logs/transcript_full.jsonl', [
                    dict(step_index=0, source='USER_EXPLICIT', type='USER_INPUT', created_at='2026-01-01', content='hello'),
                    dict(step_index=1, source='MODEL', type='PLANNER_RESPONSE', created_at='2026-03-10',
                         content='continued' if n == 1 else 'x' * 70000)])
                os.utime(p, (common.epoch('2026-03-10'),) * 2)
        result = self.query('antigravity', 'list', '--since', '2026-03-01')
        self.assertEqual([(s['session_id'], s['time_filter_status']) for s in result['items']],
                         [(uid(1), 'match'), (uid(2), 'unknown')])
        self.assertFalse(result['coverage']['scan_complete'])
        result = self.overview('antigravity', '--since', '2026-03-01')
        self.assertEqual(result['items'][0]['sessions']['count'], 1)
        self.assertFalse(result['coverage']['scan_complete'])

    def test_codex_untitled_threads_do_not_consume_title_or_id_budget(self):
        root = self.home / '.codex'
        (root / 'archived_sessions').mkdir(parents=True)
        with closing(sqlite3.connect(root / 'state_5.sqlite')) as db, db:
            db.execute('CREATE TABLE threads(id,title,rollout_path,updated_at)')
            for n in range(201):
                p = self.put(root / 'sessions' / f'rollout-{uid(n)}.jsonl', 'index only')
                db.execute('INSERT INTO threads VALUES(?,?,?,?)',
                           (uid(n), 'Maple' if not n else None, str(p.resolve()), 1767225600 + n))
        with mock.patch.object(sessions, 'read_metadata_header', side_effect=AssertionError('opened transcript')):
            for query, expected in [('Maple', 0), (uid(1), 1)]:
                result = self.query('codex', 'list', '--query', query)
                self.assertEqual([s['session_id'] for s in result['items']], [uid(expected)])
                self.assertFalse(any('session_scan_limit' in w for w in result['warnings']))

    def test_codex_title_query_prioritizes_index_when_checking_dialogue(self):
        root = self.home / '.codex'
        (root / 'archived_sessions').mkdir(parents=True)
        for n in (1, 2):
            p = self.jsonl(root / 'sessions' / f'rollout-{uid(n)}.jsonl', [
                dict(type='session_meta', payload=dict(id=uid(n), cwd=str(self.project))),
                dict(type='response_item', timestamp='2026-01-01',
                     payload=dict(type='message', role='user', content='Question'))])
            os.utime(p, (1767225600 + n,) * 2)
        self.jsonl(root / 'session_index.jsonl', [dict(id=uid(1), thread_name='Maple')])
        for flags in (['--time-basis', 'dialogue'], ['--catalog-metadata']):
            out = self.query('codex', 'list', '--query', 'Maple', '--max-sessions', 1, *flags)
            self.assertEqual([s['session_id'] for s in out['items']], [uid(1)])
            self.assertTrue(any('session_scan_limit' in w for w in out['warnings']))
            self.assertFalse(out['coverage']['scan_complete'])

    def segments(self):
        root = self.home / '.codex'
        (root / 'archived_sessions').mkdir(parents=True)
        paths = []
        for n, suffix in enumerate(('', '_' + uid(2))):
            paths.append(self.jsonl(root / 'sessions' / f'rollout-{uid(1)}{suffix}.jsonl', [
                dict(type='session_meta', timestamp='2026-01-01', payload=dict(id=uid(1), cwd=str(self.project))),
                dict(type='response_item', timestamp=f'2026-02-0{n+1}', payload=dict(
                    type='message', role='user', content='needle-' + ('beta' if n else 'alpha')))]).resolve())
        self.jsonl(root / 'session_index.jsonl', [dict(id=uid(1), thread_name='Maple')])
        with closing(sqlite3.connect(root / 'state_5.sqlite')) as db, db:
            db.execute('CREATE TABLE threads(id,title,rollout_path,cwd,created_at,updated_at)')
            db.execute('INSERT INTO threads VALUES(?,?,?,?,?,?)',
                       (uid(1), 'Maple', str(paths[1]), str(self.project), '2026-01-01', '2026-02-02'))
        return paths

    def test_codex_segments_share_logical_count_only_for_distinct_parts(self):
        paths = self.segments()
        for flags in ([], ['--query', 'Maple'], ['--query', uid(1)]):
            result = self.query('codex', 'list', *flags)
            self.assertEqual([s['source'] for s in result['items']], [str(paths[1])])
            self.assertTrue(result['items'][0]['indexed_current'])
        self.assertEqual(len(self.query('codex', 'list', '--session', uid(1))['items']), 2)
        self.assertEqual(self.overview('codex')['items'][0]['sessions']['count'], 1)
        # 一份改名副本不能靠相同的原生 ID 自动并入分段。
        self.put('.codex/sessions/renamed.jsonl', paths[0].read_text(encoding='utf-8'))
        self.assertEqual(self.overview('codex')['items'][0]['sessions']['count'], 2)

    def test_multisource_records_resume_on_their_own_unchanged_file(self):
        paths = self.segments()
        for query, count in [('needle', 2), ('beta', 1)]:
            output = self.query('codex', 'search', '--query', query, '--max-chars', 4)
            self.assertEqual(len(output['items']), count)
            self.assertEqual(len(output['snapshot']), 2)
            self.assertEqual(len({i['record_ref'] for i in output['items']}), count)
            for item in output['items']:
                source = item['source_ref'].split('#byte:')[0]
                token = output['snapshot'][item['snapshot_key']]
                self.assertEqual(token, common.fingerprint(Path(source)))
                renewed = self.query('codex', 'read', '--root', source, '--record', item['record_ref'],
                                     '--text-offset', item['next_text_offset'], '--snapshot', token)
                expected = 'needle-beta' if source == str(paths[1]) else 'needle-alpha'
                self.assertEqual(item['text'] + renewed['items'][0]['text'], expected[item['text_offset']:])
        plain = self.query('codex', 'read', '--root', paths[0])
        self.assertEqual(plain['snapshot'][plain['items'][0]['session_ref']], common.fingerprint(paths[0]))
        paths[1].write_text(paths[1].read_text(encoding='utf-8') + '\n', encoding='utf-8')
        with self.assertRaisesRegex(common.ReaderError, 'snapshot_changed'):
            self.query('codex', 'read', '--root', paths[1], '--snapshot', token)

    def test_sqlite_mixed_times_are_normalized_before_limit(self):
        for client, table, fields in [('zcode', 'session', 'id,title,directory,time_created,time_updated'),
                                      ('qodercn', 'chat_sessions', 'session_id,title,cwd,created_at,updated_at')]:
            for n, (old, recent) in enumerate([('2025-01-01T00:00:00Z', 1767225600000),
                                              ('2026-01-02T07:00:00+08:00', '2026-01-02T00:00:00Z')]):
                with self.subTest(client=client, case=n):
                    path = self.home / f'{client}-{n}.sqlite'
                    with closing(sqlite3.connect(path)) as db, db:
                        db.execute(f'CREATE TABLE {table}({fields})')
                        db.executemany(f'INSERT INTO {table} VALUES(?,?,?,?,?)',
                                       [(str(i), 'Maple', '/sample', old, old) for i in range(200)] +
                                       [('latest', 'Maple', '/sample', recent, recent)])
                    out = self.query(client, 'list', '--root', path, '--limit', 1)
                    self.assertEqual(out['items'][0]['session_id'], 'latest')

    def test_codex_catalogue_never_joins_replaced_body_to_old_ownership(self):
        path = self.put('.codex/memories/rollout_summaries/one.md', '')
        catalogue = memory.catalogue
        def replace(*args, **kwargs):
            result = catalogue(*args, **kwargs)
            path.write_text('thread_id: other\ncwd: /work/Oak\nOak content', encoding='utf-8')
            return result
        for args in (['read', '--path', path, '--catalog-metadata'], ['search', '--query', 'Oak']):
            path.write_text(f'thread_id: first\ncwd: {self.project}\nMaple', encoding='utf-8')
            with mock.patch.object(memory, 'catalogue', side_effect=replace):
                out = self.run_memory('codex', *args, '--project', self.project)
            self.assertNotIn('Oak content', str(out))
            self.assertFalse(out['coverage']['scan_complete'])
            self.assertTrue(any('source_changed_during_read' in w for w in out['warnings']))
            if args[0] == 'search':
                self.assertEqual(out['items'], [])

    def test_first_catalogue_read_failure_is_not_a_complete_empty_result(self):
        note = self.put('.codex/memories/rollout_summaries/one.md', f'cwd: {self.project}\nMaple')
        for exc, code in [(memory.FileChanged(), 'source_changed_during_read'), (PermissionError(), 'memory_read_error')]:
            for action, flags in [('read', ['--path', note, '--catalog-metadata']),
                                  ('search', ['--query', 'Maple']), ('list', [])]:
                with self.subTest(action=action, code=code), mock.patch.object(memory, 'read_file_bytes', side_effect=exc):
                    result = self.run_memory('codex', action, '--project', self.project, *flags)
                    self.assertFalse(result['coverage']['scan_complete'])
                    self.assertEqual(result['warnings'], [code + ': ' + str(note)])
                    self.assertEqual(result['warnings_outside_filter'], 0)
                    self.assertEqual([i['path'] for i in result['items']], [str(note)] if action == 'read' else [])
                    self.assertTrue(all('text' not in i and 'project' not in i for i in result['items']))

    def test_catalogue_failure_stays_outside_other_stores_roles_and_explicit_paths(self):
        folder = self.session('claude')
        bad = self.put(folder / 'topic.md', 'Needle')
        good = self.put(folder / 'MEMORY.md', 'Needle')
        other = self.put(self.session('claude', self.project.parent / 'Birch') / 'topic.md', 'Needle')
        original = memory.read_file_bytes
        def fail_one(entry):
            if entry['path'] == str(bad):
                raise PermissionError()
            return original(entry)
        with mock.patch.object(memory, 'read_file_bytes', side_effect=fail_one):
            for action, options in [('search', ['--query', 'Needle', '--store', other.parent]),
                                    ('search', ['--query', 'Needle', '--role', 'index']),
                                    ('read', ['--path', good])]:
                result = self.run_memory('claude', action, '--catalog-metadata', *options)
                self.assertTrue(result['coverage']['scan_complete'], result)
                self.assertEqual(result['warnings_outside_filter'], 1)
            scoped = self.run_memory('claude', 'search', '--catalog-metadata', '--project', self.project, '--query', 'Needle')
            self.assertEqual([item['path'] for item in scoped['items']], [str(good)])
            self.assertEqual(scoped['warnings'], ['memory_read_error: ' + str(bad)])
            self.assertFalse(scoped['coverage']['scan_complete'])

    def test_project_collision_retains_candidates_and_withholds_unconfirmed_body(self):
        a, b = self.project.parent / 'a-b', self.project.parent / 'a/b'
        path = self.put(self.session('claude', a, later=[b]) / 'topic.md', 'uncertain')
        for options in ([], ['--catalog-metadata']):
            read = self.run_memory('claude', 'read', '--path', path, '--project', a, *options)
            item = read['items'][0]
            self.assertEqual(item['store_status'], 'ambiguous')
            self.assertEqual(set(item['candidates']), {str(a), str(b)})
            self.assertNotIn('text', item)
            self.assertFalse(read['coverage']['scan_complete'])
            search = self.run_memory('claude', 'search', '--query', 'uncertain', '--project', a, *options)
            self.assertEqual(search['items'], [])
            self.assertTrue(any('ambiguous_project' in w for w in search['warnings']))
        self.assertEqual(self.run_memory('claude', 'read', '--path', path)['items'][0]['text'], 'uncertain')

    def test_zcode_deleted_and_missing_times_in_projects(self):
        path = self.home / '.zcode/cli/db/db.sqlite'
        path.parent.mkdir(parents=True)
        deleted = str(self.project.parent / 'Deleted')
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE session(id, title, directory, time_created, time_updated, time_deleted)')
            db.executemany('INSERT INTO session VALUES(?,?,?,?,?,?)',
                           [('gone', 'Gone', deleted, 1, 1767225600, 1767225601),
                            ('remaining', 'Maple', str(self.project), 1, None, None)])
        self.put(f'.zcode/cli/memories/projects/{zcode.key(deleted)}/memory/topic.md', 'old')
        self.assertIsNone(self.run_memory('zcode', 'files', '--resolve-project')['items'][0]['project'])
        out = self.overview('zcode', '--since', '2025-01-01')
        self.assertEqual([(i['path'], i['sessions']['count']) for i in out['items']], [(str(self.project), 0)])
        self.assertFalse(out['coverage']['scan_complete'])
        self.assertTrue(any('session_time_unknown' in w for w in out['warnings']))

    def test_sidecar_permission_failure_after_read_discards_result(self):
        db = self.put('probe.sqlite', 'fixture')
        before = common.database_files(db)
        original = Path.stat
        def stat(path, *args, **kwargs):
            if path.name.endswith('-shm'):
                raise PermissionError('fixture sidecar pending deletion')
            return original(path, *args, **kwargs)
        with mock.patch.object(Path, 'stat', stat):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'source_changed_during_read'):
                common.require_same_files(db, before)
            result = self.query('zcode', 'list', '--root', db)
            self.assertFalse(result['coverage']['scan_complete'])
            self.assertTrue(any('sqlite_sidecar_unavailable' in w for w in result['warnings']))
