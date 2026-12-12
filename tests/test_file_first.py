"""文件优先入口与数据库只读边界的合成回归。"""
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import sqlite3
from unittest import mock

from tests.test_client_memory import MemoryFixture
from client_readers import memory, sessions
from client_readers.clients import Context


class FileFirstTests(MemoryFixture):
    def test_codex_activity_rechecks_only_stale_index_candidates(self):
        root = self.home / '.codex'
        (root / 'archived_sessions').mkdir(parents=True)
        old, recent = '2026-01-01T00:00:00Z', '2026-03-10T10:00:00Z'
        paths = {}
        with closing(sqlite3.connect(root / 'state_5.sqlite')) as db, db:
            db.execute('CREATE TABLE threads(id, title, rollout_path, cwd, created_at, updated_at)')
            for sid in ('continued', 'title', 'current', 'old', 'uncertain'):
                path = root / 'sessions' / f'rollout-{sid}.jsonl'
                rows = [dict(type='session_meta', timestamp=old, payload=dict(id=sid, cwd='/work/Maple'))]
                if sid in ('continued', 'current'):
                    rows.append(dict(type='response_item', timestamp=recent, payload=dict(
                        type='message', role='user', content='continued')))
                if sid == 'uncertain':
                    rows.append(dict(type='event_msg', padding='x' * 70000))
                paths[sid] = self.jsonl(path, rows)
                modified = sessions.epoch(old if sid in ('old', 'title') else recent)
                os.utime(path, (modified, modified))
                db.execute('INSERT INTO threads VALUES(?,?,?,?,?,?)',
                           (sid, sid, str(path.resolve()), '/work/Maple', old, recent if sid == 'current' else old))
        self.jsonl(root / 'session_index.jsonl', [dict(id='title', thread_name='renamed', updated_at=recent)])
        original = Path.open
        with mock.patch.object(Path, 'open', autospec=True, side_effect=original) as opened:
            result = sessions.run('codex', sessions.parser('codex').parse_args(
                ['list', '--root', str(root), '--since', '2026-03-01']))
        items = {s['session_id']: s for s in result['items']}
        self.assertEqual(set(items), {'continued', 'current', 'title', 'uncertain'})
        self.assertEqual(items['continued']['updated_at'], recent)
        self.assertEqual(items['continued']['updated_basis'], 'record_time')
        self.assertEqual(items['title']['updated_basis'], 'title_index')
        self.assertEqual(items['uncertain']['time_filter_status'], 'unknown')
        self.assertFalse(result['coverage']['scan_complete'])
        self.assertTrue(any('activity_time_unknown' in w for w in result['warnings']))
        self.assertEqual({c.args[0] for c in opened.call_args_list if c.args[0].name.startswith('rollout-')},
                         {paths[x].resolve() for x in ('continued', 'uncertain')})

    def test_stale_compressed_rollout_is_unknown_without_full_decompression(self):
        root = self.home / '.codex'
        (root / 'archived_sessions').mkdir(parents=True)
        path = self.put(root / 'sessions/rollout-cold.jsonl.zst', 'do not open')
        stamp = sessions.epoch('2026-03-10')
        os.utime(path, (stamp, stamp))
        self.jsonl(root / 'session_index.jsonl', [dict(id='cold', thread_name='Maple')])
        with closing(sqlite3.connect(root / 'state_5.sqlite')) as db, db:
            db.execute('CREATE TABLE threads(id, rollout_path, created_at, updated_at)')
            db.execute("INSERT INTO threads VALUES('cold', ?, '2026-01-01', '2026-01-01')", (str(path.resolve()),))
        with mock.patch.object(sessions.runtime, 'open_zstd', side_effect=AssertionError('decompressed')):
            result = sessions.run('codex', sessions.parser('codex').parse_args(
                ['list', '--root', str(root), '--since', '2026-03-01']))
        self.assertEqual([(i['session_id'], i['time_filter_status']) for i in result['items']], [('cold', 'unknown')])
        self.assertFalse(result['coverage']['scan_complete'])
        self.assertTrue(any('activity_time_unknown' in w for w in result['warnings']))

    def test_sqlite_window_prioritizes_candidates_but_checks_actual_messages(self):
        for client in ('zcode', 'qodercn'):
            path = self.home / (client + '.sqlite')
            zcode = client == 'zcode'
            table = 'session' if zcode else 'chat_sessions'
            with closing(sqlite3.connect(path)) as db, db:
                if zcode:
                    db.executescript('CREATE TABLE session(id,title,directory,time_created,time_updated);'
                                     'CREATE TABLE message(id,session_id,data,time_created);'
                                     'CREATE TABLE part(id,message_id,session_id,data,time_created);')
                else:
                    db.executescript('CREATE TABLE chat_sessions(session_id,title,cwd,created_at,updated_at);'
                                     'CREATE TABLE chat_session_messages(session_id,message_id,sequence,payload_json,created_at);')
                db.executemany(f"INSERT INTO {table} VALUES(?, 'Maple', '/sample', ?, ?)",
                               [(f'new-{n}', '2026-04-01', '2026-04-02') for n in range(201)] +
                               [('old', '2026-03-01', '2026-03-10'), ('continued', '2026-03-01', '2026-03-20'),
                                ('inherited', '2026-05-01', '2026-05-02')])
                for sid, days in [('old', [10]), ('continued', [10, 20]), ('inherited', [10])]:
                    for day in days:
                        mid, stamp = sid + str(day), f'2026-03-{day}T10:00:00Z'
                        if zcode:
                            db.execute('INSERT INTO message VALUES(?,?,?,?)', (mid, sid, '{"role":"user"}', stamp))
                            db.execute('INSERT INTO part VALUES(?,?,?,?,?)',
                                       ('p' + mid, mid, sid, '{"type":"text","text":"maple"}', stamp))
                        else:
                            db.execute('INSERT INTO chat_session_messages VALUES(?,?,?,?,?)',
                                       (sid, mid, day, '{"role":"user","text":"maple"}', stamp))

            def run(action, *options):
                return sessions.run(client, sessions.parser(client).parse_args(
                    [action, '--root', str(path), '--since', '2026-03-08', '--until', '2026-03-14', *options]))

            for action, options, expected in [('list', ['--time-basis', 'dialogue'], {'old'}),
                                              ('search', ['--query', 'maple'], {'old', 'continued'})]:
                with self.subTest(client=client, action=action):
                    limited = run(action, *options, '--max-sessions', '2')
                    self.assertEqual({s['session_id'] for s in limited['items']}, expected)
                    self.assertFalse(limited['coverage']['scan_complete'])
                    self.assertTrue(any('session_scan_limit' in w for w in limited['warnings']))
                    complete = run(action, *options, '--max-sessions', '204')
                    self.assertEqual({s['session_id'] for s in complete['items']}, expected | {'inherited'})
                    self.assertTrue(complete['coverage']['scan_complete'])
            events = run('read', '--session', 'continued', '--view', 'dialogue')
            self.assertEqual([e['timestamp'] for e in events['items']], ['2026-03-10T10:00:00Z'])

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


    def test_invalid_detached_wal_reports_gap_before_sql(self):
        from client_readers.common import database
        path = self.put('offline.sqlite', 'fixture')
        self.put('offline.sqlite-wal', 'fixture')
        with mock.patch.object(sqlite3, 'connect', side_effect=AssertionError('opened incomplete WAL set')):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'sqlite_wal_index_unavailable'), database(path):
                self.fail('incomplete source returned a connection')
        self.assertFalse(Path(str(path) + '-shm').exists())

    def test_offline_wal_damaged_frame_never_claims_complete_history(self):
        live = self.home / 'live.sqlite'
        archive = self.home / 'db.sqlite'
        wal = self.home / 'db.sqlite-wal'
        with closing(sqlite3.connect(live)) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('CREATE TABLE session(id TEXT PRIMARY KEY,title,directory,time_created,time_updated)')
            writer.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            for n in (1, 2):
                writer.execute("INSERT INTO session VALUES(?, 'Maple', '/sample', 1, 2)", (str(n),))
                writer.commit()
            archive.write_bytes(live.read_bytes())
            data = (self.home / 'live.sqlite-wal').read_bytes()
        frame_size = int.from_bytes(data[8:12], 'big') + 24
        self.assertGreaterEqual(len(data), 32 + 2 * frame_size)

        def read(raw):
            wal.write_bytes(raw)
            before = self.snapshot()
            result = sessions.run('zcode', sessions.parser('zcode').parse_args(['list', '--root', str(archive)]))
            self.assertEqual(self.snapshot(), before)
            return result

        self.assertEqual(len(read(data)['items']), 2)
        for damage in ('partial', 'short', 'last', 'middle', 'salt'):
            with self.subTest(damage=damage):
                bad = bytearray(data)
                if damage == 'partial':
                    bad.pop()
                elif damage == 'short':
                    del bad[67:]
                else:
                    bad[{'last': -1, 'middle': 32 + frame_size + 64, 'salt': 32 + 12}[damage]] ^= 1
                result = read(bad)
                self.assertFalse(result['coverage']['scan_complete'])
                self.assertTrue(any('sqlite_wal_incomplete' in w for w in result['warnings']))
                if damage in ('partial', 'last'):
                    self.assertEqual([s['session_id'] for s in result['items']], ['1'])

    def test_offline_wal_after_spill_rollback_retains_verified_commits(self):
        live = self.home / 'live.sqlite'
        archive = self.home / 'db.sqlite'
        with closing(sqlite3.connect(live)) as writer:
            writer.execute('PRAGMA page_size=1024')
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('PRAGMA wal_autocheckpoint=0')
            writer.execute('PRAGMA cache_size=6')
            writer.execute('PRAGMA cache_spill=6')
            writer.execute('CREATE TABLE session(id,title,directory,time_created,time_updated)')
            writer.execute("INSERT INTO session VALUES('first','A','/sample',1,1)")
            writer.commit()
            wal = self.home / 'live.sqlite-wal'
            before = wal.stat().st_size
            writer.executemany("INSERT INTO session VALUES(?,zeroblob(5000),'/sample',1,1)", [(n,) for n in range(60)])
            self.assertGreater(wal.stat().st_size, before)
            writer.rollback()
            writer.execute("INSERT INTO session VALUES('second','B','/sample',2,2)")
            writer.commit()
            archive.write_bytes(live.read_bytes())
            (self.home / 'db.sqlite-wal').write_bytes(wal.read_bytes())
        result = sessions.run('zcode', sessions.parser('zcode').parse_args(['list', '--root', str(archive)]))
        self.assertEqual([s['session_id'] for s in result['items']], ['second', 'first'])
        if result['warnings']:
            self.assertIn('sqlite_wal_incomplete', result['warnings'][0])
            self.assertFalse(result['coverage']['scan_complete'])

    def test_detached_wal_reuse_ignores_old_generation_and_live_skips_validation(self):
        from client_readers import common
        live = self.home / 'live.sqlite'
        archive = self.home / 'archive.sqlite'
        wal = self.home / 'live.sqlite-wal'
        with closing(sqlite3.connect(live)) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('PRAGMA wal_autocheckpoint=0')
            writer.execute('PRAGMA journal_size_limit=-1')
            writer.execute('CREATE TABLE sample(n,body)')
            writer.execute('INSERT INTO sample VALUES(1,zeroblob(65536))')
            writer.commit()
            old = wal.read_bytes()
            self.assertEqual(writer.execute('PRAGMA wal_checkpoint(RESTART)').fetchone()[0], 0)
            writer.execute('INSERT INTO sample VALUES(2,NULL)')
            writer.commit()
            current = wal.read_bytes()
            self.assertNotEqual(old[16:24], current[16:24])
            frame_size = int.from_bytes(current[8:12], 'big') + 24
            # 从帧头核对代次，平台可能按 journal_size_limit 缩短复用后的文件。
            previous = next(p for p in range(32, len(current), frame_size) if current[p+8:p+16] == old[16:24])
            self.assertGreater(previous, 32)
            with mock.patch.object(common, 'check_detached_wal', side_effect=AssertionError('checked live WAL')), \
                    common.database(live) as con:
                self.assertEqual(con.execute('SELECT count(*) FROM sample').fetchone()[0], 2)
            archive.write_bytes(live.read_bytes())
        for raw in (current, current[:previous + 24]):
            (self.home / 'archive.sqlite-wal').write_bytes(raw)
            before = self.snapshot()
            with common.database(archive) as con:
                self.assertEqual(con.execute('SELECT sum(n) FROM sample').fetchone()[0], 3)
            self.assertEqual(self.snapshot(), before)

    def test_read_detached_committed_wal_without_creating_files(self):
        from client_readers.common import database
        live = self.home / 'live.sqlite'
        archive = self.home / 'archive.sqlite'
        wal = Path(str(archive) + '-wal')
        with closing(sqlite3.connect(live)) as writer:
            writer.execute('PRAGMA page_size=1024')
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('PRAGMA wal_autocheckpoint=0')
            writer.execute('CREATE TABLE sample (n, body)')
            writer.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            writer.execute('INSERT INTO sample VALUES (42, NULL)')
            writer.commit()
            live_wal = Path(str(live) + '-wal')
            committed_size = live_wal.stat().st_size
            writer.execute('PRAGMA cache_size=6')
            writer.execute('PRAGMA cache_spill=6')
            writer.executemany('INSERT INTO sample VALUES (?, zeroblob(4096))', [(n,) for n in range(60)])
            self.assertGreater(live_wal.stat().st_size, committed_size)
            archive.write_bytes(live.read_bytes())
            wal.write_bytes(live_wal.read_bytes())
            writer.rollback()
        before = self.snapshot()
        with mock.patch('tempfile.mkdtemp', side_effect=AssertionError('created a temp directory')), \
                mock.patch('shutil.copyfile', side_effect=AssertionError('copied database')), database(archive) as con:
            self.assertEqual([row[0] for row in con.execute('SELECT n FROM sample')], [42])
            self.assertFalse(Path(str(archive) + '-shm').exists())
        self.assertEqual(before, self.snapshot())
        with wal.open('r+b') as stream:
            # 保留完整头部的长度和 magic，破坏头校验和。
            stream.seek(31)
            original = stream.read(1)
            stream.seek(31)
            stream.write(bytes([original[0] ^ 1]))
        with self.assertRaisesRegex(sqlite3.OperationalError, 'sqlite_wal_index_unavailable'), database(archive):
            self.fail('corrupt WAL header was accepted')
        with wal.open('r+b') as stream:
            stream.seek(31)
            stream.write(original)
        with self.assertRaisesRegex(sqlite3.OperationalError, 'source_changed_during_read'):
            with database(archive) as con:
                con.execute('SELECT n FROM sample').fetchall()
                with closing(sqlite3.connect(archive)) as later, later:
                    later.execute('INSERT INTO sample VALUES (99, NULL)')

    def test_sqlite_list_filters_title_and_activity_before_scan_budget(self):
        for client in ('zcode', 'qodercn'):
            with self.subTest(client=client):
                path = self.home / ('db.sqlite' if client == 'zcode' else 'main.sqlite')
                with closing(sqlite3.connect(path)) as writer, writer:
                    table, ident, project, created, updated = (
                        ('session', 'id', 'directory', 'time_created', 'time_updated') if client == 'zcode' else
                        ('chat_sessions', 'session_id', 'cwd', 'created_at', 'updated_at'))
                    writer.execute(f'CREATE TABLE {table} ({ident} TEXT, title TEXT, {project} TEXT, {created}, {updated})')
                    writer.executemany(f'INSERT INTO {table} VALUES (?,?,?,?,?)', [
                        ('archived', 'Straße_100%', '/work/Maple', '2025-01-02T08:00:00+08:00', 1735776000000),
                        ('unknown', 'Other', '/work/Maple', None, None),
                        *[(f'new-{i}', 'Recent', '/work/Maple', 1735776001 + i, (1735776001 + i) * 1000)
                          for i in range(205)]])

                def listing(*options):
                    args = sessions.parser(client).parse_args(['list', '--root', str(path), *options])
                    return sessions.run(client, args)

                for query in ('STRASSE_100%', 'archived'):
                    result = listing('--query', query)
                    self.assertEqual([item['session_id'] for item in result['items']], ['archived'])
                    self.assertTrue(result['coverage']['scan_complete'])
                self.assertEqual(listing('--query', '%arbitrary%')['items'], [])
                result = listing('--since', '2025-01-02', '--until', '2025-01-02')
                self.assertEqual([item['session_id'] for item in result['items']], ['archived', 'unknown'])
                self.assertEqual(result['items'][1]['time_filter_status'], 'unknown')
                self.assertFalse(any('session_scan_limit' in w for w in result['warnings']))
                limited = listing('--until', '2025-01-02', '--max-sessions', '1')
                self.assertEqual([item['session_id'] for item in limited['items']], ['archived'])
                self.assertTrue(any('session_scan_limit' in w for w in limited['warnings']))

    def test_file_inventory_jsonl_resolves_owners_once_across_pages(self):
        from client_readers.clients import claude
        folder = self.session('claude')
        for number in range(81):
            self.put(folder / f'{number:03}.md', 'unopened')
        for flags in (['--resolve-project'], ['--project', self.project]):
            with self.subTest(flags=flags):
                with mock.patch.object(claude, 'json_sessions', wraps=claude.json_sessions) as scan, \
                        mock.patch.object(memory, 'read_file_bytes', side_effect=AssertionError('opened body')):
                    pages = list(self.run_memory('claude', 'files', '--format', 'jsonl', *flags))
                    self.assertEqual(scan.call_count, 1)
                self.assertEqual([len(d['items']) for d in pages], [40, 40, 1])
                self.assertEqual([d['next_offset'] for d in pages], [40, 80, None])
                self.assertEqual([d['coverage']['scan_complete'] for d in pages], [False, False, True])
                self.assertEqual(len({i['path'] for d in pages for i in d['items']}), 81)
                self.assertTrue(all(i['project']['path'] == str(self.project) for d in pages for i in d['items']))
                for offset, expected in zip((0, 40, 80), pages):
                    self.assertEqual(self.run_memory('claude', 'files', '--offset', offset, *flags), expected)
        tail = list(self.run_memory('claude', 'files', '--format', 'jsonl', '--offset', 80, '--limit', 1))
        self.assertEqual([len(d['items']) for d in tail], [1])
        empty = list(self.run_memory('claude', 'files', '--format', 'jsonl', '--role', 'index'))
        self.assertEqual([d['items'] for d in empty], [[]])

    def test_fences_respect_length_indent_and_closing_suffix(self):
        for fence in ('````', '~~~~'):
            with self.subTest(fence=fence):
                section = ('# First\n  ' + fence + 'markdown\n' + fence[:3] + '\n# Short\n' +
                           fence + 'example\n# Suffix\n    ' + fence + '\n# Indented\n' +
                           fence + fence[0] + '  \nTail\n')
                note = self.put('.zcode/cli/memories/projects/maple/memory/test.md', section + '# Second\nOutside\n')
                pages = list(self.run_memory('zcode', 'read', '--path', note, '--format', 'jsonl',
                                             '--section', 0, '--outline', '--max-chars', 7))
                items = [p['items'][0] for p in pages]
                self.assertEqual(''.join(i['text'] for i in items), section)
                self.assertEqual([h['title'] for h in items[0]['outline']], ['First', 'Second'])
                self.assertIsNone(items[-1]['next_text_offset'])
                self.assertEqual(self.run_memory('zcode', 'read', '--path', note, '--section', 1)['items'][0]['text'],
                                 '# Second\nOutside\n')

    def test_memory_jsonl_emits_heavy_metadata_only_on_first_page(self):
        content = '---\nname: Maple\n---\n' + ''.join(f'## Heading {n}\nBody\n' for n in range(80))
        note = self.put('.zcode/cli/memories/projects/maple/memory/test.md', content)
        with mock.patch.object(memory, 'redact', wraps=memory.redact) as redact:
            pages = list(self.run_memory('zcode', 'read', '--path', note, '--format', 'jsonl',
                                         '--outline', '--max-chars', 100))
        self.assertEqual(redact.call_count, 1)
        items = [p['items'][0] for p in pages]
        self.assertEqual(len(items[0]['outline']), 80)
        self.assertEqual(items[0]['frontmatter'], {'name': 'Maple'})
        self.assertEqual(''.join(i['text'] for i in items), content)
        self.assertGreater(len(items), 10)
        for item in items[1:]:
            self.assertFalse({'outline', 'frontmatter', 'duplicate_of', 'same_session_as'} & item.keys())
            for key in ('path', 'source_ref', 'sha256', 'text_chars', 'section_end'):
                self.assertEqual(item[key], items[0][key])

    def test_memory_jsonl_pages_use_one_read_and_one_redacted_snapshot(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from client_readers import cli
        content = '# One\r\n' + '甲ß🙂 password="synthetic\nfixture" done\r\n' * 100 + '# Two\nEnd\n'
        target = self.put('.zcode/cli/memories/projects/project-abcdef/memory/notes.md', content)
        stream = StringIO()
        with mock.patch.object(Path, 'home', return_value=self.home), \
                mock.patch.object(memory, 'read_file_bytes', wraps=memory.read_file_bytes) as reads, \
                mock.patch.object(sqlite3, 'connect', side_effect=AssertionError('opened SQLite')), redirect_stdout(stream):
            code = cli.main('zcode', ['memory', 'read', '--path', str(target), '--section', '0',
                                      '--max-chars', '17', '--format', 'jsonl'])
        self.assertEqual(code, 0)
        self.assertEqual(reads.call_count, 1)
        pages = [json.loads(line)['items'][0] for line in stream.getvalue().splitlines()]
        self.assertGreater(len(pages), 2)
        self.assertEqual(''.join(page['text'] for page in pages), memory.redact(content).split('# Two')[0])
        self.assertEqual(len({page['sha256'] for page in pages}), 1)
        self.assertEqual([page['next_text_offset'] for page in pages], [page['text_offset'] for page in pages[1:]] + [None])

    def test_memory_jsonl_resume_keeps_original_content_and_scope(self):
        folder = '.zcode/cli/memories/projects/project-abcdef/memory/'
        target = self.put(folder + 'one.md', '开头甲乙丙丁戊己庚')
        other = self.put(folder + 'other.md', 'unrelated')
        pages = self.run_memory('zcode', 'read', '--path', target, '--format', 'jsonl',
                                '--text-offset', 2, '--max-chars', 3)
        first = next(pages)['items'][0]
        target.write_text('changed after the first page')
        later = [page['items'][0] for page in pages]
        self.assertEqual([item['text'] for item in [first, *later]], ['甲乙丙', '丁戊己', '庚'])
        self.assertTrue(all(item['sha256'] == first['sha256'] for item in later))
        with self.assertRaisesRegex(memory.ReaderError, 'single_path_required'):
            self.run_memory('zcode', 'read', '--format', 'jsonl', '--path', target, other)

    def test_empty_persist_wal_without_shm_reads_cleanly_and_detects_race(self):
        from client_readers.common import database
        path = self.home / 'persist.sqlite'
        with closing(sqlite3.connect(path)) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('CREATE TABLE sample (n)')
            writer.execute('INSERT INTO sample VALUES (7)')
            writer.commit()
            writer.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        wal = Path(str(path) + '-wal')
        shm = Path(str(path) + '-shm')
        if shm.exists():
            shm.unlink()
        wal.write_bytes(b'')
        before = self.snapshot()
        with mock.patch('shutil.copyfile', side_effect=AssertionError('copied database')), database(path) as con:
            self.assertEqual(con.execute('SELECT n FROM sample').fetchone()[0], 7)
        self.assertFalse(shm.exists())
        self.assertEqual(self.snapshot(), before)
        with self.assertRaisesRegex(sqlite3.OperationalError, 'source_changed_during_read'):
            with database(path) as con:
                self.assertEqual(con.execute('SELECT n FROM sample').fetchone()[0], 7)
                wal.write_bytes(b'concurrent-frame')

    def test_memory_files_resolve_project_and_batch_read_open_only_selected_bodies(self):
        from client_readers.clients import zcode
        self.zdb([('s1', str(self.project), None)])
        z_dir = Path('.zcode/cli/memories/projects') / zcode.key(str(self.project)) / 'memory'
        z_one = self.put(z_dir / 'MEMORY.md', '# Index\napi_key=secret-value-12345\n')
        z_two = self.put(z_dir / 'topic.md', '# Topic\nBody')
        other = self.project.parent / 'Oak'
        other.mkdir()
        self.zdb_extra = self.home / '.zcode/cli/db/db.sqlite'
        with closing(sqlite3.connect(self.zdb_extra)) as con, con:
            con.execute('INSERT INTO session VALUES(?,?,?,1,2)', ('s2', str(other), None))
        self.put(Path('.zcode/cli/memories/projects') / zcode.key(str(other)) / 'memory/other.md', 'Unrelated')

        c_folder = self.session('claude')
        c_file = self.put(c_folder / 'MEMORY.md', 'Claude index')
        self.put('.codex/automations/auto1/automation.toml', f'name = "Demo"\ncwds = ["{self.project.as_posix()}"]\n')
        x_file = self.put('.codex/automations/auto1/memory.md', 'Automation note')
        self.put('.codex/memories_v2/memory_summary.md', 'Global index')

        with mock.patch.object(memory, 'read_file_bytes', side_effect=AssertionError('opened markdown body')):
            z_manifest = self.run_memory('zcode', 'files', '--resolve-project')
            self.assertEqual(z_manifest['metadata_scope'], 'store')
            by_path = {item['path']: item for item in z_manifest['items']}
            self.assertEqual(by_path[str(z_one)]['project'], {'path': str(self.project), 'basis': 'zcode_path_hash'})
            z_filtered = self.run_memory('zcode', 'files', '--project', self.project)
            self.assertEqual({item['path'] for item in z_filtered['items']}, {str(z_one), str(z_two)})

            c_manifest = self.run_memory('claude', 'files', '--project', self.project)
            self.assertEqual([item['path'] for item in c_manifest['items']], [str(c_file)])

            x_manifest = self.run_memory('codex', 'files', '--resolve-project')
            x_by_path = {item['path']: item for item in x_manifest['items']}
            self.assertEqual(x_by_path[str(x_file)]['project'], {'path': self.project.as_posix(), 'basis': 'automation_cwds'})
            with self.assertRaisesRegex(memory.ReaderError, 'project_metadata_required'):
                self.run_memory('codex', 'files', '--project', self.project)

        real_read = memory.read_file_bytes
        with mock.patch.object(memory, 'read_file_bytes', wraps=real_read) as opened:
            batch = self.run_memory('zcode', 'read', '--path', z_one, z_two)
        self.assertEqual([call.args[0]['path'] for call in opened.call_args_list], [str(z_one), str(z_two)])
        self.assertEqual([item['role'] for item in batch['items']], ['index', 'topic'])
        self.assertNotIn('secret-value-12345', batch['items'][0]['text'])
        outside = self.put('outside.md', 'escape')
        with self.assertRaisesRegex(memory.ReaderError, 'not_in_store'):
            self.run_memory('zcode', 'read', '--path', z_one, outside)
        with self.assertRaisesRegex(memory.ReaderError, 'single_path_required'):
            self.run_memory('zcode', 'read', '--path', z_one, z_two, '--section', 0)

    def test_unified_session_timestamps_and_dialogue_time_basis_across_six_clients(self):
        # 会话 A：10:03 问答结束，10:15 仅有工具结果/标题更新/摘要；会话 B：10:10 发生真实问答。
        t_early, t_qa_a, t_qa_b, t_late = (
            '2026-10-10T10:00:00Z', '2026-10-10T10:03:00Z', '2026-10-10T10:10:00Z', '2026-10-10T10:15:00Z')
        # 1. Claude & Qoder CLI & WorkBuddy & Codex JSONL
        claude_dir = self.home / 'claude_sessions'
        self.jsonl(claude_dir / 'a.jsonl', [
            dict(type='user', sessionId='a', uuid='u1', cwd='/work/Maple', timestamp=t_early,
                 message={'role': 'user', 'content': '提问 A'}),
            dict(type='assistant', sessionId='a', uuid='a1', cwd='/work/Maple', timestamp=t_qa_a,
                 message={'role': 'assistant', 'content': '回复 A'}),
            dict(type='user', sessionId='a', uuid='t1', cwd='/work/Maple', timestamp=t_late,
                 message={'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'c1', 'content': 'done'}]}),
            dict(type='ai-title', sessionId='a', aiTitle='重命名 A', timestamp=t_late),
        ])
        self.jsonl(claude_dir / 'b.jsonl', [
            dict(type='user', sessionId='b', uuid='u2', cwd='/work/Maple', timestamp=t_qa_b,
                 message={'role': 'user', 'content': '提问 B'}),
        ])
        for client in ('claude', 'qodercn'):
            act = sessions.run(client, sessions.parser(client).parse_args(['list', '--catalog-metadata', '--root', str(claude_dir)]))
            self.assertEqual([s['session_id'] for s in act['items']], ['a', 'b'])
            by_id = {s['session_id']: s for s in act['items']}
            self.assertEqual((by_id['a']['updated_at'], by_id['a']['last_message_at'], by_id['a']['created_basis']),
                             (t_late, t_qa_a, 'earliest_visible_record'))
            dlg = sessions.run(client, sessions.parser(client).parse_args(
                ['list', '--root', str(claude_dir), '--time-basis', 'dialogue']))
            self.assertEqual([s['session_id'] for s in dlg['items']], ['b', 'a'])
            recent_dlg = sessions.run(client, sessions.parser(client).parse_args(
                ['list', '--root', str(claude_dir), '--time-basis', 'dialogue', '--since', '2026-10-10T10:05:00Z']))
            self.assertEqual([s['session_id'] for s in recent_dlg['items']], ['b'])

        wb_dir = self.home / 'wb_sessions'
        self.jsonl(wb_dir / 'a.jsonl', [
            dict(type='message', sessionId='a', id='m1', role='user', cwd='/work/Maple', timestamp=t_qa_a, content='提问'),
            dict(type='function_call_result', sessionId='a', callId='c1', name='cmd', timestamp=t_late, output='ok'),
        ])
        wb_item = sessions.run('workbuddy', sessions.parser('workbuddy').parse_args(['list', '--catalog-metadata', '--root', str(wb_dir)]))['items'][0]
        self.assertEqual((wb_item['updated_at'], wb_item['last_message_at']), (t_late, t_qa_a))

        codex_dir = self.home / 'codex_sessions'
        self.jsonl(codex_dir / 'rollout-a.jsonl', [
            dict(type='session_meta', timestamp=t_early, payload=dict(id='a', cwd='/work/Maple')),
            dict(type='response_item', timestamp=t_qa_a,
                 payload=dict(type='message', role='assistant', phase='final_answer', content='结论')),
            dict(type='compacted', timestamp=t_late, payload=dict(message='压缩摘要')),
        ])
        cx_item = sessions.run('codex', sessions.parser('codex').parse_args(['list', '--catalog-metadata', '--root', str(codex_dir)]))['items'][0]
        self.assertEqual((cx_item['created_basis'], cx_item['updated_at'], cx_item['last_message_at']),
                         ('native', t_late, t_qa_a))

        # 2. ZCode SQLite（含项目下推与软删除过滤）及 Qoder Desktop SQLite
        z_path = self.home / 'zcode.sqlite'
        with closing(sqlite3.connect(z_path)) as con, con:
            con.execute('CREATE TABLE session(id TEXT, title TEXT, directory TEXT, time_created TEXT, time_updated TEXT, time_deleted INTEGER)')
            con.execute('CREATE TABLE message(id TEXT, session_id TEXT, time_created TEXT, data TEXT)')
            con.execute('CREATE TABLE part(id TEXT, message_id TEXT, session_id TEXT, time_created TEXT, data TEXT)')
            for idx in range(4):
                con.execute('INSERT INTO session VALUES(?,?,?,?,?,NULL)', (f'other-{idx}', 'Other', '/work/Other', t_early, t_late))
            con.execute('INSERT INTO session VALUES(?,?,?,?,?,1)', ('deleted', 'Gone', '/work/Maple', t_early, t_late))
            con.execute('INSERT INTO session VALUES(?,?,?,?,?,NULL)', ('target', 'Maple', '/work/Maple', t_early, t_late))
            con.execute('INSERT INTO message VALUES(?,?,?,?)', ('m1', 'target', t_qa_a, json.dumps({'role': 'user'})))
            con.execute('INSERT INTO part VALUES(?,?,?,?,?)', ('p1', 'm1', 'target', t_qa_a, json.dumps({'type': 'text', 'text': '真问题'})))
            con.execute('INSERT INTO message VALUES(?,?,?,?)', ('m2', 'target', t_late, json.dumps(
                {'role': 'user', 'semantics': {'origin': 'agent_runtime', 'kind': 'background_notification'}})))
            con.execute('INSERT INTO part VALUES(?,?,?,?,?)', ('p2', 'm2', 'target', t_late, json.dumps({'type': 'text', 'text': '后台'})))
        z_out = sessions.run('zcode', sessions.parser('zcode').parse_args(
            ['list', '--catalog-metadata', '--root', str(z_path), '--project', '/work/Maple', '--max-sessions', '2']))
        self.assertEqual([s['session_id'] for s in z_out['items']], ['target'])
        self.assertEqual(z_out['warnings'], [])
        self.assertEqual((z_out['items'][0]['projects'], z_out['items'][0]['last_message_at'], z_out['items'][0]['created_basis']),
                         (['/work/Maple'], t_qa_a, 'native'))

        q_path = self.home / 'qoder_main.sqlite'
        with closing(sqlite3.connect(q_path)) as con, con:
            con.execute('CREATE TABLE chat_sessions(session_id TEXT, title TEXT, cwd TEXT, created_at TEXT, updated_at TEXT)')
            con.execute('CREATE TABLE chat_session_messages(session_id TEXT, message_id TEXT, sequence INTEGER, payload_json TEXT, created_at TEXT)')
            con.execute('INSERT INTO chat_sessions VALUES(?,?,?,?,?)', ('qd', 'Qoder', '/work/Maple', t_early, t_late))
            con.execute('INSERT INTO chat_session_messages VALUES(?,?,?,?,?)', ('qd', 'm1', 1, json.dumps({'role': 'assistant', 'text': '回复'}), t_qa_a))
            con.execute('INSERT INTO chat_session_messages VALUES(?,?,?,?,?)', ('qd', 'm2', 2, json.dumps(
                {'role': 'assistant', 'parts': [{'id': 'p1', 'type': 'tool', 'tool': {'id': 'c1', 'name': 'ls', 'input': {}}}]}), t_late))
        q_item = sessions.run('qodercn', sessions.parser('qodercn').parse_args(['list', '--catalog-metadata', '--root', str(q_path)]))['items'][0]
        self.assertEqual((q_item['projects'], q_item['updated_at'], q_item['last_message_at']), (['/work/Maple'], t_late, t_qa_a))

        # 3. Antigravity CLI
        ag_root = self.home / 'ag'
        ag_root.mkdir()
        sid = '00000000-0000-4000-8000-000000000010'
        with closing(sqlite3.connect(ag_root / 'conversation_summaries.db')) as con, con:
            con.execute('CREATE TABLE conversation_summaries(conversation_id TEXT, title TEXT, workspace_uris TEXT, '
                        'last_modified_time TEXT, parent_conversation_id TEXT, step_count INTEGER)')
            con.execute('INSERT INTO conversation_summaries VALUES(?,?,?,?,?,3)',
                        (sid, 'AG', '["file:///work/Maple"]', t_late, ''))
        self.jsonl(ag_root / 'brain' / sid / '.system_generated/logs/transcript_full.jsonl', [
            dict(step_index=0, source='USER_EXPLICIT', type='USER_INPUT', created_at=t_early, content='排查'),
            dict(step_index=1, source='MODEL', type='PLANNER_RESPONSE', created_at=t_qa_a, content='结论'),
            dict(step_index=2, source='SYSTEM', type='CHECKPOINT', created_at=t_late, content='摘要'),
        ])
        ag_item = sessions.run('antigravity', sessions.parser('antigravity').parse_args(['list', '--catalog-metadata', '--root', str(ag_root)]))['items'][0]
        self.assertEqual((ag_item['updated_at'], ag_item['last_message_at'], ag_item['created_basis']),
                         (t_late, t_qa_a, 'earliest_visible_record'))

    def test_five_semantic_views_and_with_tool_call_alignment(self):
        command = '<command-name>/status</command-name>\n<command-message>status</command-message>\n<command-args></command-args>'
        claude_file = self.jsonl('views-claude.jsonl', [
            dict(type='user', sessionId='v', uuid='u1', cwd='/work/Maple', message={'role': 'user', 'content': '帮我检查'}),
            dict(type='user', sessionId='v', uuid='u2', cwd='/work/Maple', message={'role': 'user', 'content': command}),
            dict(type='user', sessionId='v', uuid='u3', cwd='/work/Maple', isCompactSummary=True,
                 message={'role': 'user', 'content': '前情摘要'}),
            dict(type='assistant', sessionId='v', uuid='a1', cwd='/work/Maple', message={'role': 'assistant', 'content': [
                {'type': 'text', 'text': '先跑检查'},
                {'type': 'tool_use', 'id': 'c1', 'name': 'run', 'input': {'cmd': 'check'}},
            ]}),
            dict(type='user', sessionId='v', uuid='t1', cwd='/work/Maple', message={'role': 'user', 'content': [
                {'type': 'tool_result', 'tool_use_id': 'c1', 'content': 'exit 0'},
            ]}),
            dict(type='assistant', sessionId='v', uuid='a2', cwd='/work/Maple',
                 message={'role': 'assistant', 'content': '一切正常'}),
        ])
        def view_texts(view):
            out = sessions.run('claude', sessions.parser('claude').parse_args(['read', '--root', str(claude_file), '--view', view]))
            self.assertEqual(out['coverage']['view'], view)
            return out['items']

        self.assertEqual([e['text'] for e in view_texts('user')], ['帮我检查', command])
        assistant_items = view_texts('assistant')
        self.assertEqual([(e['text'], e.get('with_tool_call', False)) for e in assistant_items],
                         [('先跑检查', True), ('一切正常', False)])
        self.assertEqual([e['text'] for e in view_texts('dialogue')], ['帮我检查', command, '先跑检查', '一切正常'])
        process_items = view_texts('process')
        self.assertEqual([(e['kind'], e['text']) for e in process_items],
                         [('tool_call', '{"cmd": "check"}'), ('tool_result', 'exit 0')])
        self.assertEqual(len(view_texts('full')), 7)
        # --record 展开与分页保持同一视图谓词
        step_ref = assistant_items[0]['record_ref']
        expanded = sessions.run('claude', sessions.parser('claude').parse_args(
            ['read', '--root', str(claude_file), '--view', 'assistant', '--record', step_ref, '--text-offset', '2']))
        self.assertEqual([e['text'] for e in expanded['items']], ['检查'])
        with self.assertRaisesRegex(sessions.ReaderError, 'view_conflicts_with_role'):
            sessions.run('claude', sessions.parser('claude').parse_args(
                ['read', '--root', str(claude_file), '--view', 'user', '--role', 'assistant']))

    def test_indexed_codex_activity_list_opens_no_transcripts(self):
        root = self.home / '.codex'
        (root / 'archived_sessions').mkdir(parents=True)
        rows = []
        for n in range(12):
            sid = f'00000000-0000-4000-8000-{n:012d}'
            path = root / 'sessions' / f'rollout-{sid}.jsonl'
            self.put(str(path) + ('.zst' if n % 2 else ''), 'body must stay closed')
            rows.append(dict(id=sid, thread_name=f'Title {n}', updated_at=f'2026-10-{n+1:02d}T00:00:00Z'))
        index = self.jsonl(root / 'session_index.jsonl', rows)
        original = Path.open
        with mock.patch.object(Path, 'home', return_value=self.home), \
                mock.patch.object(Path, 'open', autospec=True, side_effect=original) as opened, \
                mock.patch.object(sessions.runtime, 'open_zstd', side_effect=AssertionError('decompressed body')):
            out = sessions.run('codex', sessions.parser('codex').parse_args(['list', '--limit', '1']))
        self.assertEqual([c.args[0] for c in opened.call_args_list], [index])
        self.assertEqual(out['items'][0]['title'], 'Title 11')
        self.assertEqual(out['items'][0]['dialogue_time_status'], 'not_checked')
        self.assertEqual(out['next_offset'], 1)

    def test_sqlite_activity_list_only_queries_filtered_session_rows(self):
        from contextlib import contextmanager
        real_database = sessions.database
        for client, table, project_col, ddl in [
                ('zcode', 'session', 'directory', '(id, title, directory, time_created, time_updated, time_deleted)'),
                ('qodercn', 'chat_sessions', 'cwd', '(session_id, title, cwd, created_at, updated_at, deleted_at)')]:
            with self.subTest(client=client):
                path = self.home / (client + '.sqlite')
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute(f'CREATE TABLE {table}{ddl}')
                    db.executemany(f'INSERT INTO {table} VALUES(?, ?, ?, 1, 2, ?)', [
                        ('a', 'Maple', '/work/M_%/src', None), ('b', 'Sibling', '/work/M_%2', None),
                        ('c', 'Wildcard', '/work/Mxy/src', None), ('d', 'Deleted', '/work/M_%', 1),
                        ('e', 'Case', '/work/m_%', None)] +
                        [(str(n), 'Other', '/other', None) for n in range(12)])
                    db.execute('CREATE TABLE message(id, session_id, data, time_created)')
                    db.execute('CREATE TABLE part(id, message_id, session_id, data, time_created)')
                    db.execute('CREATE TABLE chat_session_messages(session_id, message_id, sequence, payload_json, created_at)')
                queries = []

                @contextmanager
                def traced(source):
                    with real_database(source) as con:
                        con.set_trace_callback(queries.append)
                        yield con

                with mock.patch.object(sessions, 'database', traced):
                    out = sessions.run(client, sessions.parser(client).parse_args(
                        ['list', '--root', str(path), '--project', '/work/M_%', '--max-sessions', '1']))
                self.assertEqual([s['session_id'] for s in out['items']], ['a'])
                self.assertEqual(out['warnings'], [])
                self.assertFalse(any('from message ' in q.lower() or 'from part ' in q.lower()
                                     or 'from chat_session_messages ' in q.lower() for q in queries), queries)
                scoped = next(q.lower() for q in queries if f'from {table} ' in q.lower())
                self.assertIn(project_col, scoped.split(' where ', 1)[1])
                self.assertIn('limit', scoped)

    def test_memory_batch_validates_all_paths_but_reads_only_the_returned_page(self):
        folder = '.claude/projects/example/memory'
        paths = [self.put(f'{folder}/p{i}.md', f'body {i}') for i in range(12)]
        for offset, next_offset in ((0, 1), (1, 2), (11, None), (12, None)):
            with self.subTest(offset=offset), mock.patch.object(memory, 'read_file_bytes', wraps=memory.read_file_bytes) as opened:
                result = self.run_memory('claude', 'read', '--path', *paths, '--limit', '1', '--offset', offset)
                expected = [str(p) for p in paths[offset:offset + 1]]
                self.assertEqual([call.args[0]['path'] for call in opened.call_args_list], expected)
                self.assertEqual([i['path'] for i in result['items']], expected)
                self.assertEqual(result['coverage']['total_items'], 12)
                self.assertEqual(result['next_offset'], next_offset)
        with mock.patch.object(memory, 'read_file_bytes', side_effect=AssertionError('read before validation')):
            with self.assertRaisesRegex(memory.ReaderError, 'not_in_store'):
                self.run_memory('claude', 'read', '--path', *paths, self.put('outside.md', 'outside'), '--limit', '1')

    def test_dialogue_time_unknown_survives_filter_and_native_creation_survives_inheritance(self):
        root = self.home / 'history'
        self.jsonl(root / 'unknown.jsonl', [
            dict(type='user', sessionId='unknown', message={'content': 'undated'}),
            dict(type='assistant', sessionId='unknown', timestamp='2020-01-01', message={'content': 'dated'})])
        self.jsonl(root / 'none.jsonl', [dict(type='ai-title', sessionId='empty', aiTitle='empty')])
        out = sessions.run('claude', sessions.parser('claude').parse_args(
            ['list', '--root', str(root), '--time-basis', 'dialogue', '--since', '2026-01-01']))
        self.assertEqual([s['session_id'] for s in out['items']], ['unknown'])
        self.assertIsNone(out['items'][0]['last_message_at'])
        self.assertEqual(out['coverage']['unknown_dialogue_times'], 1)
        self.assertFalse(out['coverage']['scan_complete'])
        path = self.jsonl('inherited.jsonl', [
            dict(type='session_meta', payload=dict(id='fork', timestamp='2026-10-10')),
            dict(type='response_item', timestamp='2026-10-01', payload=dict(type='message', role='user', content='older'))])
        item = sessions.run('codex', sessions.parser('codex').parse_args(
            ['list', '--catalog-metadata', '--root', str(path)]))['items'][0]
        self.assertEqual((item['created_at'], item['created_basis']), ('2026-10-10', 'native'))

    def test_antigravity_indexed_activity_does_not_open_transcript(self):
        from client_readers.clients import antigravity
        root = self.home / 'ag'
        sid = '00000000-0000-4000-8000-000000000001'
        self.jsonl(root / 'brain' / sid / '.system_generated/logs/transcript_full.jsonl', [])
        with closing(sqlite3.connect(root / antigravity.INDEX)) as db, db:
            db.execute('CREATE TABLE conversation_summaries(conversation_id, title, workspace_uris, last_modified_time, parent_conversation_id)')
            db.execute('INSERT INTO conversation_summaries VALUES(?, ?, ?, ?, NULL)', (sid, 'Title', '[]', '2026-01-01'))
        with mock.patch.object(antigravity, 'json_rows', side_effect=AssertionError('opened transcript')):
            out = sessions.run('antigravity', sessions.parser('antigravity').parse_args(['list', '--root', str(root)]))
        self.assertEqual(out['items'][0]['updated_at'], '2026-01-01')
        self.assertEqual(out['items'][0]['dialogue_time_status'], 'not_checked')

    def test_unindexed_list_reads_one_header_per_page_and_reports_coverage(self):
        root = self.home / 'unindexed'
        for i in range(12):
            self.jsonl(root / f'file-{i}.jsonl', [
                dict(type='user', sessionId=f'native-{i}', cwd='/work/Maple', message={'content': 'hello'}),
                dict(type='custom-title', sessionId=f'native-{i}', customTitle='Saved in body')])
        original = Path.open
        for offset in (0, 1):
            with mock.patch.object(Path, 'open', autospec=True, side_effect=original) as opened:
                out = sessions.run('claude', sessions.parser('claude').parse_args(
                    ['list', '--root', str(root), '--limit', '1', '--offset', str(offset)]))
            self.assertEqual([c.args[0] for c in opened.call_args_list], [Path(out['items'][0]['source'])])
            self.assertEqual(out['items'][0]['metadata_scan'], 'file_header')
            self.assertTrue(out['items'][0]['session_id'].startswith('native-'))
            self.assertFalse(out['coverage']['scan_complete'])
            self.assertEqual(out['next_offset'], offset + 1)
        full = sessions.run('claude', sessions.parser('claude').parse_args(
            ['list', '--root', str(root), '--query', 'Saved in body', '--catalog-metadata']))
        self.assertEqual(len(full['items']), 12)

    def test_empty_and_unchecked_dialogue_times_are_distinct(self):
        path = self.jsonl('empty.jsonl', [dict(type='ai-title', sessionId='empty', aiTitle='Title')])
        def list_session(*flags):
            return sessions.run('claude', sessions.parser('claude').parse_args(['list', '--root', str(path), *flags]))
        self.assertEqual(list_session()['items'][0]['dialogue_time_status'], 'not_checked')
        precise = list_session('--time-basis', 'dialogue')
        self.assertEqual(precise['items'][0]['dialogue_time_status'], 'no_dialogue')
        self.assertTrue(precise['coverage']['scan_complete'])
        self.assertEqual(list_session('--time-basis', 'dialogue', '--since', '2020-01-01')['items'], [])

    def test_batch_project_scope_opens_only_the_page_and_checks_codex_file_cwd(self):
        folder = self.home / '.codex/memories/rollout_summaries'
        docs = [self.put(folder / f'{n}.md', f'cwd: {self.project if n < 2 else self.home}\nBody {n}')
                for n in range(3)]
        original = Path.open
        with mock.patch.object(Path, 'open', autospec=True, side_effect=original) as opened:
            out = self.run_memory('codex', 'read', '--project', self.project, '--path', *docs, '--limit', '1', '--offset', '1')
        self.assertEqual([c.args[0] for c in opened.call_args_list], [docs[1]])
        self.assertEqual(out['items'][0]['project']['path'], str(self.project))
        with self.assertRaisesRegex(memory.ReaderError, 'not_in_store'):
            self.run_memory('codex', 'read', '--project', self.project, '--path', *docs, '--offset', '2')

    def test_codex_state_metadata_and_title_file_use_only_discovered_sources(self):
        root = self.home / 'relocated'
        (root / 'archived_sessions').mkdir(parents=True)
        sid = '00000000-0000-4000-8000-000000000001'
        rollout = self.jsonl(root / 'sessions' / f'rollout-{sid}.jsonl', [dict(type='session_meta', payload={'id': sid})])
        self.jsonl(root / 'unrelated/log.jsonl', [dict(type='session_meta', payload={'id': 'foreign'})])
        self.jsonl(root / 'session_index.jsonl', [dict(id=sid, thread_name='Chosen'), dict(id='gone', thread_name='Moved')])
        with closing(sqlite3.connect(root / 'state_8.sqlite')) as db, db:
            db.execute('CREATE TABLE threads(id, title, rollout_path, cwd, created_at_ms, updated_at_ms)')
            db.execute('INSERT INTO threads VALUES(?, ?, ?, ?, 1800, 3800)', (sid, 'Old title', str(rollout), '/work/Maple'))
        flags = ['list', '--root', str(root), '--project', '/work/Maple', '--max-sessions', '1']
        with mock.patch.object(sessions, 'read_metadata_header', side_effect=AssertionError('opened transcript')):
            out = sessions.run('codex', sessions.parser('codex').parse_args(flags))
        self.assertEqual([s['session_id'] for s in out['items']], [sid])
        item = out['items'][0]
        self.assertEqual((item['title'], item['project'], item['metadata_scan']), ('Chosen', '/work/Maple', 'thread_index'))
        self.assertEqual(item['created_at'], '1970-01-01T00:00:01.800000+00:00')
        self.assertEqual(item['updated_at'], '1970-01-01T00:00:03.800000+00:00')
        self.assertTrue(any(w.startswith('index_entries_without_source: 1') for w in out['warnings']))
        self.assertFalse(any(w.startswith('session_scan_limit:') for w in out['warnings']))

    def test_tool_accompaniment_is_context_and_not_a_process_phase(self):
        path = self.home / 'zcode.sqlite'
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript('CREATE TABLE session(id,title,directory,time_created,time_updated);'
                             'CREATE TABLE message(id,session_id,data,time_created);'
                             'CREATE TABLE part(id,message_id,session_id,data,time_created);')
            db.execute("INSERT INTO session VALUES('s','Demo','/work/Maple',1,5)")
            db.executemany("INSERT INTO message VALUES(?, 's', ?, ?)", [
                ('u', json.dumps(dict(role='user', semantics={'kind': 'slash_command', 'origin': 'real_user'})), 1),
                ('a', json.dumps(dict(role='assistant')), 2)])
            for n, (message, part) in enumerate([
                    ('u', dict(type='text', text='/check')), ('a', dict(type='text', text='Before')),
                    ('a', dict(type='tool', callID='c', tool='check', state={'output':'failed'})),
                    ('a', dict(type='text', text='After'))]):
                db.execute("INSERT INTO part VALUES(?, ?, 's', ?, ?)", (str(n), message, json.dumps(part), n))
        def run(*options):
            args = sessions.parser('zcode').parse_args(['read', '--root', str(path), '--session', 's', *options])
            return sessions.run('zcode', args)
        legacy = run()
        self.assertEqual((legacy['coverage']['view'], [e['text'] for e in legacy['items']]), ('messages_only', ['Before', 'After']))
        self.assertEqual([e['text'] for e in run('--view', 'dialogue')['items']], ['/check', 'Before', 'After'])
        self.assertTrue(all(e['with_tool_call'] for e in run('--view', 'assistant')['items']))
        self.assertEqual([e['kind'] for e in run('--view', 'process')['items']], ['tool_call', 'tool_result'])

    def test_native_preambles_supply_project_and_creation_before_time_filter(self):
        stamp = '2026-12-01T08:00:00Z'
        for client in ('claude', 'qodercn', 'workbuddy'):
            with self.subTest(client=client):
                header = ([dict(type='session-meta', sessionId='s', timestamp=stamp)] if client == 'workbuddy'
                          else [dict(type='mode', sessionId='s', mode='default'),
                                dict(type='session-owner', sessionId='s'), dict(type='ai-title', sessionId='s', aiTitle='Maple')])
                row = (dict(type='message', role='user', content='hello', id='u') if client == 'workbuddy'
                       else dict(type='user', message={'role': 'user', 'content': 'hello'}, uuid='u'))
                path = self.jsonl(client + '/s.jsonl', [*header, dict(row, sessionId='s', cwd='/workspace/Maple', timestamp=stamp)])
                def listing(*flags):
                    return sessions.run(client, sessions.parser(client).parse_args(['list', '--root', str(path), *flags]))
                item = listing('--project', '/workspace/Maple')['items'][0]
                self.assertEqual((item['session_id'], item['project'], item['created_at']), ('s', '/workspace/Maple', stamp))
                self.assertEqual(listing('--until', '2020-01-01')['items'], [])
                self.assertEqual(len(listing('--until', stamp)['items']), 1)

    def test_bounded_header_leaves_unknown_until_visible(self):
        for rows in ([dict(type='mode', sessionId='s')] * 50,
                     [dict(type='mode', sessionId='s', padding='x' * 70000)]):
            path = self.jsonl('s.jsonl', [dict(type='mode', sessionId='s'), *rows,
                dict(type='user', sessionId='s', timestamp='2026-12-01', cwd='/workspace', message={'content': 'hello'})])
            out = sessions.run('claude', sessions.parser('claude').parse_args(['list', '--root', str(path), '--until', '2020-01-01']))
            self.assertEqual(out['coverage']['unknown_creation_times'], 1)
            self.assertEqual(out['items'][0]['time_filter_status'], 'unknown')
            self.assertFalse(out['coverage']['scan_complete'])
            self.assertTrue(any('creation_time_unknown' in w for w in out['warnings']))

    def test_antigravity_until_checks_start_or_reports_unknown(self):
        from client_readers.clients import antigravity
        root = self.home / 'ag-until'
        root.mkdir()
        ids = [f'00000000-0000-4000-8000-{n:012d}' for n in range(3)]
        with closing(sqlite3.connect(root / antigravity.INDEX)) as db, db:
            db.execute('CREATE TABLE conversation_summaries(conversation_id,title,workspace_uris,last_modified_time,parent_conversation_id)')
            for sid, stamp in zip(ids, ['2019-01-01', '2026-01-01', None]):
                db.execute('INSERT INTO conversation_summaries VALUES(?,?,?,?,NULL)', (sid, 'Test', '[]', '2026-12-01'))
                self.jsonl(root / 'brain' / sid / '.system_generated/logs/transcript_full.jsonl',
                           [dict(step_index=0, source='USER_EXPLICIT', type='USER_INPUT', content='hi', created_at=stamp)])
        out = sessions.run('antigravity', sessions.parser('antigravity').parse_args(['list', '--root', str(root), '--until', '2020-01-01']))
        self.assertEqual([(s['session_id'], s['time_filter_status']) for s in out['items']],
                         [(ids[0], 'match'), (ids[2], 'unknown')])
        self.assertEqual(out['coverage']['unknown_creation_times'], 1)
        self.assertFalse(out['coverage']['scan_complete'])

    def test_segmented_codex_uses_thread_index_and_requires_an_explicit_source(self):
        root = self.home / '.codex'
        (root / 'archived_sessions').mkdir(parents=True)
        thread = '00000000-0000-4000-8000-000000000001'
        part = '00000000-0000-4000-8000-000000000002'
        stem = f'rollout-2026-12-01T10-00-00-{thread}'
        old = self.put(root / 'sessions' / (stem + '.jsonl.zst'), 'must stay closed during lookup')
        active = self.jsonl(root / 'sessions' / (stem + '_' + part + '.jsonl'), [
            dict(type='session_meta', payload=dict(id=thread, timestamp='2026-12-01', cwd='/work/Maple')),
            dict(type='response_item', payload=dict(type='message', role='user', content='new segment'))])
        self.jsonl(root / 'session_index.jsonl', [dict(id=thread, thread_name='Maple')])
        with closing(sqlite3.connect(root / 'state_5.sqlite')) as db, db:
            db.execute('CREATE TABLE threads(id,title,rollout_path,cwd,created_at,updated_at)')
            db.execute('INSERT INTO threads VALUES(?,?,?,?,?,?)',
                       (thread, 'Maple', str(active), '/work/Maple', '2026-12-01', '2026-12-02'))
        def run(action, *flags):
            return sessions.run('codex', sessions.parser('codex').parse_args([action, '--root', str(root), *flags]))
        with mock.patch.object(sessions.runtime, 'open_zstd', side_effect=AssertionError('unrelated decompression')) as decode:
            out = run('list', '--project', '/work/Maple', '--max-sessions', '1')
            self.assertEqual([s['session_id'] for s in out['items']], [thread])
            self.assertFalse(any(w.startswith('session_scan_limit') for w in out['warnings']))
            self.assertEqual(set(out['items'][0]['segment_sources']), {str(old.resolve()), str(active.resolve())})
            self.assertEqual(run('list', '--until', '2020-01-01')['items'], [])
            candidates = run('list', '--session', thread, '--max-sessions', '1')['items']
            self.assertEqual({s['source'] for s in candidates}, {str(old.resolve()), str(active.resolve())})
            for action, flags in [('read', []), ('search', ['--query', 'new'])]:
                with self.assertRaisesRegex(sessions.ReaderError, 'ambiguous_session') as error:
                    run(action, '--session', thread, '--max-sessions', '1', *flags)
                self.assertEqual(set(error.exception.candidates), {str(old.resolve()), str(active.resolve())})
            decode.assert_not_called()
        args = sessions.parser('codex').parse_args(['read', '--session', thread, '--root', str(active)])
        out = sessions.run('codex', args)
        self.assertEqual([e['text'] for e in out['items']], ['new segment'])

    def test_request_envelopes_and_attachment_references_keep_dialogue_dates(self):
        stamp = '2026-12-01T00:00:00Z'
        rows = {
            'claude': [
                dict(type='api-request-blob', sessionId='s', hash='example',
                     message={'role': 'assistant', 'content': 'request copy'}),
                dict(type='user', sessionId='s', message={'content': 'visible'}, timestamp=stamp)],
            'codex': [
                dict(type='session_meta', payload={'id': 's'}),
                dict(type='response_item', payload={'type': 'additional_tools', 'role': 'developer', 'tools': []}),
                dict(type='response_item', payload={'type': 'message', 'role': 'user', 'content': 'visible'},
                     timestamp=stamp)],
            'workbuddy': [
                dict(type='message', role='user', sessionId='s', timestamp=stamp, content=[
                    {'type': 'text', 'text': 'visible'},
                    {'type': 'image_blob_ref', 'blob_id': 'img', 'blob_path': 'private.bin'}])]}
        for client, records in rows.items():
            with self.subTest(client=client):
                path = self.jsonl(client + '.jsonl', records)
                parser = sessions.parser(client)
                args = parser.parse_args(['list', '--root', str(path), '--time-basis', 'dialogue'])
                self.assertEqual(sessions.run(client, args)['items'][0]['last_message_at'], stamp)
                args = parser.parse_args(['read', '--root', str(path), '--view', 'full'])
                events = sessions.run(client, args)['items']
                expected = ['message', 'attachment'] if client == 'workbuddy' else ['message']
                self.assertEqual([e['kind'] for e in events], expected)
                self.assertNotIn('private.bin', json.dumps(events))

    def test_native_message_keys_link_tool_calls_across_rows_and_pages(self):
        def text(value):
            return [{'type': 'text', 'text': value}]

        def claude(message_id, content, row):
            return dict(type='assistant', sessionId='s', uuid=f'row-{row}',
                        message={'id': message_id, 'role': 'assistant', 'content': content})

        def buddy(kind, row, step, **fields):
            return dict(type=kind, sessionId='s', id=f'row-{row}',
                        providerData={'conversationRequestId': 'req', 'messageId': 'a', 'stepSeq': step}, **fields)

        tool = [{'type': 'tool_use', 'id': 'c1', 'name': 'check', 'input': {}}]
        examples = {
            'claude': [claude('a', text('first'), 1), claude('b', text('unrelated'), 2),
                       claude('a', tool, 3), claude('a', text('last'), 4)],
            'workbuddy': [buddy('message', 1, 1, role='assistant', content=text('first')),
                          buddy('message', 2, 2, role='assistant', content=text('unrelated')),
                          buddy('function_call', 3, 1, parentId='row-2', callId='c1', name='check', arguments='{}'),
                          buddy('message', 4, 1, role='assistant', content=text('last'))]}
        for client, rows in examples.items():
            with self.subTest(client=client):
                path = self.jsonl(client + '.jsonl', rows)

                def read(*flags):
                    args = sessions.parser(client).parse_args(['read', '--root', str(path), *flags])
                    return sessions.run(client, args)['items']

                first = read('--view', 'assistant', '--limit', '1')[0]
                self.assertTrue(first['with_tool_call'])
                self.assertEqual([(e['text'], e.get('with_tool_call', False)) for e in read('--view', 'assistant')],
                                 [('first', True), ('unrelated', False), ('last', True)])
                self.assertEqual([e['kind'] for e in read('--view', 'process')], ['tool_call'])
                self.assertTrue(read('--view', 'assistant', '--record', first['record_ref'])[0]['with_tool_call'])

    def test_memory_project_search_and_batch_read_do_not_open_unrelated_sources(self):
        from client_readers.clients import claude, zcode
        other = self.project.parent / 'Other'
        other.mkdir()
        self.zdb([('s', str(self.project), None), ('o', str(other), None)])
        for client in ('claude', 'zcode'):
            with self.subTest(client=client):
                def folder(cwd):
                    if client == 'claude':
                        return self.session('claude', cwd)
                    return Path('.zcode/cli/memories/projects') / zcode.key(str(cwd)) / 'memory'

                here = folder(self.project)
                one = self.put(here / 'one.md', 'needle')
                two = self.put(here / 'two.md', 'needle')
                self.put(folder(other) / 'other.md', 'needle')
                with mock.patch.object(Path, 'open', autospec=True, side_effect=Path.open) as opened:
                    found = self.run_memory(client, 'search', '--project', self.project, '--query', 'needle')
                self.assertEqual({e['path'] for e in found['items']}, {str(one), str(two)})
                self.assertEqual({c.args[0] for c in opened.call_args_list if c.args[0].suffix == '.md'}, {one, two})
                if client == 'claude':
                    with mock.patch.object(claude, 'json_sessions', wraps=claude.json_sessions) as scanned:
                        self.run_memory(client, 'read', '--project', self.project, '--path', one, two)
                    self.assertEqual([c.args[1] for c in scanned.call_args_list], [one.parent.parent])

    def test_header_budget_and_early_stop_are_measured_on_the_input_stream(self):
        import io
        from contextlib import closing
        from client_readers.common import metadata_rows

        class Measured(io.BytesIO):
            def readline(self, n=-1):
                line = super().readline(n)
                sizes.append(len(line))
                return line

        path = self.home / 'sample.jsonl'
        row = dict(type='user', sessionId='s', cwd='/workspace', timestamp='2026-01-01', message={'content': 'hi'})
        ready = json.dumps(row).encode() + b'\n'
        for data, max_lines, max_bytes in [(b'{}\n' * 100, 32, 96), (b'x' * (100 * 1024), 1, 64 * 1024)]:
            sizes = []
            warnings = []
            with mock.patch.object(Path, 'open', return_value=Measured(data)), closing(metadata_rows(path, warnings)) as rows:
                list(rows)
            self.assertEqual((len(sizes), sum(sizes)), (max_lines, max_bytes))
            self.assertTrue(any(w.startswith('file_header_limit') for w in warnings))
        item = dict(client='claude', source=str(path), created_at=None, project=None)
        sizes = []
        with mock.patch.object(Path, 'open', return_value=Measured(ready + b'x' * 100000)):
            sessions.read_metadata_header(item, [])
        self.assertEqual(sizes, [len(ready)])

    def test_claude_directory_filter_checks_native_cwd_before_counting_matches(self):
        from client_readers.clients.claude import encode
        root = self.home / '.claude/projects'
        wanted = '/work/A.B'
        for cwd, sid in [(wanted, 'yes'), ('/work/A-B', 'collision'), (wanted + '/child', 'child'), ('/other', 'elsewhere')]:
            self.jsonl(root / encode(cwd) / (sid + '.jsonl'), [
                dict(type='mode', mode='default', sessionId=sid),
                dict(type='user', sessionId=sid, cwd=cwd, timestamp='2026-10-01', message={'content': 'hi'})])
        with mock.patch.object(Path, 'open', autospec=True, side_effect=Path.open) as opened:
            args = sessions.parser('claude').parse_args(['list', '--root', str(root), '--project', wanted])
            output = sessions.run('claude', args)
        self.assertEqual({s['session_id'] for s in output['items']}, {'yes', 'child'})
        self.assertNotIn('elsewhere.jsonl', [c.args[0].name for c in opened.call_args_list])

    def test_oversized_preamble_uses_only_verified_tail_cwd_and_never_tail_creation_time(self):
        import io

        class Measured(io.BytesIO):
            def readline(self, n=-1):
                data = super().readline(n)
                sizes.append(len(data))
                return data

            def read(self, n=-1):
                data = super().read(n)
                sizes.append(len(data))
                return data

        for tail_id, expected in [('s', '/work/Maple'), ('different', None)]:
            rows = [dict(type='mode', sessionId='s'),
                    dict(type='api-request-blob', sessionId='s', message={'content': 'x' * 100000}),
                    dict(type='assistant', sessionId=tail_id, cwd='/work/Maple', timestamp='2026-12-10')]
            raw = b''.join(json.dumps(row).encode() + b'\n' for row in rows)
            sizes = []
            item = dict(client='claude', source=str(self.home / 's.jsonl'), created_at=None, project=None)
            with mock.patch.object(Path, 'open', return_value=Measured(raw)) as opened:
                sessions.read_metadata_header(item, [], lookup_project=True)
            opened.assert_called_once()
            self.assertLessEqual(sum(sizes), 64 * 1024)
            self.assertEqual(item['project'], expected)
            self.assertIsNone(item['created_at'])
