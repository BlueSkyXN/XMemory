"""文件优先入口与数据库只读边界的合成回归。"""
from contextlib import ExitStack, closing
from pathlib import Path
import sqlite3
from unittest import mock

from tests.test_client_memory import MemoryFixture
from client_readers import memory, sessions
from client_readers.clients import Context


class FileFirstTests(MemoryFixture):
    def test_memory_inventory_reads_no_bodies_and_read_opens_only_target(self):
        samples = {'claude': '.claude/projects/Maple/memory',
                   'zcode': '.zcode/cli/memories/projects/project-abcdef/memory',
                   'codex': '.codex/memories/extensions/ad_hoc/notes',
                   'qodercn': '.qoder-cn/memory', 'workbuddy': '.workbuddy/memory'}
        for client, folder in samples.items():
            with self.subTest(client=client):
                target = self.put(folder + '/2026-01-01.md', 'before password="demo secret"\nafter')
                self.put(folder + '/2026-01-02.md', 'unrelated')
                root = {'codex': self.home / '.codex/memories', 'workbuddy': self.home / '.workbuddy'}.get(
                    client, target.parent)
                original = Path.open
                with ExitStack() as stack:
                    stack.enter_context(mock.patch.object(Context, 'sessions', new_callable=mock.PropertyMock,
                                                          side_effect=AssertionError('opened history')))
                    stack.enter_context(mock.patch.object(sqlite3, 'connect', side_effect=AssertionError('opened SQL')))
                    with mock.patch.object(Path, 'open', side_effect=AssertionError('opened body')):
                        found = self.run_memory(client, 'files', '--store', root)
                        self.assertIn(str(target), [x['path'] for x in found['items']])
                    with mock.patch.object(Path, 'open', autospec=True, side_effect=original) as opened:
                        out = self.run_memory(client, 'read', '--path', target, '--text-offset', 2)
                        self.assertEqual([call.args[0] for call in opened.call_args_list], [target])
                    self.assertEqual(out['metadata_scope'], 'file')
                    self.assertNotIn('demo secret', out['items'][0]['text'])

    def test_rich_read_still_resolves_duplicates(self):
        base = self.session('claude')
        target = self.put(base / 'a.md', 'duplicate')
        other = self.put(base / 'b.md', 'duplicate')
        item = self.run_memory('claude', 'read', '--path', target, '--catalog-metadata')['items'][0]
        self.assertEqual(item['duplicate_of'], [str(other)])

    def test_unsupported_sqlite_root_rejected_before_open(self):
        p = self.put('unrelated.sqlite', 'not a source')
        args = sessions.parser('claude').parse_args(['list', '--root', str(p)])
        with mock.patch.object(sessions, 'database', side_effect=AssertionError('opened unsupported database')):
            out = sessions.run('claude', args)
        self.assertFalse(out['coverage']['scan_complete'])
        self.assertTrue(any('unsupported_source' in w for w in out['warnings']))

    def test_known_transcript_path_needs_no_id_or_sql_index(self):
        row = dict(type='user', sessionId='native-id', cwd='/work/Maple',
                   message={'role': 'user', 'content': 'fixture text'})
        file = self.jsonl('renamed.jsonl', [row])
        args = sessions.parser('claude').parse_args(['read', '--root', str(file)])
        with mock.patch.object(sessions, 'database', side_effect=AssertionError('opened SQL')):
            out = sessions.run('claude', args)
        self.assertEqual(out['items'][0]['session_id'], 'native-id')
        self.assertEqual(out['items'][0]['text'], 'fixture text')

    def test_anti_gravity_known_transcript_needs_no_index(self):
        from client_readers.clients import antigravity
        sid = '00000000-0000-4000-8000-000000000001'
        root = self.home / '.gemini/antigravity-cli'
        path = self.jsonl(root / 'brain' / sid / '.system_generated/logs/transcript_full.jsonl',
                          [dict(source='USER_EXPLICIT', type='USER_INPUT', step_index=1, content='query')])
        with mock.patch.object(antigravity, 'index_rows', side_effect=AssertionError('loaded index')):
            for selection in (['--root', str(path)], ['--root', str(root), '--session', sid]):
                out = sessions.run('antigravity', sessions.parser('antigravity').parse_args(['read', *selection]))
                self.assertEqual(out['items'][0]['text'], 'query')

    def test_search_reads_only_matching_store_and_reports_changed_file(self):
        target = self.put('.zcode/cli/memories/projects/maple/memory/topic.md', 'needle')
        self.put('.zcode/cli/memories/projects/oak/memory/other.md', 'needle')
        original = memory.read_file_bytes
        with mock.patch.object(memory, 'read_file_bytes', wraps=original) as opened, \
                mock.patch.object(sqlite3, 'connect', side_effect=AssertionError('opened SQL')):
            output = self.run_memory('zcode', 'search', '--store', target.parent, '--query', 'needle')
        self.assertEqual([call.args[0]['path'] for call in opened.call_args_list], [str(target)])
        self.assertEqual([item['text'] for item in output['items']], ['needle'])

        def replace_after_selection(entry):
            new = self.put('replacement.md', 'replacement')
            new.replace(target)
            return original(entry)
        with mock.patch.object(memory, 'read_file_bytes', side_effect=replace_after_selection):
            output = self.run_memory('zcode', 'read', '--path', target)
        self.assertNotIn('text', output['items'][0])
        self.assertFalse(output['coverage']['scan_complete'])
        self.assertIn('source_changed_during_read: ' + str(target), output['warnings'])

    def test_known_qoder_id_prefers_cli_and_can_check_renamed_duplicates(self):
        folder = self.home / '.qoder-cn/projects'
        row = dict(type='user', sessionId='sid', cwd='/fixture', message={'role': 'user', 'content': 'text'})
        target = self.jsonl(folder / 'sid.jsonl', [row])
        self.jsonl(folder / 'renamed.jsonl', [row])
        self.put('Library/Application Support/com.qodercn.app.stable/main.sqlite', '')
        args = sessions.parser('qodercn').parse_args(['read', '--session', 'sid'])
        with mock.patch.object(Path, 'home', return_value=self.home), \
                mock.patch.object(sessions, 'database', side_effect=AssertionError('opened SQL')), \
                mock.patch.object(sessions, 'json_summary', wraps=sessions.json_summary) as examined:
            output = sessions.run('qodercn', args)
        self.assertEqual([call.args[1] for call in examined.call_args_list], [target])
        self.assertTrue(output['items'][0]['source_ref'].startswith(str(target) + '#'))
        args = sessions.parser('qodercn').parse_args(['read', '--session', 'sid', '--root', str(folder),
                                                       '--catalog-metadata'])
        with self.assertRaisesRegex(sessions.ReaderError, 'ambiguous_session'):
            sessions.run('qodercn', args)

    def test_codex_native_title_file_precedes_database(self):
        root = self.home / '.codex'
        self.jsonl(root / 'sessions/rollout-id.jsonl',
                   [dict(type='session_meta', payload=dict(id='id', cwd='/fixture'))])
        self.jsonl(root / 'session_index.jsonl', [dict(id='id', thread_name='old'), dict(id='id', thread_name='Maple')])
        self.put('.codex/state_12.sqlite', '')
        with mock.patch.object(Path, 'home', return_value=self.home), \
                mock.patch.object(sqlite3, 'connect', side_effect=AssertionError('opened SQL')):
            output = sessions.run('codex', sessions.parser('codex').parse_args(['list', '--query', 'Maple']))
        self.assertEqual([item['title'] for item in output['items']], ['Maple'])

    def test_queries_open_original_with_disk_copies_disabled(self):
        from client_readers.common import database
        path = self.home / 'fixture.sqlite'
        with closing(sqlite3.connect(path)) as writer:
            writer.execute('CREATE TABLE sample (n)')
            writer.commit()
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('INSERT INTO sample VALUES (42)')
            writer.commit()
            with mock.patch('tempfile.mkdtemp', side_effect=AssertionError('created temporary directory')), \
                    mock.patch('shutil.copyfile', side_effect=AssertionError('copied a file')), database(path) as con:
                self.assertTrue(Path(con.execute('PRAGMA database_list').fetchone()[2]).samefile(path))
                self.assertEqual(con.execute('SELECT n FROM sample').fetchone()[0], 42)
                self.assertEqual(con.execute('PRAGMA temp_store').fetchone()[0], 2)
                with self.assertRaises(sqlite3.OperationalError):
                    con.execute('UPDATE sample SET n=0')


    def test_wal_without_existing_index_reports_gap_before_sql(self):
        from client_readers.common import database
        path = self.put('offline.sqlite', 'fixture')
        self.put('offline.sqlite-wal', 'fixture')
        with mock.patch.object(sqlite3, 'connect', side_effect=AssertionError('opened incomplete WAL set')):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'sqlite_wal_index_unavailable'), database(path):
                self.fail('incomplete source returned a connection')
        self.assertFalse(Path(str(path) + '-shm').exists())
