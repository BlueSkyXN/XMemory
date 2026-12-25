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
    def test_only_fixed_event_keys_reuse_privacy_checks(self):
        fields = dict(common._EVENT_FIELDS)
        for key, verdict in fields.items():
            self.assertEqual(verdict, common._field_check(key))
        obj = {'role': 'user', 'session_id': '口令是 DEMO_SECRET', 'api_key': 'DEMO_SECRET',
               '密码=DEMO_SECRET': {'project': '密码=DEMO_SECRET'}, 'custom': '普通文字'}
        with mock.patch.object(common, '_field_check', wraps=common._field_check) as check:
            results = [common.scrub(obj, tool=True) for _ in range(3)]
        self.assertNotIn('DEMO_SECRET', str(results))
        self.assertEqual(results[0]['api_key'], '[REDACTED]')
        self.assertEqual(results[0]['custom'], '普通文字')
        self.assertEqual([call.args[0] for call in check.call_args_list],
                         ['api_key', '密码=DEMO_SECRET', 'custom'] * 3)
        self.assertEqual(fields, common._EVENT_FIELDS)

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

    def test_embedded_tool_json_and_inline_media(self):
        inner = dict(source=dict(type='base64', data='SYNTHETIC_IMAGE'), text='说明',
                     password=['SYNTHETIC_PASSWORD'])
        result = json.loads(common.tool_text(dict(content=json.dumps(inner))))
        self.assertEqual(json.loads(result['content']), dict(source=common.MEDIA_PLACEHOLDER,
                         text='说明', password='[REDACTED]'))
        self.assertEqual(common.tool_text(json.dumps(json.dumps(inner))), result['content'])
        self.assertEqual(common.tool_text('data:image/png;base64,QUJD. End'), common.MEDIA_PLACEHOLDER + '. End')
        self.assertEqual(common.tool_text('图 data:image/png;base64,QUJD，结束'),
                         '图 ' + common.MEDIA_PLACEHOLDER + '，结束')

    def test_provider_credentials_in_mixed_text_and_embedded_json(self):
        for key in ('experimental_bearer_token', 'bearerToken', 'EXAMPLE_API_KEY',
                    'EXAMPLE_AUTH_TOKEN', 'example_api_key', 'app_secret', 'session_cookie'):
            value = key + ' = "DEMO_FICTIONAL"'
            with self.subTest(key=key):
                self.assertNotIn('DEMO_', common.redact('配置' + value + '，正文保留'))
                self.assertNotIn('DEMO_', common.tool_text({key: ['DEMO_FICTIONAL']}))
                self.assertNotIn('DEMO_', common.tool_text({'text': json.dumps({key: 'DEMO_FICTIONAL'})}))
        for value in ('max_output_tokens = 256', 'document_token: fake-reference', 'secret agent',
                      'Keep user decisions and secret handling separate.'):
            self.assertEqual(common.redact(value), value)

    def test_spoken_credentials_and_connection_urls(self):
        for label in ('数据库密码 ', '密码', '登录口令为 ', '私钥是', '服务密钥是 ', 'API key is ',
                      'AccessToken 为', '应用key是 ', '服务token为', 'password ', 'passwd='):
            with self.subTest(label=label):
                secret = label + 'DEMO_FICTIONAL7，后续不变。'
                self.assertNotIn('DEMO_', common.redact(secret))
                self.assertIn('后续不变。', common.redact(secret))
                self.assertNotIn('DEMO_', common.tool_text({'data': secret}))
        self.assertEqual(common.redact('测试密码策略，密钥轮换后要复查。'), '测试密码策略，密钥轮换后要复查。')
        self.assertEqual(common.redact('输入密码“DEMO_ONE DEMO_TWO”，结束'), '输入密码“[REDACTED]”，结束')
        self.assertEqual(common.redact('postgresql://demo:DEMO_FAKE@example.invalid/a'),
                         'postgresql://[REDACTED]@example.invalid/a')
        self.assertEqual(common.redact('https://example.invalid/a'), 'https://example.invalid/a')

    def test_explanations_and_tool_output_are_not_media(self):
        plain = ('示例 data:image/png;base64,... 或 data:audio/ogg;base64,…\n'
                 'docs: data:image/png;base64,\n'
                 'fixture.py:18: {"type": "input_image"}\n'
                 '图标使用 data:image/ 前缀')
        self.assertEqual(common.redact(plain), plain)
        self.assertEqual(common.tool_text(plain), plain)
        self.assertEqual(json.loads(common.tool_text({'text': plain}))['text'], plain)
        self.assertEqual(common.tool_text(plain + '\nclient_secret: DEMO_TAIL'), plain + '\nclient_secret: [REDACTED]')
        self.assertEqual(common.tool_text('QWJj' * 1000), 'QWJj' * 1000)
        self.assertEqual(common.redact('修改密码：进入设置页后点击安全，按提示操作'),
                         '修改密码：进入设置页后点击安全，按提示操作')

    def test_secret_fields_yaml_and_resource_ids(self):
        for key in ('秘钥', '私钥', 'secret', 'client_secret', 'clientSecret', 'client-secret', 'private_key'):
            with self.subTest(key=key):
                self.assertNotIn('DEMO_', common.redact(key + ': DEMO_ONE'))
                self.assertEqual(json.loads(common.tool_text({key: [{'text': 'DEMO_ONE'}, 'DEMO_TWO']})),
                                 {key: '[REDACTED]'})
        self.assertEqual(common.redact('token: document-demo'), 'token: document-demo')
        self.assertEqual(json.loads(common.tool_text({'token': 'document-demo', 'access_token': 'DEMO_ONE'})),
                         {'token': 'document-demo', 'access_token': '[REDACTED]'})
        for marker in ('', '|', '>', '|-', '>+ # 合成值', '|2-', 'DEMO_FIRST'):
            text = ('说明\r\n  client_secret: ' + marker + '\r\n    DEMO_HEAD\r\n\r\n'
                    '    DEMO_TAIL\r\n  id: safe\r\n后文')
            with self.subTest(marker=marker):
                clean = common.redact(text)
                self.assertNotIn('DEMO_', clean)
                self.assertIn('id: safe', clean)
                self.assertIn('后文', clean)
        self.assertNotIn('DEMO_', common.redact('密钥:\n- DEMO_ONE\n- DEMO_TWO\nnext: safe'))
        self.assertNotIn('DEMO_', common.redact('password:\nDEMO_UNINDENTED\nnext: safe'))
        self.assertNotIn('DEMO_', common.redact('secret:\n  a: DEMO_ONE\n  b: DEMO_TWO'))
        self.assertIn('next: safe', common.redact('password:\nnext: safe'))
        self.assertNotIn('DEMO_', common.tool_text({'content': json.dumps({'client_secret': 'DEMO_ONE'})}))

    def test_folded_media_never_reaches_body_search_or_expansion(self):
        tail = 'YWJj' * 500
        for ending in ('，后文', '。后文', '：后文', '" 后文', "' 后文", ') 后文', '”后文'):
            raw = '前文 data:image/png;base64,QUJD\r\n  QUJD\n' + tail + ending
            with self.subTest(ending=ending):
                self.assertNotIn(tail, common.redact(raw))
                self.assertIn('后文', common.tool_text(raw))
        for raw in ('data:audio/wav;base64,\n' + tail, 'data:image/png;base64,QUJD\nRA==',
                    'data:image/png;base64,QUJD!BAD' + tail):
            self.assertEqual(common.redact(raw), common.MEDIA_PLACEHOLDER)
        raw = '前文 data:image/png;base64,QUJD\n' + tail + '，后文'
        source = self.codex_session('folded', extra=[
            dict(type='response_item', payload=dict(type='message', role='user', content=raw)),
            dict(type='response_item', payload=dict(type='function_call_output', call_id='c', output=raw))])
        for view, count in [('full', 2), ('dialogue', 1)]:
            flags = ['--root', source, '--view', view]
            result = self.query('codex', 'read', *flags)
            self.assertEqual(len(result['items']), count)
            self.assertEqual(result['coverage']['privacy']['isolated'], count)
            self.assertFalse(result['coverage']['scan_complete'])
            self.assertTrue(all('privacy_isolated:' in w and 'event:' in w for w in result['warnings']))
            for item in result['items']:
                self.assertEqual(item['text'], '前文 [媒体已省略]，后文')
                page = self.query('codex', 'read', *flags, '--record', item['record_ref'], '--text-offset', 3)
                self.assertEqual(page['items'][0]['text'], item['text'][3:])
            for term, hits in [('YWJj', 0), ('后文', count)]:
                found = self.query('codex', 'search', *flags, '--query', term)
                self.assertEqual(len(found['items']), hits)
                self.assertNotIn('YWJj', json.dumps(found))
                self.assertEqual(found['coverage']['content_status'], 'partial')

    def test_bounded_bad_record_retains_adjacent_records_and_safe_receipt(self):
        bad = 'prefix {"type":"input_audio","data":"DEMO_CLIP'
        source = self.codex_session('damaged', extra=[
            dict(type='response_item', payload=dict(type='message', role='user', content=text))
            for text in ('第一条', bad, '第三条 secret: DEMO_VALUE')])
        for view in ('full', 'dialogue'):
            flags = ['--root', source, '--view', view]
            first = self.query('codex', 'read', *flags, '--limit', 1)
            second = self.query('codex', 'read', *flags, '--offset', first['next_offset'])
            self.assertEqual([e['text'] for e in first['items'] + second['items']],
                             ['第一条', '第三条 secret: [REDACTED]'])
            self.assertEqual(second['coverage']['privacy']['skipped'], 1)
            self.assertEqual(second['coverage']['privacy']['redacted'], 1)
            self.assertFalse(second['coverage']['scan_complete'])
            self.assertIn('privacy_skipped:', second['warnings'][0])
            self.assertNotIn('damaged', str(second['warnings']))
            for term, hits in [('DEMO_', 0), ('第三条', 1)]:
                result = self.query('codex', 'search', *flags, '--query', term)
                self.assertEqual(len(result['items']), hits)
                self.assertEqual(result['coverage']['privacy']['skipped'], 1)
                self.assertNotIn('DEMO_', json.dumps(result))

    def test_memory_isolation_batch_metadata_and_no_match(self):
        bad = self.put('.codex/memories/MEMORY.md', '# prefix\n{"type":"image","data":"DEMO_CLIP')
        good = self.put('.codex/memories/memory_summary.md',
                        '---\nclient_secret: |-\n  DEMO_HEAD\n  DEMO_TAIL\n---\n'
                        '# 正文\n示例 data:image/png;base64,...\n'
                        'data:audio/wav;base64,QUJD\nYWJj，后文\n# 结尾\n保留')
        for flags in ([], ['--catalog-metadata']):
            result = self.run_memory('codex', 'read', '--path', bad, good, '--outline', *flags)
            self.assertNotIn('text', result['items'][0])
            self.assertIn('保留', result['items'][1]['text'])
            self.assertEqual(result['coverage']['privacy'], dict(skipped=1, isolated=1, media=1, redacted=1))
            self.assertTrue(any('privacy_skipped: file:1' in w for w in result['warnings']))
            pages = list(self.run_memory('codex', 'read', '--path', good, '--format', 'jsonl',
                                         '--max-chars', 5, *flags))
            self.assertEqual(''.join(p['items'][0]['text'] for p in pages), result['items'][1]['text'])
            self.assertTrue(all(not p['coverage']['scan_complete'] for p in pages))
            for term, hits in [('DEMO_', 0), ('YWJj', 0), ('保留', 1)]:
                found = self.run_memory('codex', 'search', '--query', term, *flags)
                self.assertEqual(len(found['items']), hits)
                self.assertFalse(found['coverage']['scan_complete'])
                self.assertEqual(found['coverage']['privacy']['skipped'], 1)
                self.assertNotIn('DEMO_', json.dumps([result, pages, found]))
            self.assertEqual(self.run_memory('codex', 'read', '--path', good, '--section', 1,
                                             *flags)['items'][0]['text'], '# 结尾\n保留')

    def test_expanding_a_safe_record_does_not_render_unrelated_later_values(self):
        source = self.codex_session('expand', extra=[
            dict(type='response_item', payload=dict(type='message', role='user', content=t))
            for t in ('安全正文可续读', '第二条', 'password: "DEMO_OPEN', '后续条目')])
        opts = ['--root', source, '--view', 'full']
        first = self.query('codex', 'read', *opts, '--limit', 1, '--max-chars', 2)
        item = first['items'][0]
        more = self.query('codex', 'read', *opts, '--record', item['record_ref'],
                          '--snapshot', first['snapshot'][item['session_ref']],
                          '--text-offset', item['next_text_offset'])
        self.assertEqual(item['text'] + more['items'][0]['text'], '安全正文可续读')
        with self.assertRaises(common.PreflightError):
            self.query('codex', 'read', *opts, '--offset', 3)
        with self.assertRaises(common.PreflightError):
            self.query('codex', 'search', *opts, '--query', '后续条目')

    def test_unsafe_or_internal_failure_never_becomes_a_gap(self):
        block = 'password: "DEMO_HEAD\nDEMO_TAIL'
        source = self.codex_session('fatal', extra=[
            dict(type='response_item', payload=dict(type='message', role='user', content=text))
            for text in (block, 'DEMO_NEXT')])
        for cmd in (['read'], ['search', '--query', 'DEMO_NEXT']):
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = cli.main('codex', ['sessions', *cmd, '--root', str(source), '--view', 'full'])
            self.assertEqual(rc, 2)
            self.assertFalse(json.loads(out.getvalue())['coverage']['scan_complete'])
            self.assertNotIn('DEMO_', out.getvalue() + err.getvalue())
            self.assertIn('privacy_precheck_failed', out.getvalue())


    def test_plain_tool_mixes_examples_and_independent_business_objects(self):
        business = json.dumps({'data': 'QWJj' * 500})
        sample = 'rg:1: {"type": "input_image"}\nrg:2: ' + business
        self.assertEqual(common.tool_text(sample), sample)
        real = 'rg:1: {"type": "input_image", "data":"DEMO_MEDIA"}\nrg:2: ' + business
        self.assertEqual(common.tool_text(real), 'rg:1: [媒体已省略]\nrg:2: ' + business)
        self.assertNotIn('DEMO_', common.tool_text({'type': 'base64', 'data': 'DEMO_MEDIA'}))
        for suffix in ('password=DEMO_VALUE', 'client_secret: DEMO_VALUE', 'Bearer DEMO_VALUE'):
            self.assertNotIn('DEMO_', common.redact('data:image/png;base64,QUJD\n' + suffix))
        for header in ('|- # header, more', '> # header; more', '# optional note'):
            value = 'secret: ' + header + '\n  DEMO_HEAD\n  DEMO_TAIL\npublic: ok'
            self.assertEqual(common.redact(value), 'secret: [REDACTED]\npublic: ok')
        with self.assertRaises(common.PreflightError):
            common.redact('private_key: |\nDEMO_HEAD\nDEMO_TAIL')

    def test_embedded_sensitive_containers_and_fragment_boundaries(self):
        text = "私钥: {'one': ['DEMO_}',\n  'DEMO_TWO']}\n结尾"
        self.assertEqual(common.redact(text), '私钥: [REDACTED]\n结尾')
        quoted = 'client_secret:\n  "DEMO_START\nDEMO_END"\n下一行'
        self.assertEqual(common.redact(quoted), 'client_secret:"[REDACTED]"\n下一行')
        for malformed in ('secret: {"key": "DEMO_VALUE"', 'private_key: [DEMO_ONE, DEMO_TWO}',
                          'password:\n    "DEMO_START\nDEMO_END'):
            with self.assertRaises(common.PreflightError):
                common.redact(malformed)
        sample = '文本 "type": "input_image"\n"image_url": "data:image/png;base64,..." 结尾'
        self.assertEqual(common.tool_text(sample), sample)
        payload = sample.replace('...', 'QUJDRA==')
        self.assertEqual(common.tool_text(payload), '文本 "type": "input_image"\n"image_url": "[媒体已省略]" 结尾')
        fragment = '文本 "type": "input_image", "data": {"nested":"DEMO_MEDIA"} 结尾'
        note = self.put('.codex/memories/MEMORY.md', fragment)
        read = self.run_memory('codex', 'read', '--path', note)
        self.assertIn('结尾', read['items'][0]['text'])
        self.assertNotIn('DEMO_MEDIA', json.dumps(read))
        self.assertFalse(read['coverage']['scan_complete'])
        self.assertEqual(read['coverage']['privacy']['isolated'], 1)
        self.assertEqual(read['coverage']['privacy']['skipped'], 0)

    def test_escaped_folded_media_and_independent_search_results(self):
        for join in ('\\n', '\\r\\n', '\r\n', '\n'):
            sample = '前文 data:image/png;base64,QUJD' + join + 'YWJj' * 500 + '”后文'
            for raw in (sample, {'text': sample}, json.dumps(sample)):
                with self.subTest(join=repr(join), kind=type(raw).__name__):
                    clean = common.tool_text(raw)
                    self.assertIn('后文', clean)
                    self.assertNotIn('YWJj', clean)
        business = json.dumps({'data': 'QUJD' * 512})
        mixed = 'fixture.py:17: "type": "input_image"\n' + business
        self.assertEqual(common.tool_text(mixed), mixed)
        self.assertNotIn('DEMO_', common.redact('修改密码：进入设置页DEMO_OTHER'))

    def test_file_without_isolation_boundary_stops_search_and_batch(self):
        source = self.put('.codex/memories/MEMORY.md', 'password: "DEMO_UNFINISHED')
        later = self.put('.codex/memories/memory_summary.md', 'DEMO_NEXT')
        with mock.patch.object(Path, 'home', return_value=self.home), \
                mock.patch.object(memory, 'read_file_bytes', wraps=memory.read_file_bytes) as reader, \
                redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            code = cli.main('codex', ['memory', 'read', '--path', str(source), str(later)])
        self.assertEqual(code, 2)
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(json.loads(out.getvalue())['warnings'], ['privacy_precheck_failed: file:1'])
        self.assertNotIn('DEMO_', out.getvalue() + err.getvalue())
        with self.assertRaises(common.PreflightError):
            self.run_memory('codex', 'search', '--query', 'DEMO_NEXT')

    def test_multiline_private_key_envelope(self):
        header = '-----BEGIN ' + 'PRIVATE KEY-----'
        footer = '-----END ' + 'PRIVATE KEY-----'
        sample = '私钥: ' + header + '\nDEMO_HEAD\nDEMO_TAIL\n' + footer + '\n后文'
        self.assertEqual(common.redact(sample), '私钥: [REDACTED]\n后文')
        with self.assertRaises(common.PreflightError):
            common.redact(sample.split(footer)[0])

    def test_receipts_do_not_count_examples_or_duplicate_pages(self):
        note = self.put('.codex/memories/MEMORY.md', '[REDACTED] [媒体已省略]\n'
                        'client_secret: DEMO_FIRST\nsecret: DEMO_SECOND\n'
                        '图 data:image/png;base64,QUJDRA== 文\n')
        pages = list(self.run_memory('codex', 'read', '--path', note, '--format', 'jsonl', '--max-chars', 4))
        self.assertGreater(len(pages), 3)
        for page in pages:
            self.assertEqual(page['coverage']['privacy'], dict(redacted=2, media=1, isolated=0, skipped=0))
            self.assertTrue(page['coverage']['scan_complete'])
        self.assertNotIn('DEMO_', ''.join(p['items'][0]['text'] for p in pages))

    def test_preflight_internal_error_stops_tool_processing_without_echo(self):
        source = self.codex_session('synthetic', extra=[
            dict(type='response_item', payload=dict(type='function_call_output', call_id=str(i), output='DEMO'))
            for i in range(2)])
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err), \
                mock.patch.object(sessions, 'tool_text', side_effect=RuntimeError('SYNTHETIC_ONLY')) as sanitize:
            rc = cli.main('codex', ['sessions', 'read', '--root', str(source), '--view', 'full'])
        self.assertEqual(sanitize.call_count, 1)
        self.assertEqual(rc, 2)
        self.assertNotIn('SYNTHETIC_', out.getvalue() + err.getvalue())
        reply = json.loads(out.getvalue())
        self.assertFalse(reply['coverage']['scan_complete'])
        self.assertEqual(reply['warnings'], ['privacy_precheck_failed: source:1/event:1'])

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
