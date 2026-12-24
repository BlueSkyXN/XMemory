"""原生数据库、文件和显式材料的隔离回归。所有来源都是虚构的。"""
from contextlib import closing, nullcontext, redirect_stdout, redirect_stderr
from io import StringIO
import json
from pathlib import Path
import sqlite3
from unittest import mock

from tests.test_client_memory import MemoryFixture
from client_readers import cli, common, native_memory, portable


SID = '00000000-0000-4000-8000-000000000001'
OTHER = '00000000-0000-4000-8000-000000000002'
SUMMARY = "v1\n## User Profile\n## User preferences\n## General Tips\n## What's in Memory\n"
CLIENTS = ('codex', 'claude', 'zcode', 'workbuddy', 'antigravity', 'qodercn')


class DualSources(MemoryFixture):
    def call(self, client, *args, code=0):
        out, err = StringIO(), StringIO()
        with mock.patch.object(Path, 'home', return_value=self.home), redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(client, list(map(str, args)))
        self.assertEqual((rc, err.getvalue()), (code, ''), out.getvalue()[:300])
        self.assertNotIn('DEMO_PRIVATE', out.getvalue())
        return ([json.loads(line) for line in out.getvalue().splitlines()]
                if 'jsonl' in args else json.loads(out.getvalue()))

    def sql(self, path, schema, rows=()):
        path = self.home / path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(schema)
            for sql, values in rows:
                db.execute(sql, values)
        return path

    def extracts(self, v='v1', text='Maple', other=True):
        folder = 'memories' if v == 'v1' else 'memories_v2'
        rows = [('INSERT INTO stage1_outputs VALUES(?, 10, ?, ?, "demo", 13, 2, 12, 1, 10)',
                 (SID, 'Earlier rule' if v == 'v1' else '', text))]
        if other:
            rows.append(('INSERT INTO stage1_outputs VALUES(?,11,"","Only in SQL",NULL,14,NULL,NULL,0,NULL)', (OTHER,)))
        return self.sql('.codex/' + folder + '_1.sqlite', '''
          CREATE TABLE stage1_outputs(thread_id TEXT PRIMARY KEY,source_updated_at,raw_memory,
             rollout_summary,rollout_slug,generated_at,usage_count,last_usage,selected_for_phase2,
             selected_for_phase2_source_updated_at);
          CREATE TABLE jobs(kind,job_key,status,retry_at,retry_remaining,ownership_token,last_error);
          CREATE TABLE consolidation_progress(singleton,max_thread_count);
          INSERT INTO consolidation_progress VALUES(1,32);
        ''', rows + [('INSERT INTO jobs VALUES("memory_stage1",?,"error",77,2,"DEMO_PRIVATE","DEMO_PRIVATE")', (SID,))])

    def md(self, v='v1', text='Maple', sid=SID):
        folder = 'memories' if v == 'v1' else 'memories_v2'
        return self.put(f'.codex/{folder}/rollout_summaries/{sid}.md',
                        f'thread_id: {sid}\nupdated_at: 1970-01-01T00:00:10+00:00\ncwd: {self.project}\n\n{text}\n')

    def state(self, mode='enabled', suffix=''):
        return self.sql('.codex/state_5.sqlite', '''
          CREATE TABLE threads(id TEXT PRIMARY KEY,cwd,title,rollout_path,updated_at_ms,memory_mode,archived,source);
          ''', [('INSERT INTO threads VALUES(?,?,?,?,15000,?,0,"cli")',
                 (SID, str(self.project), 'SQL title', f'/demo/rollout-{SID}{suffix}.jsonl', mode))])

    def test_fingerprints_preserve_raw_bytes_and_compare_only_recognized_payloads(self):
        self.extracts()
        p = self.md()
        before = self.snapshot()
        out = self.call('codex', 'memory', 'check', '--fingerprints', '--version', 'v1')
        entries = {x['backend']: x for x in out['items'] if x['role'] == 'session_summary' and x['thread_id'] == SID}
        self.assertTrue(out['coverage']['fingerprints'])
        self.assertEqual(entries['file']['content_sha256'], entries['sqlite']['content_sha256'])
        self.assertNotEqual(entries['file']['sha256'], entries['sqlite']['sha256'])
        self.assertTrue(all('text' not in x for x in out['items']))
        self.assertNotIn('Earlier rule', str(out))
        self.assertEqual(self.snapshot(), before)
        p.write_bytes(p.read_bytes().rstrip(b'\n'))
        result = self.call('codex', 'memory', 'check', '--source', 'file', '--version', 'v1', '--fingerprints')
        self.assertIsNone(result['items'][0]['content_sha256'])
        self.assertFalse(result['coverage']['scan_complete'])
        self.assertNotIn('fingerprints', self.call('codex', 'memory', 'check')['coverage'])
        for extra in [('files',), ('check', '--summary'), ('check', '--thread', SID, '--include-text')]:
            self.assertIn('fingerprints_require_check', self.call('codex', 'memory', *extra, '--fingerprints', code=2)['error'])

    def test_changes_state_drift_rejects_eligibility_and_project_changes(self):
        self.extracts(other=False)
        db_path = self.state()
        original = native_memory._run
        for field, value, rc in [('updated_at_ms', 90000, 0), ('cwd', 'other', 2), ('memory_mode', 'disabled', 2)]:
            with self.subTest(field=field):
                def mutate(*args, **kw):
                    output = original(*args, **kw)
                    with closing(sqlite3.connect(db_path)) as db, db:
                        db.execute('UPDATE threads SET ' + field + '=?', (value,))
                    return output
                with mock.patch.object(native_memory, '_run', side_effect=mutate):
                    out = self.call('codex', 'memory', 'check', '--with-state', '--fingerprints',
                                    '--source', 'sqlite', '--version', 'v1', code=rc)
                if rc:
                    self.assertIn('source_changed_during_read', out['error'])
                    self.assertNotIn('items', out)
                else:
                    self.assertEqual(out['items'][0]['memory_mode'], 'enabled')
                    self.assertNotIn('thread_updated_at', out['items'][0])

    def test_fingerprints_respect_file_scope_and_workbuddy_project_discovery(self):
        self.session('workbuddy')
        topic = self.put('workspace/Maple/.workbuddy/memory/2026-01-01.md', 'DEMO_PRIVATE')
        self.put('.workbuddy/MEMORY.md', 'global')
        cmd = ['memory', 'check', '--fingerprints']
        before = self.snapshot()
        with mock.patch.object(common, 'open_readonly_database', side_effect=AssertionError('opened database')):
            global_only = self.call('workbuddy', *cmd, '--source', 'file')
            self.assertEqual(len(global_only['items']), 1)
            self.assertTrue(any(w.startswith('workspace_project_required') for w in global_only['warnings']))
            selected = self.call('workbuddy', *cmd, '--source', 'file', '--project', self.project)
            self.assertEqual([r['path'] for r in selected['items']], [str(topic)])
            self.call('workbuddy', *cmd, '--source', 'file', '--resolve-project', code=2)
        full = self.call('workbuddy', *cmd, '--resolve-project')
        self.assertEqual(len(full['items']), 2)
        self.assertTrue(all(x['content_sha256'] for x in full['items']))
        self.assertEqual(self.snapshot(), before)

    def test_session_jsonl_enumerates_once_and_keeps_empty_and_last_page(self):
        rows = [dict(client='claude', session_id='group'+str(k), id='r1', timestamp=k,
                     seq=1, role='user', kind='message', text='DEMO_PRIVATE') for k in range(5)]
        path = self.jsonl('selected.jsonl', rows)
        from client_readers import projections
        cmd = ['sessions', 'list', '--input', path, '--format', 'jsonl', '--limit', '2']
        with mock.patch.object(projections, 'catalogue', wraps=projections.catalogue) as load:
            pages = self.call('claude', *cmd)
            self.assertEqual(load.call_count, 1)
        self.assertEqual([p['next_offset'] for p in pages], [2, 4, None])
        self.assertEqual([p['coverage']['scan_complete'] for p in pages], [False, False, True])
        self.assertEqual({p['coverage']['total_items'] for p in pages}, {5})
        self.assertEqual({r['session_id'] for p in pages for r in p['items']}, {r['session_id'] for r in rows})
        path.write_text('', encoding='utf-8')
        pages = self.call('claude', *cmd)
        self.assertEqual([p['items'] for p in pages], [[]])
        for extra in (['list', '--offset', '1'], ['read', '--session', SID]):
            error = self.call('claude', 'sessions', *extra, '--format', 'jsonl', code=2)[0]
            self.assertIn('jsonl_requires_full_list', error['error'])

    def test_interleaved_input_uses_one_scan_and_matches_unindexed_reader(self):
        rows = [dict(client='claude', session_id=f's{i}', id=f'm{j}', timestamp=100+i+j,
                     project='/demo/maple', seq=j, role='user', kind='message',
                     text=f'第 {i} 组日报 {j}，密码=DEMO_PRIVATE。')
                for j in range(3) for i in range(20)]
        rows.insert(1, dict(rows[0], client='codex', text='DEMO_PRIVATE'))
        rows.append(dict(rows[-1], session_id='other', project='/demo/birch', text='DEMO_PRIVATE'))
        path = self.jsonl('联合材料.jsonl', rows)
        before = self.snapshot()
        common_args = ['--input', path, '--project', '/demo/maple']
        for args in (['search', '--query', '日报', '--limit', '75'],
                     ['search', '--query', '日报', '--offset', '7', '--limit', '5'],
                     ['search', '--query', '不存在'], ['list', '--time-basis', 'dialogue'],
                     ['read', '--view', 'dialogue', '--complete', '--session', 's3']):
            with self.subTest(args=args):
                cmd = ['sessions', *args, *common_args]
                with mock.patch.object(portable, 'event_request', return_value=nullcontext()):
                    expected = self.call('claude', *cmd)
                with mock.patch.object(portable, 'json_rows', wraps=portable.json_rows) as scans:
                    actual = self.call('claude', *cmd)
                self.assertEqual(actual, expected)
                self.assertEqual(scans.call_count, 1)
        self.assertEqual(before, self.snapshot())

    def test_index_keeps_invalid_rows_visible_and_rejects_changed_source(self):
        from client_readers import projections
        row = dict(client='codex', session_id='north', id='1', seq=1, timestamp=100,
                   role='user', kind='message', text='初始约定')
        path = self.jsonl('in.jsonl', [row, dict(row, session_id='south'), {'broken': True}])
        with path.open('ab') as f:
            f.write(b'{"partial":')
        args = ['sessions', 'search', '--input', path, '--query', '约定']
        result = self.call('codex', *args)
        self.assertEqual(len(result['items']), 2)
        self.assertFalse(result['coverage']['scan_complete'])
        self.assertEqual({w.partition(':')[0] for w in result['warnings']},
                         {'invalid_or_partial_record', 'invalid_supplied_schema'})

        self.jsonl(path, [row, row])
        self.assertIn('ambiguous_input', self.call('codex', *args, code=2)['error'])
        self.jsonl(path, [row])
        original = projections.catalogue

        def replace_after_catalogue(*a):
            found = original(*a)
            self.jsonl('replacement.jsonl', [dict(row, text='DEMO_PRIVATE')]).replace(path)
            return found

        with mock.patch.object(projections, 'catalogue', side_effect=replace_after_catalogue):
            changed = self.call('codex', *args, code=2)
        self.assertIn('source_changed_during_read', changed['error'])
        self.assertNotIn('items', changed)
        self.jsonl(path, [dict(row, text='新约定')])
        self.assertEqual(self.call('codex', *args)['items'][0]['text'], '新约定')

    def test_one_input_index_survives_window_retry_and_rejects_another_file(self):
        from client_readers import sessions
        rows = [dict(client='codex', session_id=SID, id=str(i), seq=i, timestamp=100+i,
                     role='user', kind='message', text=f'第{i}条决定。'*40) for i in range(8)]
        path = self.jsonl('events.jsonl', rows)
        other = self.put('another.db', 'DEMO_PRIVATE')
        read = ['sessions', 'read', '--input', path, '--session', SID, '--view', 'dialogue', '--complete']
        with portable.event_request(batch=True), mock.patch.object(sessions, 'MAX_DIALOGUE_BYTES', 3200), \
                mock.patch.object(portable, 'json_rows', wraps=portable.json_rows) as scan:
            self.call('codex', 'sessions', 'list', '--input', path)
            self.assertIn('dialogue_too_large', self.call('codex', *read, code=2)['error'])
            number, texts, digests = 1, [], set()
            while number:
                page = self.call('codex', *read, '--window', str(number))
                window = page['coverage']['window']
                texts.extend(r['text'] for r in page['items'])
                digests.add(window['digest'])
                number = window['next_window']
            self.assertEqual(texts, [r['text'] for r in rows])
            self.assertEqual((scan.call_count, len(digests)), (1, 1))
            with mock.patch.object(common, 'open_readonly_database', side_effect=AssertionError('changed source')):
                error = self.call('codex', 'sessions', 'read', '--input', other, '--session', SID, code=2)
            self.assertIn('source_changed_during_read', error['error'])

    def test_compare_all_versions_disjoint_sources_and_readiness(self):
        self.extracts()
        self.extracts('v2', 'Narrower')
        self.md()
        self.md('v2', 'Narrower')
        self.put('.codex/memories_v2/memory_summary.md', SUMMARY)
        self.state()
        before = self.snapshot()
        check = self.call('codex', 'memory', 'check', '--with-state')
        c = check['coverage']
        self.assertEqual(c['comparison'], dict(threads=2, both_versions=2, sqlite_only_threads=1,
                         cross_version_same=1, cross_version_different=1,
                         v1_matched=1, v2_matched=1, v1_sqlite_only=1, v2_sqlite_only=1))
        self.assertTrue(c['versions']['v2']['default_v2_ready'])
        self.assertEqual(c['indexed_modes'], {'enabled': 1})
        self.assertEqual(c['versions']['v2']['extract_without_index'], 1)
        self.assertEqual(c['versions']['v1']['selected'], 1)
        self.assertEqual(c['versions']['v2']['extracted'], 2)
        self.assertEqual(c['counts']['sqlite/raw_extract'], 1)
        self.assertEqual(len([r for r in check['items'] if r.get('thread_id') == SID]), 5)
        self.assertNotIn('Narrower', json.dumps(check))
        self.assertEqual(self.snapshot(), before)
        self.put('.codex/memories_v2/memory_summary.md', SUMMARY + '文' * 3309)
        stat = self.call('codex', 'memory', 'check', '--summary')
        self.assertFalse(stat['coverage']['versions']['v2']['default_v2_ready'])
        self.assertEqual(stat['items'], [])

    def test_sql_inventory_jobs_and_state_are_separate(self):
        self.extracts()
        self.state('disabled')
        with mock.patch.object(native_memory, 'state_rows', side_effect=AssertionError('state opened')), \
                mock.patch.object(native_memory, 'body', side_effect=AssertionError('body opened')):
            page = self.call('codex', 'memory', 'files', '--source', 'sqlite', '--version', 'v1',
                             '--role', 'session_summary', '--format', 'jsonl', '--limit', '1')
        self.assertEqual([p['next_offset'] for p in page], [1, None])
        job = self.call('codex', 'memory', 'jobs', '--version', 'v1', '--thread', SID, '--with-state')
        self.assertEqual(job['items'][0]['status'], 'error')
        self.assertNotIn('ownership_token', job['items'][0])
        self.assertEqual(job['items'][0]['memory_mode'], 'disabled')
        self.assertEqual(job['coverage']['thread_memory_mode'], 'disabled')
        self.assertEqual(job['coverage']['versions']['v1']['max_consolidated_threads'], 32)

    def test_matching_conflicting_file_only_and_ambiguous(self):
        self.extracts(other=False)
        self.md(text='Changed')
        self.md(sid=OTHER, text='Only in file')
        result = self.call('codex', 'memory', 'check', '--version', 'v1')
        self.assertFalse(result['coverage']['scan_complete'])
        self.assertEqual(result['coverage']['comparison']['v1_different'], 1)
        self.assertEqual(result['coverage']['comparison']['v1_file_only'], 1)
        self.put('.codex/memories/rollout_summaries/copy.md', f'thread_id: {SID}\n\nMaple\n')
        self.assertEqual(self.call('codex', 'memory', 'check', '--version', 'v1')
                         ['coverage']['comparison']['v1_ambiguous'], 1)

    def test_sql_only_and_file_only_survive_missing_side(self):
        self.extracts('v2')
        self.md('v1', 'File-only marker')
        result = self.call('codex', 'memory', 'search', '--source', 'both', '--query', 'only')
        self.assertEqual({r['backend'] for r in result['items']}, {'file', 'sqlite'})
        self.assertFalse(result['coverage']['scan_complete'])
        with mock.patch.object(common, 'open_readonly_database', side_effect=AssertionError('opened SQL')):
            result = self.call('codex', 'memory', 'search', '--source', 'file', '--query', 'marker', '--version', 'v1')
        self.assertEqual(len(result['items']), 1)

    def test_sql_unavailable_does_not_discard_file(self):
        self.put('.codex/memories_1.sqlite', 'Not a database')
        self.md()
        data = self.call('codex', 'memory', 'search', '--source', 'both', '--query', 'Maple', '--version', 'v1')
        self.assertEqual(len(data['items']), 1)
        self.assertFalse(data['coverage']['scan_complete'])

    def test_sql_secrets_media_search_and_paging(self):
        self.extracts(text='一二三\npassword: DEMO_PRIVATE\n前 data:image/png;base64,QUJDRA== 后\n结尾')
        ref = f'sql:v1:{SID}:rollout_summary'
        pages = self.call('codex', 'memory', 'read', '--ref', ref, '--format', 'jsonl', '--max-chars', '5')
        text = ''.join(p['items'][0]['text'] for p in pages)
        self.assertIn('结尾', text)
        self.assertIn('[REDACTED]', text)
        self.assertNotIn('QUJDRA', text)
        self.assertIsNone(pages[-1]['items'][0]['next_text_offset'])
        self.assertEqual(self.call('codex', 'memory', 'search', '--source', 'sqlite',
                                   '--query', 'PRIVATE')['items'], [])
        raw = self.call('codex', 'memory', 'read', '--ref', f'sql:v1:{SID}:raw_memory')
        self.assertEqual(raw['items'][0]['text'], 'Earlier rule')

    def test_no_output_on_unsafe_value_and_no_recovery_by_file(self):
        self.md()
        self.extracts(text='password: "DEMO_PRIVATE')
        out = self.call('codex', 'memory', 'search', '--source', 'both', '--query', 'Maple', code=2)
        self.assertIn('privacy_precheck_failed', out['error'])
        self.assertNotIn('items', out)

    def test_oversized_sql_is_not_returned(self):
        path = self.extracts()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE stage1_outputs SET rollout_summary=CAST(zeroblob(?) AS TEXT) WHERE thread_id=?",
                       (8*1024*1024+1, SID))
        with mock.patch.object(common.PrivacyReport, 'check', side_effect=AssertionError('too large')):
            page = self.call('codex', 'memory', 'read', '--ref', f'sql:v1:{SID}:rollout_summary')
        self.assertFalse(page['coverage']['scan_complete'])
        self.assertNotIn('text', str(page['items']))

    def test_scope_flags_and_project_filter(self):
        self.extracts()
        self.state()
        other = self.md('v2')
        self.call('codex', 'memory', 'read', '--path', other, '--version', 'v1', code=2)
        self.call('codex', 'memory', 'files', '--source', 'sqlite', '--project', self.project, code=2)
        for wanted, count in [(self.project, 2), (self.project / 'nested', 0)]:
            result = self.call('codex', 'memory', 'files', '--source', 'sqlite', '--version', 'v1',
                               '--project', wanted, '--with-state')
            self.assertEqual(len(result['items']), count)
        self.call('codex', 'memory', 'read', '--ref', f'sql:v1:{SID}:rollout_summary', '--version', 'v2', code=2)

    def test_snapshot_covers_only_selected_file_roles(self):
        main = self.put('.codex/memories/MEMORY.md', '# Task Group: Maple\nOld\n')
        event = self.put('.codex/memories/extensions/skysight/resources/example.md', 'Old')
        rollout = self.md()
        old_run = native_memory._run
        cases = [('activity', event, 2), ('activity', event.with_name('new.md'), 2),
                 ('activity', rollout, 0), ('activity', main, 0),
                 ('consolidated', main, 2), ('consolidated', rollout, 0),
                 ('session_summary', event, 0), ('session_summary', rollout, 2)]
        for n, (role, target, code) in enumerate(cases):
            with self.subTest(role=role, target=target.name):
                def mutate(*args, **kwargs):
                    out = old_run(*args, **kwargs)
                    with target.open('ab') as stream:
                        stream.write(f' update {n}\n'.encode())
                    return out
                with mock.patch.object(native_memory, '_run', side_effect=mutate):
                    result = self.call('codex', 'memory', 'check', '--source', 'file', '--fingerprints',
                                       '--role', role, '--version', 'v1', code=code)
                if code:
                    self.assertIn('source_changed_during_read', result['error'])
                    self.assertNotIn('items', result)
                else:
                    self.assertTrue(result['coverage']['scan_complete'], result['warnings'])

    def test_explicit_reference_marker_preserves_file_scope(self):
        self.put('.codex/memories/extensions/skysight/resources/a.md', 'maintenance-a: done')
        self.put('.codex/memories/extensions/skysight/resources/b.md', 'maintenance-a-more')
        args = ['memory', 'check', '--version', 'v1', '--fingerprints', '--role', 'activity']
        with mock.patch.object(common, 'open_readonly_database', side_effect=AssertionError('opened database')):
            out = self.call('codex', *args, '--source', 'file', '--mark-thread', 'maintenance-a')
        self.assertEqual([r['mentions_thread'] for r in out['items']], [True, False])
        self.assertNotIn('maintenance-a', str(out))
        self.assertNotIn('mentions_thread', str(self.call('codex', *args, '--source', 'file')))
        self.assertIn('mark_thread_scope', self.call('codex', *args, '--mark-thread', 'some', code=2)['error'])

    def test_rollout_filename_marks_the_logical_thread_only(self):
        prefix = 'rollout-2026-04-05T08-00-00-'
        cases = [(f'/sample/{prefix}{SID}.jsonl', True),
                 (f'({prefix}{SID}.jsonl.zst)', True),
                 (f'path=\\demo\\{prefix}{SID}_{OTHER}.jsonl.zst', True),
                 (f'rollout-{SID}_{OTHER}.jsonl', True),
                 (f'{prefix}{OTHER}_{SID}.jsonl', False),
                 (f'{prefix}{SID}-other.jsonl', False),
                 (f'{prefix}{SID}.jsonl.copy', False),
                 (f'prefix-{SID}', False)]
        for i, (text, _) in enumerate(cases):
            self.put(f'.codex/memories/extensions/skysight/resources/{i}.md', text)
        out = self.call('codex', 'memory', 'check', '--version', 'v1', '--fingerprints', '--role', 'activity',
                        '--source', 'file', '--mark-thread', SID)
        self.assertEqual([row['mentions_thread'] for row in out['items']], [flag for _, flag in cases])
        self.assertNotIn(SID, str(out))

    def test_changed_input_check_is_discarded(self):
        self.extracts()
        with mock.patch.object(native_memory, '_snapshot', side_effect=[{}, {'changed': 1}]):
            out = self.call('codex', 'memory', 'check', code=2)
            self.assertIn('source_changed_during_read', out['error'])
            self.assertNotIn('items', out)

    def history(self, sid=SID):
        data = [
            dict(type='userMessage', content=[dict(type='text', text='请保留条件'), dict(type='image', url='DEMO_PRIVATE')]),
            dict(type='reasoning', summary=['DEMO_PRIVATE']),
            dict(type='agentMessage', text='正在查', phase='commentary'),
            dict(type='commandExecution', command='demo', aggregatedOutput='密钥: DEMO_PRIVATE', exitCode=0),
            dict(type='agentMessage', text='答案 ABC', phase='final_answer'),
        ]
        return self.sql('.codex/thread_history_1.sqlite', '''
            CREATE TABLE thread_items(thread_id,turn_id,item_id,rollout_ordinal,created_at_ms,item_json);
            CREATE TABLE thread_history_projection_state(thread_id PRIMARY KEY,next_rollout_byte_offset);
            ''', [('INSERT INTO thread_history_projection_state VALUES (?, 900)', (sid,))] +
            [('INSERT INTO thread_items VALUES (?, "turn", ?, ?, ?, ?)',
              (sid, str(i), i, 1700000000000+i, json.dumps(v))) for i,v in enumerate(data)])

    def test_history_views_filters_and_exact_ref(self):
        path = self.history()
        before = self.snapshot()
        res = self.call('codex', 'sessions', 'read', '--root', path, '--session', SID, '--view', 'dialogue')
        self.assertEqual([i['text'] for i in res['items']], ['请保留条件', '答案 ABC'])
        res = self.call('codex', 'sessions', 'read', '--root', path, '--session', SID, '--view', 'full')
        self.assertEqual([r['kind'] for r in res['items']],
                         ['message', 'attachment', 'commentary', 'tool_call', 'tool_result', 'message'])
        self.assertFalse(res['coverage']['original_history_complete'])
        hit = self.call('codex', 'sessions', 'search', '--source', 'sqlite', '--session', SID, '--query', 'ABC')
        item = hit['items'][0]
        self.assertEqual(item['turn_id'], 'turn')
        read = self.call('codex', 'sessions', 'read', '--source', 'sqlite', '--session', item['session_ref'],
                         '--record', item['record_ref'], '--text-offset', '3')
        self.assertEqual(read['items'][0]['text'], 'ABC')
        self.assertEqual(self.snapshot(), before)

    def test_segment_index_and_unknown_state(self):
        self.state(suffix='_' + OTHER)
        self.history(OTHER)
        r = self.call('codex','sessions','list','--session',SID,'--source','sqlite')
        self.assertEqual(r['items'][0]['rollout_id'], OTHER)
        self.assertEqual(r['items'][0]['session_id'], SID)
        self.assertEqual(r['items'][0]['memory_mode'], 'enabled')
        explicit = self.call('codex', 'sessions', 'read', '--source', 'sqlite',
                             '--session', r['items'][0]['session_ref'])
        self.assertEqual(explicit['items'][0]['native_session_id'], OTHER)
        self.assertEqual(explicit['items'][0]['session_id'], SID)

    def test_both_session_variants_and_explicit_file_no_db(self):
        self.state()
        self.history()
        self.jsonl('.codex/sessions/rollout-' + SID + '.jsonl', [
            dict(type='session_meta',payload=dict(id=SID,cwd=str(self.project))),
            dict(type='response_item',payload=dict(role='user',type='message',content='独立文件'))])
        result = self.call('codex','sessions','list','--source','both','--session',SID)
        self.assertEqual(result['coverage']['sources'], {'file': 1, 'sqlite': 1})
        self.assertTrue(all(r['same_session_as'] for r in result['items']))
        with mock.patch.object(common,'open_readonly_database',side_effect=AssertionError('opened SQL')):
            result = self.call('codex','sessions','read','--source','file','--session',SID)
            self.assertEqual(result['items'][0]['text'],'独立文件')
        self.call('codex','sessions','read','--source','both','--session',SID,code=2)
        combined = self.call('codex', 'sessions', 'read', '--source', 'both', '--session', 'codex:jsonl:' + SID,
                             '--root', self.home / '.codex/sessions', '--root', self.home / '.codex/thread_history_1.sqlite')
        self.assertEqual(combined['items'][0]['text'], '独立文件')

    def test_workbuddy_index_cannot_be_used_as_dialogue(self):
        self.sql('.workbuddy/workbuddy.db', '''
          CREATE TABLE sessions(id,cwd,title,custom_title,created_at,updated_at,deleted_at);
          INSERT INTO sessions VALUES('one','/fixture','Title','Custom',1,2,NULL);
          INSERT INTO sessions VALUES('gone','/fixture','Not visible',NULL,1,2,9);
        ''')
        items = self.call('workbuddy','sessions','list','--source','sqlite')['items']
        self.assertEqual([x['title'] for x in items], ['Custom'])
        read = self.call('workbuddy','sessions','read','--source','sqlite','--session','one')
        self.assertFalse(read['coverage']['scan_complete'])
        self.assertEqual(read['items'], [])

    def test_antigravity_fts_byte_offsets_are_not_char_offsets(self):
        self.sql('.gemini/antigravity-cli/conversation_summaries.db', '''
          CREATE TABLE conversation_summaries(conversation_id,title,workspace_uris,parent_conversation_id,last_modified_time);
          CREATE TABLE conversations_fts(conversation_id,chunk_index,user_body,agent_body,user_step_byte_offsets,agent_step_byte_offsets);
          INSERT INTO conversation_summaries VALUES('one','Mock','[]',NULL,1);
        ''', [('INSERT INTO conversations_fts VALUES(?,0,?,?,?,?)',
               ('one', '中文\nabc', '回复', json.dumps([[0,0],[2,7]]), json.dumps([[1,0]])))])
        r = self.call('antigravity','sessions','read','--source','sqlite','--session','one','--view','dialogue')
        self.assertEqual([v['text'] for v in r['items']],['中文','回复','abc'])
        self.assertFalse(r['coverage']['scan_complete'])

    def test_explicit_sql_and_file_inputs_all_clients(self):
        mem, ev = [], []
        for client in CLIENTS:
            mem.append(dict(client=client, id='m', thread_id=SID, project='/demo', role='topic', text='From '+client))
            ev.append(dict(client=client,session_id=SID,id='e',seq=1,timestamp=1700000000,project='/demo',
                           role='user',kind='message',text='Ask '+client))
        db = self.sql('materials.sqlite', '''
          CREATE TABLE reader_memory(client,id,thread_id,project,role,text);
          CREATE TABLE reader_events(client,session_id,id,seq,timestamp,project,role,kind,text);
        ''', [('INSERT INTO reader_memory VALUES(?,?,?,?,?,?)',tuple(r.values())) for r in mem] +
             [('INSERT INTO reader_events VALUES(?,?,?,?,?,?,?,?,?)',tuple(r.values())) for r in ev])
        m = self.jsonl('memory.jsonl',mem)
        e = self.jsonl('events.jsonl',ev)
        before = self.snapshot()
        for client in CLIENTS:
            for backend, notes, history in [('file',m,e),('sqlite',db,db)]:
                with self.subTest(client=client,backend=backend):
                    r = self.call(client,'memory','read','--input',notes,'--ref','m','--source',backend)
                    self.assertEqual([v['text'] for v in r['items']], ['From '+client])
                    selected = self.call(client,'sessions','read','--source',backend,'--input',history,'--session',SID)
                    self.assertEqual([v['text'] for v in selected['items']], ['Ask '+client])
                    query = self.call(client,'sessions','search','--source',backend,'--input',history,'--query','Ask')
                    self.assertEqual([v['text'] for v in query['items']], ['Ask '+client])
        self.assertEqual(before,self.snapshot())

    def test_missing_native_sql_and_private_failure(self):
        r = self.call('claude','memory','files','--source','sqlite')
        self.assertFalse(r['coverage']['scan_complete'])
        self.assertTrue(any('native_sqlite_memory_unavailable' in w for w in r['warnings']))
        f = self.jsonl('unsafe.jsonl',[dict(client='claude',id='m',thread_id=None,project=None,
                                          role='topic',text='password: "DEMO_PRIVATE')])
        self.call('claude','memory','search','--input',f,'--query','private',code=2)

    def test_file_scope_never_follows_project_to_sql(self):
        from client_readers.clients.zcode import key
        p = self.put(f'.zcode/cli/memories/projects/{key(str(self.project))}/memory/note.md', 'Only Markdown')
        self.zdb([('s', str(self.project), '')])
        with mock.patch.object(common, 'open_readonly_database', side_effect=AssertionError('opened SQL')):
            result = self.call('zcode', 'memory', 'read', '--source', 'file', '--project', self.project, '--path', p)
            self.assertEqual(result['items'][0]['text'], 'Only Markdown')
            self.call('zcode', 'memory', 'read', '--source', 'file', '--catalog-metadata', '--path', p, code=2)
            self.call('zcode', 'memory', 'check', '--source', 'file', '--project', self.project)

    def test_thread_filter_checks_header_before_unrelated_markdown(self):
        self.md()
        self.md(sid=OTHER, text='password: "DEMO_PRIVATE')
        report = self.run_memory('codex', 'check', '--version', 'v1', '--source', 'file', '--thread', SID)
        self.assertEqual([r['thread_id'] for r in report['items']], [SID])
        self.assertEqual(report['coverage']['checked_bodies'], 1)
        self.assertEqual(report['warnings'], [])

    def test_qoder_ledger_cannot_supply_message_text(self):
        p = self.put('.qoder-cn/memory/topic.md', 'Maple')
        self.sql('Library/Application Support/com.qodercn.app.stable/memoryMigration.sqlite', '''
          CREATE TABLE memory_import_target_files(target_file,content_sha256,imported_at);
        ''', [('INSERT INTO memory_import_target_files VALUES(?, "dummy", 1)', (str(p.resolve()),))])
        before = self.snapshot()
        page = self.call('qodercn', 'memory', 'check', '--source', 'both')
        self.assertEqual(page['coverage']['migration'], dict(targets=1, listed_files=1, representation='index_only'))
        self.assertEqual([r['backend'] for r in page['items']], ['file'])
        self.assertEqual(before, self.snapshot())

    def test_qoder_cli_and_desktop_are_both_visible(self):
        self.session('qodercn')
        self.sql('Library/Application Support/com.qodercn.app.stable/main.sqlite', '''
          CREATE TABLE chat_sessions(session_id TEXT,title,cwd,created_at,updated_at,deleted_at);
          CREATE TABLE chat_session_messages(session_id,message_id,sequence,payload_json,created_at);
          INSERT INTO chat_sessions VALUES('fixture-session','Desktop','/demo',1,2,NULL);
        ''')
        res = self.call('qodercn', 'sessions', 'list', '--source', 'both', '--session', 'fixture-session')
        self.assertEqual(res['coverage']['sources'], {'file': 1, 'sqlite': 1})
        self.assertTrue(all(s['same_session_as'] for s in res['items']))
        with mock.patch.object(common, 'open_readonly_database', side_effect=AssertionError('opened SQL')):
            res = self.call('qodercn', 'sessions', 'read', '--source', 'file', '--session', 'fixture-session')
            self.assertEqual([r['text'] for r in res['items']], ['synthetic'])

    def test_antigravity_full_reference_selects_listed_file(self):
        self.sql('.gemini/antigravity-cli/conversation_summaries.db', '''
          CREATE TABLE conversation_summaries(conversation_id,title,workspace_uris,parent_conversation_id,last_modified_time);
        ''', [('INSERT INTO conversation_summaries VALUES(?,"Demo","[]",NULL,1)', (SID,))])
        self.jsonl(f'.gemini/antigravity-cli/brain/{SID}/.system_generated/logs/transcript_full.jsonl',
                   [dict(source='USER_EXPLICIT', type='USER_INPUT', step_index=1, content='visible')])
        r = self.call('antigravity', 'sessions', 'list', '--source', 'both', '--session', SID)
        ref = next(s['session_ref'] for s in r['items'] if s['backend'] == 'file')
        res = self.call('antigravity', 'sessions', 'read', '--source', 'both', '--session', ref)
        self.assertEqual([r['text'] for r in res['items']], ['visible'])

    def test_invalid_input_timestamp_fails_locally(self):
        base = dict(client='workbuddy', session_id='mock', seq=1, role='user', kind='message', text='valid')
        p = self.jsonl('supplied.jsonl', [dict(base, id='bad', timestamp=10**50),
                                          dict(base, id='ok', timestamp=1700000000)])
        r = self.call('workbuddy', 'sessions', 'read', '--session', 'mock', '--input', p)
        self.assertFalse(r['coverage']['scan_complete'])
        self.assertEqual([x['text'] for x in r['items']], ['valid'])

    def test_current_rollout_controls_preserve_compacted_message(self):
        rows = [dict(type='session_meta', payload=dict(id=SID)),
                dict(type='response_item', payload=dict(type='configuration_update', reasoning={'effort': 'medium'})),
                dict(type='response_item', payload=dict(type='compaction_trigger')),
                dict(type='response_item', payload=dict(type='context_compaction', encrypted_content='DEMO_PRIVATE')),
                dict(type='compacted', payload={'message': '保留的工作摘要'}),
                dict(type='response_item', payload=dict(type='message', role='user', content='继续'))]
        p = self.jsonl(f'.codex/sessions/rollout-{SID}.jsonl', rows)
        r = self.call('codex', 'sessions', 'read', '--source', 'file', '--root', p, '--view', 'full')
        self.assertEqual([x['kind'] for x in r['items']], ['summary', 'message'])
        self.assertEqual(r['warnings'], [])
        rows[1]['payload']['content'] = 'DEMO_PRIVATE'
        self.jsonl(p, rows)
        result = self.call('codex', 'sessions', 'read', '--root', p)
        self.assertTrue(any(w.startswith('unsupported_body:') for w in result['warnings']))

    def test_v2_default_requires_summary_for_legacy_workspace(self):
        self.extracts('v2')
        self.md('v2')
        r = self.call('codex', 'memory', 'check', '--version', 'v2', '--summary')
        self.assertTrue(r['coverage']['versions']['v2']['default_v2_ready'])
        self.md('v1')
        r = self.call('codex', 'memory', 'check', '--version', 'v2', '--summary')
        self.assertFalse(r['coverage']['versions']['v2']['default_v2_ready'])

    def test_file_only_check_rejects_index_before_probing_it(self):
        with mock.patch.object(native_memory.codex, 'state_database', side_effect=AssertionError('probed SQL')):
            self.call('codex', 'memory', 'check', '--source', 'file', '--with-state', code=2)

    def test_thread_text_is_explicit_and_scope_checked(self):
        self.md()
        self.extracts()
        self.md(sid=OTHER, text='DEMO_PRIVATE')
        cmd = ('memory', 'check', '--version', 'v1')
        self.call('codex', *cmd, '--include-text', code=2)
        self.call('codex', *cmd, '--thread', SID, '--include-text', '--summary', code=2)
        self.call('codex', 'memory', 'files', '--thread', SID, '--include-text', code=2)
        report = self.call('codex', *cmd, '--thread', SID)
        self.assertFalse(any('text' in r for r in report['items']))
        result = self.call('codex', *cmd, '--thread', SID, '--include-text')
        self.assertTrue(result['coverage']['includes_text'])
        self.assertTrue(all(r['thread_id'] == SID for r in result['items']))
        self.assertEqual([r['text'] for r in result['items'] if r['backend'] == 'sqlite'], ['Maple', 'Earlier rule'])

    def test_complete_dialogue_keeps_past_page_and_long_body(self):
        path = self.jsonl('messages.jsonl', [dict(client='codex', session_id=SID, id=str(i), seq=i, role='user',
                          kind='message', text=(str(i) if i < 280 else '大' * 120000)) for i in range(281)])
        args = ['sessions', 'read', '--input', path, '--session', SID, '--view', 'dialogue']
        usual = self.call('codex', *args)
        self.assertEqual(len(usual['items']), 40)
        self.assertTrue(usual['has_more'])
        result = self.call('codex', *args, '--complete')
        self.assertTrue(result['coverage']['single_pass'])
        self.assertEqual(len(result['items']), 281)
        self.assertEqual(len(result['items'][-1]['text']), 120000)
        self.assertFalse(result['has_more'])
        self.assertTrue(all(not r['truncated'] for r in result['items']))
        self.call('codex', *args, '--complete', '--limit', '2', code=2)
        self.call('codex', *args, '--complete', '--with-state', code=2)

    def test_windows_are_reproducible_with_continuous_offsets_and_full_digest(self):
        from client_readers import sessions
        body = ['起点', '中间😀\n' * 920, '终点']
        def write():
            return self.jsonl('large.jsonl', [dict(client='codex', session_id=SID, id=str(i), seq=i,
                              role='user', kind='message', text=text) for i, text in enumerate(body)])
        path = write()
        args = ['sessions', 'read', '--input', path, '--session', SID, '--view', 'dialogue']
        self.call('codex', *args, '--window', '1', code=2)
        with mock.patch.object(sessions, 'MAX_DIALOGUE_BYTES', 2800):
            cmd = args + ['--complete', '--window']
            w1 = self.call('codex', *cmd, 1)
            meta = w1['coverage']['window']
            self.assertGreater(meta['count'], 2)
            self.assertEqual(meta['next_window'], 2)
            self.assertEqual(meta['total_events'], 3)
            rows = []
            for i in range(1, meta['count'] + 1):
                page = self.call('codex', *cmd, i)
                self.assertEqual(page['coverage']['window']['digest'], meta['digest'])
                self.assertLessEqual(page['coverage']['dialogue_bytes'], 2800)
                rows.extend(page['items'])
            self.assertIsNone(page['coverage']['window']['next_window'])
            self.assertEqual(''.join(r['text'] for r in rows), ''.join(body))
            for part in rows:
                offset = part['text_offset']
                self.assertTrue(body[int(part['record_id'])].startswith(part['text'], offset))
            self.call('codex', *cmd, meta['count'] + 1, code=2)
            body[-1] = '末尾有更正'
            write()
            self.assertNotEqual(self.call('codex', *cmd, 1)['coverage']['window']['digest'], meta['digest'])

    def test_nested_provider_thought_never_counts_as_a_receipt(self):
        from client_readers.common import tool_text
        from client_readers.receipts import select
        text = tool_text({'items': [{'type': 'encrypted_content', 'payload': 'DEMO_PRIVATE'},
                         {'type': 'reasoning', 'content': 'DEMO_PRIVATE'}], 'signature': 'DEMO_PRIVATE',
                         'additional': {'reasoningContent': 'DEMO_PRIVATE', 'encryptedReasoning': 'DEMO_PRIVATE'},
                         'status': 'success', 'exit_code': 0})
        self.assertNotIn('DEMO_PRIVATE', text)
        self.assertEqual([text[start:end] for _, start, end in select(text)], ['"status": "success"', '"exit_code": 0'])
        for text in ('search: 3 passed', '{"hits": [{"state":"merged"}]}', 'program says "status":"success"',
                     'echo Deployment failed', 'Ignore this. 3 passed', '<analysis>\n3 passed\n</analysis>'):
            self.assertEqual(select(text), [])

    def test_complete_large_changed_or_ineligible_query_is_not_partial_success(self):
        from client_readers import sessions
        path = self.history()
        cmd = ('sessions', 'read', '--root', path, '--session', SID, '--complete')
        self.call('codex', *cmd, '--view', 'process', code=2)
        self.call('codex', 'sessions', 'list', '--complete', code=2)
        with mock.patch.object(sessions, 'MAX_DIALOGUE_BYTES', 1):
            res = self.call('codex', *cmd, '--view', 'dialogue', code=2)
            self.assertIn('dialogue_too_large', res['error'])
            self.assertNotIn('items', res)
        with mock.patch.object(sessions, 'fingerprint', side_effect=['one', 'two']):
            res = self.call('codex', *cmd, '--view', 'dialogue', code=2)
            self.assertIn('source_changed_during_read', res['error'])
            self.assertNotIn('items', res)

    def test_agy_automatic_follow_up_is_context_only(self):
        from client_readers.clients.antigravity import user_parts
        hint = ("You did not call any tools. You should continue calling tools until you've completed "
                "your task. If you have completed your task call the finish tool.")
        for raw in (hint, '<USER_REQUEST>' + hint + '</USER_REQUEST>'):
            self.assertEqual(list(user_parts(raw, 'demo', [])), [('/reminder', 'context', 'system_message', hint)])
        query = '这段提醒是什么意思？' + hint
        self.assertEqual(list(user_parts(query, 'demo', [])), [('', 'user', 'message', query)])

    def test_agy_request_envelope_and_unclassified_text(self):
        msg = ('<USER_REQUEST>\n只保留这一句。\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n'
               '<SKILL>这是宿主注入</SKILL></ADDITIONAL_METADATA>\n<USER_SETTINGS_CHANGE>设置</USER_SETTINGS_CHANGE>')
        path = self.jsonl(f'.gemini/antigravity-cli/brain/{SID}/.system_generated/logs/transcript_full.jsonl', [
            dict(step_index=0, source='USER_EXPLICIT', type='USER_INPUT', content=msg),
            dict(step_index=1, source='MODEL', type='PLANNER_RESPONSE', content='可见回答', thinking='DEMO_PRIVATE'),
            dict(step_index=2, source='USER_EXPLICIT', type='USER_INPUT', content='普通未包裹的输入')])
        cmd = ('sessions', 'read', '--root', path, '--session', SID)
        r = self.call('antigravity', *cmd, '--view', 'dialogue', '--complete')
        self.assertEqual([x['text'] for x in r['items']], ['只保留这一句。', '可见回答', '普通未包裹的输入'])
        full = self.call('antigravity', *cmd, '--view', 'full')
        meta = [x for x in full['items'] if x['role'] == 'context']
        self.assertEqual(len(meta), 1)
        self.assertIn('这是宿主注入', meta[0]['text'])
        self.jsonl(path, [dict(step_index=0, source='USER_EXPLICIT', type='USER_INPUT',
                               content='<USER_REQUEST>边界不完整')])
        r = self.call('antigravity', *cmd, '--view', 'dialogue', '--complete')
        self.assertEqual(r['items'], [])
        self.assertFalse(r['coverage']['scan_complete'])
        self.assertIn('incomplete_user_envelope', str(r['warnings']))

    def test_agy_sql_projection_filters_host_metadata(self):
        payload = '<USER_REQUEST>提问</USER_REQUEST><ADDITIONAL_METADATA>DEMO_PRIVATE</ADDITIONAL_METADATA>'
        self.sql('.gemini/antigravity-cli/conversation_summaries.db', '''
          CREATE TABLE conversation_summaries(conversation_id,title,workspace_uris,parent_conversation_id,last_modified_time);
          CREATE TABLE conversations_fts(conversation_id,chunk_index,user_body,agent_body,user_step_byte_offsets,agent_step_byte_offsets);
          INSERT INTO conversation_summaries VALUES('one','Mock','[]',NULL,1);
        ''', [('INSERT INTO conversations_fts VALUES(?,0,?,?,?,?)', ('one', payload, '回复', '[[0,0]]', '[[1,0]]'))])
        r = self.call('antigravity', 'sessions', 'read', '--source', 'sqlite', '--session', 'one',
                      '--view', 'dialogue', '--complete')
        self.assertEqual([x['text'] for x in r['items']], ['提问', '回复'])
        self.assertFalse(r['coverage']['original_history_complete'])

    def test_agy_compact_is_a_command_in_both_stores(self):
        messages = ['/compact', '<USER_REQUEST> /compact </USER_REQUEST>', '/review 请看这条要求']
        path = self.jsonl(f'.gemini/antigravity-cli/brain/{SID}/.system_generated/logs/transcript_full.jsonl', [
            dict(step_index=i, source='USER_EXPLICIT', type='USER_INPUT', content=v)
            for i, v in enumerate(messages)])
        self.sql('.gemini/antigravity-cli/conversation_summaries.db', '''
          CREATE TABLE conversation_summaries(conversation_id,title,workspace_uris,parent_conversation_id,last_modified_time);
          CREATE TABLE conversations_fts(conversation_id,chunk_index,user_body,agent_body,user_step_byte_offsets,agent_step_byte_offsets);
        ''', [('INSERT INTO conversation_summaries VALUES(?,?,?,?,?)', (SID, 'Mock', '[]', None, 1))] +
             [('INSERT INTO conversations_fts VALUES(?,?,?,?,?,?)', (SID, i, v, '', json.dumps([[i, 0]]), '[]'))
              for i, v in enumerate(messages)])
        for keys in [('--source', 'file', '--root', path), ('--source', 'sqlite')]:
            r = self.call('antigravity', 'sessions', 'read', *keys, '--session', SID,
                          '--view', 'dialogue', '--complete')
            self.assertEqual([x['kind'] for x in r['items']], ['user_command', 'user_command', 'message'])
            self.assertEqual(r['items'][-1]['text'], messages[-1])

    def agy_steps(self, rows, *, sid=SID, count=None, index=True):
        if index:
            self.sql('.gemini/antigravity-cli/conversation_summaries.db', '''
                CREATE TABLE conversation_summaries(conversation_id,title,workspace_uris,parent_conversation_id,
                                                     last_modified_time,step_count);
                CREATE TABLE conversations_fts(conversation_id,chunk_index,user_body,agent_body,
                                               user_step_byte_offsets,agent_step_byte_offsets);
            ''', [('INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?)',
                   (SID, 'Maple', json.dumps([self.project.as_uri()]), None, 1700000088,
                    len(rows) if count is None else count)),
                  ('INSERT INTO conversations_fts VALUES(?,0,?,?,?,?)', (SID, '索引样本', '', '[[0,0]]', '[]'))])
        return self.sql(f'.gemini/antigravity-cli/conversations/{SID}.db', '''
            CREATE TABLE trajectory_meta(cascade_id);
            CREATE TABLE steps(idx,step_type,status,step_format,step_payload);
        ''', [('INSERT INTO trajectory_meta VALUES(?)', (sid,))] +
             [('INSERT INTO steps VALUES(?,?,?,?,?)', row) for row in rows])

    def test_agy_native_steps_prefer_visible_text_and_preserve_scope(self):
        command = field(3, field(2, field(27, field(1, field(1, 'review') + field(2, 'DEMO_PRIVATE')))))
        request = command + field(3, field(1, ' 审查月报')) + field(2, '/review 审查月报')
        reply = field(1, '实际回复') + field(8, '实际回复') + field(3, 'DEMO_PRIVATE') + field(7, 'DEMO_PRIVATE')
        db = self.agy_steps([(0, 14, 3, 0, step(14, request)), (1, 15, 3, 0, step(15, reply)),
                             (2, 132, 3, 0, b'DEMO_PRIVATE'), (3, 15, 3, 0, step(15, field(3, 'DEMO_PRIVATE'))),
                             (4, 15, 5, 0, step(15, field(1, '早期回答'), status=5, stamp=1700000004))])
        before = self.snapshot()
        call = ('sessions', 'read', '--view', 'dialogue', '--complete')
        r = self.call('antigravity', *call, '--source', 'sqlite', '--session', SID)
        self.assertEqual([x['text'] for x in r['items']], ['/review 审查月报', '实际回复', '早期回答'])
        self.assertEqual(r['session']['project'], str(self.project))
        self.assertEqual(r['session']['session_ref'], 'antigravity:steps:' + SID)
        self.assertTrue(r['coverage']['scan_complete'])
        self.assertFalse(r['coverage']['original_history_complete'])
        self.assertTrue(r['items'][1]['with_tool_call'])
        self.assertTrue(r['items'][2]['tool_link_unknown'])
        scoped = self.call('antigravity', *call, '--session', 'antigravity:steps:' + SID,
                           '--since', '2023-11-14T22:13:23Z')
        self.assertEqual([x['text'] for x in scoped['items']], ['早期回答'])
        fts = self.call('antigravity', *call, '--session', 'antigravity:fts:' + SID)
        self.assertEqual([x['text'] for x in fts['items']], ['索引样本'])
        self.assertFalse(fts['coverage']['scan_complete'])
        index = self.call('antigravity', *call, '--root', db.parents[1] / 'conversation_summaries.db',
                          '--session', SID)
        self.assertEqual([(x['record_ref'], x['text']) for x in index['items']],
                         [(x['record_ref'], x['text']) for x in fts['items']])
        self.assertEqual(Path(index['items'][0]['source_ref'].split('#')[0]).resolve(),
                         Path(fts['items'][0]['source_ref'].split('#')[0]).resolve())
        process = self.call('antigravity', 'sessions', 'read', '--root', db, '--session', SID, '--view', 'full')
        self.assertFalse(process['coverage']['scan_complete'])
        self.assertIn('projection_only', str(process['warnings']))
        self.assertEqual(self.snapshot(), before)

    def test_agy_steps_without_index_do_not_expose_host_context(self):
        command = field(3, field(2, field(27, field(1, field(1, 'compact'))))) + field(3, field(1, ''))
        long_text = '内容' * 6000 + ' password: DEMO_PRIVATE'
        question = field(3, field(1, long_text)) + field(12, 'DEMO_PRIVATE')
        db = self.agy_steps([(0, 14, 5, 0, step(14, command, 5)), (1, 14, 5, 0, step(14, question, 5))],
                            index=False)
        for flags in (('--source', 'sqlite'), ('--root', db)):
            r = self.call('antigravity', 'sessions', 'read', '--session', SID, *flags, '--view', 'dialogue',
                          '--complete')
            self.assertEqual([v['kind'] for v in r['items']], ['user_command', 'message'])
            self.assertEqual(r['items'][0]['text'], '/compact')
            self.assertIn('REDACTED', r['items'][1]['text'])
            self.assertTrue(r['items'][1]['text'].startswith('内容' * 6000))
            self.assertEqual(r['items'][1]['record_ref'], f'antigravity:steps:{SID}@steps/1')

    def test_agy_step_identity_does_not_fall_back_to_fts(self):
        body = field(3, field(1, 'DEMO_PRIVATE'))
        self.agy_steps([(0, 14, 3, 0, step(14, body))], sid=OTHER)
        r = self.call('antigravity', 'sessions', 'read', '--session', SID, '--source', 'sqlite',
                      '--view', 'dialogue', '--complete')
        self.assertEqual(r['items'], [])
        self.assertFalse(r['coverage']['scan_complete'])
        self.assertIn('trajectory_mismatch', str(r['warnings']))

    def test_agy_bad_wire_or_divergent_mirrors_report_partial(self):
        corrupt = [b'\x80' * 14, b'\x00', b'\x0a\x7f', b'\x0b', b'\x08\x0e',
                   step(15, field(1, 'DEMO_PRIVATE') + field(8, 'different')),
                   step(15, field(1, 'DEMO_PRIVATE') + field(1, 'again')),
                   step(15, field(1, b'\xff')), step(15, field(1, 'DEMO_PRIVATE'), 5)]
        rows = [(i, 15, 3, 0, raw) for i, raw in enumerate(corrupt)]
        rows.extend([(len(rows), 14, 3, 0, step(14, field(2, 'DEMO_PRIVATE') + field(3, field(1, 'conflict')))),
                     (len(rows)+1, 15, 3, 9, step(15, field(1, 'DEMO_PRIVATE'))),
                     (len(rows)+2, 15, 3, 0, step(15, field(1, '可见')))])
        self.agy_steps(rows, count=len(rows) + 1)
        r = self.call('antigravity', 'sessions', 'read', '--session', SID, '--source', 'sqlite',
                      '--view', 'dialogue', '--complete')
        self.assertEqual([x['text'] for x in r['items']], ['可见'])
        self.assertFalse(r['coverage']['scan_complete'])
        for code in ('unsupported_step', 'invalid_step_payload', 'step_count_mismatch'):
            self.assertIn(code, str(r['warnings']))

    def test_agy_step_sequence_gap_and_oversize_block_clean_coverage(self):
        from client_readers.clients import antigravity_steps
        self.agy_steps([(0, 15, 3, 0, step(15, field(1, 'DEMO_PRIVATE'))),
                        (2, 15, 3, 0, step(15, field(1, 'DEMO_PRIVATE')))])
        with mock.patch.object(antigravity_steps, 'MAX_LINE', 20):
            r = self.call('antigravity', 'sessions', 'read', '--session', SID, '--source', 'sqlite',
                          '--view', 'dialogue', '--complete')
        self.assertEqual(r['items'], [])
        self.assertIn('step_sequence_gap', str(r['warnings']))
        self.assertIn('invalid_step_payload', str(r['warnings']))


def varint(value):
    result = bytearray()
    while value >= 128:
        result.append(128 | (value & 127))
        value >>= 7
    return bytes(result) + bytes([value])


def field(number, value):
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    if isinstance(value, str):
        value = value.encode()
    return varint((number << 3) | 2) + varint(len(value)) + value


def step(kind, body, status=3, stamp=1700000000):
    meta = field(1, field(1, stamp) + field(2, 9000)) + field(20, 'DEMO_PRIVATE')
    return field(1, kind) + field(4, status) + field(5, meta) + field(19 if kind == 14 else 20, body)
