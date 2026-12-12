"""候选预算、来源身份、跨页续读及项目范围回归。仅使用隔离合成来源。"""
from contextlib import closing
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
