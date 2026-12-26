"""通过正式 CLI 与隔离 home 核对原生记忆复用、正文提取和两条候选路径。"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
XM = ROOT / 'plugins/xmemory/skills/xmemory/scripts/xmemory.py'
CR = ROOT / 'plugins/client-readers/skills'
CLIENTS = ('codex', 'claude', 'zcode', 'qodercn', 'workbuddy', 'antigravity')
THREAD = '00000000-0000-4000-8000-000000000013'


# 单次命令边界的替身。所有输入均为合成材料，无网络、模型或凭据依赖。
PROVIDER = r"""
from pathlib import Path
import json, sys, time
log, mode = sys.argv[1:]
raw = sys.stdin.buffer.read()
with Path(log).open('ab') as stream:
    stream.write(raw + b'\n')
task = json.loads(raw)
msg = task['messages'][0]
item = dict(ref=msg['ref'], quote=msg['text'][:100], kind='requirement' if msg['role']=='user' else 'report')
answer = dict(basis=task['answer_template']['basis'], items=[item])
if mode == 'fail' or (mode == 'second' and msg['ref'] != 'm1'):
    print('DEMO_PRIVATE', file=sys.stderr)
    print('DEMO_PRIVATE')
    sys.exit(7)
if mode == 'timeout':
    time.sleep(20)
if mode == 'invalid':
    print('DEMO_PRIVATE')
    sys.exit(0)
if mode == 'bad_quote':
    item['quote'] = 'DEMO_PRIVATE'
if mode == 'empty':
    answer['items'] = []
if mode == 'unknown':
    item['ref'] = 'invented'
if mode == 'swapped':
    item['kind'] = 'report'
if mode == 'extra':
    item['secret'] = 'DEMO_PRIVATE'
if mode == 'huge':
    print('X'*300000)
    sys.exit(0)
print(json.dumps(answer))
"""


def snapshot(root):
    return {p.relative_to(root).as_posix(): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in root.rglob('*') if p.is_file()}


class PipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / '独立 home'
        runpy.run_path(str(ROOT / 'evals/v1.11.0/make_fixture.py'))['build'](self.home)
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        CODEX_THREAD_ID='maple-maintenance', PYTHONDONTWRITEBYTECODE='1')
        self.log = self.base / 'only fixture requests.jsonl'
        self.runner = self.base / 'sample runner.py'
        self.runner.write_text(PROVIDER, encoding='utf-8')
        self.input = self.base / 'sessions.jsonl'
        self.events([('user', 'message', '只在 Maple 中启用。'),
                     ('assistant', 'commentary', 'DEMO_PRIVATE'),
                     ('assistant', 'tool_call', 'DEMO_PRIVATE'),
                     ('tool', 'tool_result', 'DEMO_PRIVATE'),
                     ('context', 'system_message', 'DEMO_PRIVATE'),
                     ('user', 'user_command', 'DEMO_PRIVATE'),
                     ('assistant', 'message', '建议加提醒。'),
                     ('user', 'message', '更正，月末须先复核。')])

    def events(self, rows, client='codex', path=None):
        events = [dict(client=client, session_id='one', id='row' + str(n), seq=n,
                       project=str(self.home / 'workspace/Maple'), timestamp=1700000000 + n,
                       role=r, kind=k, text=t) for n, (r, k, t) in enumerate(rows)]
        return self.jsonl(events, path)

    def jsonl(self, rows, path=None):
        path = path or self.input
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows).encode())
        return path

    def cli(self, *args, answer=None, code=0, entry=XM):
        data = json.dumps(answer).encode() if isinstance(answer, dict) else (answer or b'')
        p = subprocess.run([sys.executable, '-I', '-B', entry, *map(str, args)], env=self.env, cwd=self.base,
                           input=data, capture_output=True, timeout=30)
        self.assertNotIn(b'DEMO_PRIVATE', p.stdout + p.stderr)
        self.assertEqual(p.stderr, b'', p.stderr[:400])
        self.assertEqual(p.returncode, code, p.stdout[:500].decode(errors='replace'))
        return json.loads(p.stdout)

    def reuse(self, *args, **kw):
        return self.cli('reuse', '--client', 'codex', *args, **kw)

    def extract(self, *args, **kw):
        return self.cli('extract', '--client', 'codex', '--session', 'one', '--input', self.input, *args, **kw)

    def provider(self, mode='ok'):
        return ['--runner', sys.executable, '--runner-arg=-I', '--runner-arg=-B',
                '--runner-arg', self.runner, '--runner-arg', self.log, '--runner-arg', mode]

    def test_inventory_and_dual_reuse_preserve_variants_without_p1(self):
        before = snapshot(self.home)
        inv = self.reuse('--with-state')
        self.assertEqual(inv['route'], 'inventory')
        self.assertNotIn('documents', inv)
        self.assertEqual(inv['coverage']['comparison']['threads'], 4)
        both = self.reuse('--thread', 'maple-report', '--with-state')
        self.assertEqual(both['model_calls'], 0)
        docs = both['documents']
        self.assertEqual(len(docs), 3)
        summaries = [doc for doc in docs if doc['sources'][0]['role'] == 'session_summary']
        self.assertEqual({d['sources'][0]['version'] for d in summaries}, {'v1', 'v2'})
        self.assertTrue(all({src['backend'] for src in d['sources']} == {'sqlite', 'file'} for d in summaries))
        self.assertIn('避开午间结算', str(docs))
        self.assertIn('未确认上线', str(docs))
        self.assertEqual(snapshot(self.home), before)

    def test_memory_only_does_not_enter_session_or_open_state(self):
        self.jsonl([{'payload': 'DEMO_PRIVATE'}], self.home / '.codex/sessions/item.jsonl')
        (self.home / '.codex/state_5.sqlite').write_bytes(b'not sqlite')
        file = self.reuse('--thread', 'maple-holiday', '--source', 'file', '--version', 'v1')
        self.assertFalse(file['warnings'])
        self.assertIn('节假日', file['documents'][0]['text'])
        item = self.reuse('--thread', 'maple-close', '--version', 'v2')
        self.assertEqual(item['documents'][0]['sources'][0]['comparison'], 'sqlite_only')
        self.assertEqual(item['documents'][0]['sources'][0]['selected_for_phase2'], 0)
        self.assertNotIn('thread_memory_mode', item['coverage'])
        preview = self.reuse('--ref', 'sql:v2:maple-close:rollout_summary', '--dry-run')
        self.assertNotIn('财务', str(preview))
        self.assertNotIn('documents', preview)

    def test_disabled_excluded_and_current_threads(self):
        self.assertEqual(self.reuse('--thread', 'maple-maintenance', code=2)['error'], 'excluded_session')
        self.env.pop('CODEX_THREAD_ID')
        self.assertEqual(self.reuse('--thread', 'maple-maintenance', '--with-state', code=2)['error'],
                         'memory_ineligible')
        r = self.reuse('--thread', 'maple-close', '--exclude-session', 'maple-close', code=2)
        self.assertEqual(r['error'], 'excluded_session')
        r = self.extract('--exclude-session', 'one', *self.provider(), code=2)
        self.assertEqual(r['error'], 'excluded_session')
        self.assertFalse(self.log.exists())

    def test_changed_memory_keeps_both_copies_and_blocks_stale_revision(self):
        old = self.reuse('--thread', 'maple-report', '--version', 'v1')
        p = self.home / '.codex/memories/rollout_summaries/maple-report.md'
        p.write_bytes(p.read_bytes() + '后来补充。\n'.encode())
        r = self.reuse('--thread', 'maple-report', '--version', 'v1')
        self.assertEqual(len(r['documents']), 3)
        self.assertIn('summary_different', r['warnings'])
        self.assertFalse(r['coverage']['scan_complete'])
        self.assertEqual(self.reuse('--thread', 'maple-report', '--version', 'v1', '--revision',
                                    old['source_revision'], code=2)['error'], 'source_changed')

    def test_native_long_markdown_reuse_obeys_boundaries(self):
        p = self.home / '.codex/memories/MEMORY.md'
        p.write_bytes(('初' * 49000 + '结尾').encode())
        first = self.reuse('--path', p)
        self.assertEqual(first['parts'], 3)
        texts = [first['documents'][0]['text']]
        for i in (2, 3):
            part = self.reuse('--path', p, '--part', i, '--revision', first['source_revision'])
            texts.append(part['documents'][0]['text'])
        self.assertEqual(''.join(texts), p.read_text(encoding='utf-8'))
        self.assertIsNone(part['next_part'])
        self.reuse('--path', p, '--part', 4, code=2)
        self.reuse('--path', p, '--source', 'sqlite', code=2)
        self.reuse('--path', p, '--version', 'v2', code=2)

    def test_agent_only_gets_user_and_assistant_prose(self):
        r = self.extract()
        self.assertEqual(r['route'], 'agent')
        self.assertEqual(r['model_calls'], 0)
        self.assertEqual(r['commands_omitted'], 1)
        self.assertEqual([m['role'] for m in r['request']['messages']], ['user', 'assistant', 'user'])
        self.assertEqual(r['references']['m3']['record_ref'], 'codex:supplied:one@reader_events/row7')
        self.assertFalse(self.log.exists())

    def test_evidence_keeps_diagnostic_spans_and_not_hidden_or_unrelated_blocks(self):
        self.events([('user', 'message', '只验收导入。'),
                     ('assistant', 'message', '<think>DEMO_PRIVATE<analysis>DEMO_PRIVATE</analysis></think>开始验证'),
                     ('assistant', 'tool_call', 'DEMO_PRIVATE'),
                     ('tool', 'tool_result', 'DEMO_PRIVATE\n2 failed, 19 passed in 2.1s\n21 passed in 1.2s\nDEMO_PRIVATE'),
                     ('tool', 'tool_result', 'search result DEMO_PRIVATE'),
                     ('tool', 'tool_result', '{"results":[{"status":"success"}],"private":"DEMO_PRIVATE"}'),
                     ('tool', 'tool_result', '{"state":"merged","reasoningContent":"DEMO_PRIVATE"}'),
                     ('tool', 'tool_result', '<think>\nDeployment failed\nDEMO_PRIVATE</think>'),
                     ('assistant', 'message', '复测通过，尚未发布。')])
        self.assertEqual(self.extract()['receipts'], 0)
        options = ['--context', 'evidence']
        plan = self.extract(*options)
        self.assertEqual(plan['coverage']['receipts'], dict(examined=5, included=2, omitted=3, fragments=3))
        msgs = plan['request']['messages']
        self.assertEqual([m['text'] for m in msgs], ['只验收导入。', '开始验证', '2 failed, 19 passed in 2.1s',
                         '21 passed in 1.2s', '"state": "merged"', '复测通过，尚未发布。'])
        self.assertEqual([m.get('receipt') for m in msgs[2:5]], ['tests', 'tests', 'status'])
        self.assertEqual(plan['references']['m3']['text_offset'], len('DEMO_PRIVATE\n'))
        a = dict(basis=plan['request']['answer_template']['basis'], items=[
            dict(ref='m6', kind='report', claim='复测通过，仅见合并记录。', related_refs=['m3', 'm4', 'm5']),
            dict(ref='m4', kind='observation')])
        checked = self.extract(*options, '--answer-stdin', answer=a)['candidates']
        self.assertEqual(checked[0]['role'], 'tool')
        self.assertEqual([e['role'] for e in checked[1]['evidence']], ['tool'] * 3)
        self.assertEqual(checked[1]['claim'], a['items'][0]['claim'])
        self.assertEqual(checked[1]['evidence'][0]['quote'], msgs[2]['text'])
        for key, value, error in [('kind', 'decision', 'role_mismatch'), ('kind', 'method', 'role_mismatch'),
                                  ('related_refs', ['m0'], 'invalid_related_refs'),
                                  ('related_refs', ['m3'] * 7, 'invalid_related_refs')]:
            item = dict(a['items'][1], **{key: value})
            bad = self.extract(*options, '--answer-stdin', code=2, answer=dict(a, items=[item]))
            self.assertEqual(bad['error'], error)
        for claim, reason in [('长' * 181, 'too_long'), ('a\nb', 'multiline_or_control'),
                              ('https://example.invalid', 'restricted'), ('token=DEMO_PRIVATE', 'restricted')]:
            item = dict(a['items'][1], claim=claim)
            kept = self.extract(*options, '--answer-stdin', answer=dict(a, items=[item]))
            self.assertEqual(kept['omitted_claims'], 1)
            self.assertIn('claim_omitted', kept['warnings'])
            result = kept['candidates'][0]
            self.assertNotIn('claim', result)
            self.assertEqual((result['claim_omitted'], result['quote']), (reason, '21 passed in 1.2s'))
        self.extract(*options, *self.provider())
        self.assertNotIn(b'DEMO_PRIVATE', self.log.read_bytes())

    def test_long_request_budget_carry_and_output_reservation(self):
        self.events([('user', 'message', '只核对本月合计。'), ('assistant', 'message', '长回复。' * 4000),
                     ('user', 'message', '补充，上月另列。')])
        args = ['--context-tokens', '7168', '--max-output-tokens', '1024']
        plan = self.extract(*args, '--dry-run')
        self.assertEqual(plan['limits']['input_bytes'], 5120)
        self.assertGreater(plan['parts'], 2)
        second = self.extract(*args, '--part', '2', '--revision', plan['source_revision'])
        task = second['request']
        self.assertEqual(task['continuity'][0], dict(role='user', text='只核对本月合计。'))
        self.assertFalse(any('ref' in m for m in task['continuity']))
        self.assertLessEqual(len(json.dumps(task, ensure_ascii=False, separators=(',', ':')).encode()), 5120)
        self.assertTrue(task['messages'][0]['continuation'])
        for options, code in [(['--context-tokens', '4096'], 'context_too_small'),
                              (['--output-tokens', '0'], 'invalid_limits'),
                              (['--output-tokens', '65537'], 'invalid_limits')]:
            self.assertEqual(self.extract(*options, *self.provider(), code=2)['error'], code)
        self.assertFalse(self.log.exists())

    def test_damaged_thought_block_requires_review(self):
        self.events([('user', 'message', '保留问题。'),
                     ('assistant', 'message', '引导文字<thinking>DEMO_PRIVATE'),
                     ('assistant', 'message', '<encrypted_content>DEMO_PRIVATE</encrypted_content>可见结论。')])
        r = self.extract(*self.provider())
        self.assertEqual((r['route'], r['reason']), ('agent', 'partial_source'))
        self.assertIn('private_block_incomplete', r['warnings'])
        self.assertEqual([m['text'] for m in r['request']['messages']], ['保留问题。', '可见结论。'])
        self.assertFalse(self.log.exists())

    def test_plugin_cache_locates_only_its_matching_reader(self):
        cache = self.base / 'plugins/cache/xmemory-marketplace'
        version = json.loads((ROOT / 'plugins/xmemory/plugin.json').read_text(encoding='utf-8'))['version']
        readers = json.loads((CR.parent / 'plugin.json').read_text(encoding='utf-8'))['version']
        target = cache / 'xmemory' / version / 'skills/xmemory/scripts'
        shutil.copytree(XM.parent, target)
        stub = cache / 'client-readers' / readers / 'skills/read-codex'
        shutil.copytree(CR / 'read-codex', stub)
        self.assertEqual(self.extract(entry=target / 'xmemory.py')['messages'], 3)
        stub.parent.parent.rename(stub.parent.parent.with_name('99.0.0'))
        missing = self.extract(entry=target / 'xmemory.py', code=2)
        self.assertEqual(missing['error'], 'reader_unavailable')
        self.assertIn('Client Readers ' + readers, missing['message'])
        self.assertNotIn('--reader', missing['message'])

    def test_spoken_secrets_are_removed_before_agent_and_runner(self):
        self.events([('user', 'message', '数据库密码DEMO_PRIVATE，先查范围。'),
                     ('user', 'message', 'experimental_bearer_token="DEMO_PRIVATE"'),
                     ('assistant', 'message', '口令是 DEMO_PRIVATE。尚未发布。')])
        agent = self.extract()
        self.assertEqual([m['text'] for m in agent['request']['messages']],
                         ['数据库密码[REDACTED]，先查范围。', 'experimental_bearer_token="[REDACTED]"',
                          '口令是 [REDACTED]。尚未发布。'])
        self.extract(*self.provider())
        self.assertNotIn(b'DEMO_PRIVATE', self.log.read_bytes())

    def test_previews_do_not_execute_or_display_dialogue(self):
        for args in ([], self.provider(), ['--mode', 'single']):
            r = self.extract('--dry-run', *args)
            self.assertNotIn('月末', str(r))
            self.assertNotIn('request', r)
            self.assertEqual(r['planned_calls'], int(bool(args)))
            self.assertEqual(r['model_calls'], 0)
        self.assertFalse(self.log.exists())

    def test_single_command_and_agent_accept_the_same_answer(self):
        before = snapshot(self.home)
        auto = self.extract(*self.provider())
        self.assertEqual(auto['route'], 'single')
        self.assertEqual(auto['model_calls'], 1)
        sent = self.log.read_bytes().splitlines()
        self.assertEqual(len(sent), 1)
        self.assertNotIn(b'DEMO_PRIVATE', sent[0])
        self.assertNotIn(str(self.input).encode(), sent[0])
        self.assertNotIn(str(self.home).encode(), sent[0])
        answer = json.loads(sent[0])['answer_template']
        answer['items'] = [dict(kind='requirement', ref='m1', quote='只在 Maple 中启用。')]
        agent = self.extract('--mode', 'agent', '--answer-stdin', answer=answer)
        self.assertEqual(agent['model_calls'], 0)
        self.assertEqual(agent['candidates'], auto['candidates'])
        self.assertEqual(snapshot(self.home), before)

    def test_candidate_binding_and_provenance(self):
        req = self.extract()['request']
        answer = dict(basis=req['answer_template']['basis'], items=[
            dict(kind='correction', ref='m3', quote='月末须先复核。'),
            dict(kind='proposal', ref='m2', quote='加提醒')])
        valid = self.extract('--answer-stdin', answer=answer)
        self.assertEqual([r['ref'] for r in valid['candidates']], ['m2', 'm3'])
        self.assertEqual(valid['candidates'][1]['text_offset'], 3)
        self.assertEqual(valid['candidates'][0]['role'], 'assistant')
        self.assertTrue(valid['candidates'][1]['source_ref'].endswith('/row7'))
        for kind in ('decision', 'preference', 'correction', 'verified_result'):
            invalid = dict(answer, items=[dict(answer['items'][1], kind=kind)])
            self.assertEqual(self.extract('--answer-stdin', answer=invalid, code=2)['error'], 'role_mismatch')
        self.events([('user', 'message', '后来已修改。')])
        self.assertEqual(self.extract('--answer-stdin', answer=answer, code=2)['error'], 'stale_answer')

    def test_model_order_does_not_reverse_later_corrections(self):
        self.events([('user', 'message', '早期想法。')] * 9 +
                    [('user', 'message', '取消提醒。保留日报。')])
        task = self.extract()['request']
        answer = dict(basis=task['answer_template']['basis'], items=[
            dict(kind='decision', ref='m10', quote='保留日报。'),
            dict(kind='correction', ref='m10', quote='取消提醒。'),
            dict(kind='intent', ref='m2')])
        result = self.extract('--answer-stdin', answer=answer)
        self.assertEqual([r['quote'] for r in result['candidates']], ['早期想法。', '取消提醒。', '保留日报。'])

    def test_single_model_errors_do_not_retry_or_leak_output(self):
        cases = dict(fail='runner_failed', invalid='invalid_answer', bad_quote='quote_mismatch',
                     unknown='unknown_ref', swapped='role_mismatch', extra='invalid_candidate', huge='large_answer')
        for mode, reason in cases.items():
            with self.subTest(mode=mode):
                self.assertEqual(self.extract(*self.provider(mode), code=2)['error'], reason)
        self.assertEqual(len(self.log.read_bytes().splitlines()), len(cases))

    def test_large_pasted_host_history_stays_with_agent(self):
        self.events([('user', 'message', '看看这段记录\n> <environment_context>\n' + '历史上下文' * 1700)])
        for opts in (self.provider(), ['--mode', 'single', '--dry-run']):
            r = self.extract(*opts)
            self.assertEqual((r['route'], r['reason'], r['planned_calls']), ('agent', 'mixed_context', 0))
            self.assertIn('embedded_history', r['warnings'])
        bad = self.extract('--mode', 'single', *self.provider(), code=2)
        self.assertEqual(bad['error'], 'mixed_context')
        self.assertFalse(self.log.exists())
        self.events([('user', 'message', '# 普通材料\n' + '正文' * 6000)])
        self.assertEqual(self.extract('--mode', 'single', '--dry-run')['route'], 'single')

    def test_long_quoted_history_is_not_a_new_instruction(self):
        for raw in ('> 用户转交的历史消息及工具返回\n' * 650,
                    '复盘一下\n> Tool instructions\n> # Tab Cleanup\n' + '过程材料' * 2010):
            self.events([('user', 'message', raw), ('assistant', 'message', '已读。')])
            r = self.extract(*self.provider(), '--dry-run')
            self.assertEqual(r['reason'], 'mixed_context')
            self.assertEqual(r['planned_calls'], 0)
        self.assertFalse(self.log.exists())

    def test_follow_up_does_not_expand_into_wide_authorization(self):
        self.events([('assistant', 'message', '我建议先做本地修复，发布另议。'),
                     ('user', 'message', '帮我修好'), ('assistant', 'message', '完成了。')])
        req = self.extract()['request']
        self.assertTrue(req['messages'][1]['follow_up'])
        answer = dict(basis=req['answer_template']['basis'], items=[
            dict(kind='decision', ref='m2', claim='已同意发布并迁移全部数据', related_refs=['m1'])])
        r = self.extract('--answer-stdin', answer=answer)
        c = r['candidates'][0]
        self.assertNotIn('claim', c)
        self.assertEqual(c['claim_omitted'], 'needs_context')
        self.assertIn('short_follow_up', c['review_flags'])
        self.assertEqual((c['quote'], c['evidence'][0]['role']), ('帮我修好', 'assistant'))
        self.assertEqual(r['review']['short_follow_ups'], 1)
        self.assertFalse(r['review']['check_user_context'])
        answer['items'] = [dict(kind='report', ref='m3')]
        summary = self.extract('--answer-stdin', answer=answer)['review']
        self.assertTrue(summary['check_user_context'])
        self.assertEqual(summary['user'], dict(fragments=1, selected=0, supporting=0))

    def test_review_context_survives_fragments_and_is_local_only(self):
        self.events([('user', 'message', '对方说\n> 已迁移。\n' + '背景' * 460 + '你确认吗？'),
                     ('assistant', 'message', '只能确认提案。'),
                     ('user', 'message', '保留旧版。')])
        view = self.extract()
        flags = ['possible_quote', 'question', 'fragment']
        task = view['request']
        messages = task['messages']
        self.assertGreater(len(messages), 3)
        ref = messages[-3]['ref']
        for msg in messages[:-2]:
            self.assertEqual(view['references'][msg['ref']]['review_flags'], flags)
        for msg in messages[-2:]:
            self.assertNotIn('review_flags', view['references'][msg['ref']])
        answer = dict(basis=task['answer_template']['basis'], items=[dict(kind='intent', ref=ref)])
        item = self.extract('--answer-stdin', answer=answer)['candidates'][0]
        self.assertEqual(item['review_flags'], flags)
        self.assertEqual(item['quote'], messages[-3]['text'])
        single = self.extract(*self.provider())
        self.assertEqual(single['candidates'][0]['review_flags'], flags)
        self.assertNotIn(b'review_flags', self.log.read_bytes())

    def test_absent_runner_and_incompatible_options_never_default_to_paid(self):
        for opts in (['--mode', 'single'], ['--mode', 'agent', *self.provider()],
                     ['--answer-stdin', *self.provider()], ['--runner-arg', 'arg'], ['--budget', '32'],
                     ['--max-calls', '0'], ['--timeout', '0'], ['--runner', self.base / 'missing']):
            self.extract(*opts, code=2)
        self.assertFalse(self.log.exists())

    def test_timeout_and_valid_no_output(self):
        result = self.extract(*self.provider('timeout'), '--timeout', '1', code=2)
        self.assertEqual(result['error'], 'runner_timeout')
        self.assertEqual(self.extract(*self.provider('empty'))['candidates'], [])
        self.assertEqual(len(self.log.read_bytes().splitlines()), 2)

    def test_empty_filtered_and_partial_material_do_not_send(self):
        self.events([('user', 'user_command', 'DEMO_PRIVATE')])
        self.assertEqual(self.extract(*self.provider())['route'], 'no_material')
        self.events([('user','message','数据')])
        with self.input.open('ab') as f:
            f.write(b'{"text":')
        r = self.extract(*self.provider())
        self.assertEqual((r['route'], r['reason']), ('agent', 'partial_source'))
        self.assertEqual(self.extract('--mode', 'single', *self.provider(), code=2)['error'], 'partial_source')
        self.assertFalse(self.log.exists())

    def test_long_messages_use_real_encoded_size_and_preserve_every_character(self):
        text = ('开头 🌳 "空白"\n' * 640) + '结尾'
        self.events([('user', 'message', text), ('assistant', 'message', '回复')])
        opts = ['--budget', '4096', *self.provider()]
        preview = self.extract(*opts, '--dry-run')
        self.assertGreater(preview['parts'], 2)
        self.assertEqual(preview['reason'], 'call_limit')
        self.assertEqual(preview['planned_calls'], 0)
        self.assertEqual(self.extract(*opts, '--mode', 'single', code=2)['error'], 'call_limit')
        self.assertFalse(self.log.exists())
        res = self.extract(*opts, '--max-calls', preview['parts'], '--revision', preview['source_revision'])
        sent = self.log.read_bytes().splitlines()
        self.assertEqual(res['model_calls'], len(sent))
        self.assertEqual(len(sent), preview['parts'])
        self.assertTrue(all(len(b) <= 4096 for b in sent))
        messages = [m for raw in sent for m in json.loads(raw)['messages']]
        self.assertEqual(''.join(m['text'] for m in messages if m['role'] == 'user'), text)
        self.assertEqual(messages[-1]['text'], '回复')
        for item in res['candidates']:
            if item['role'] == 'user':
                self.assertTrue(text[item['text_offset']:].startswith(item['quote']))

    def test_interrupted_single_call_can_resume_without_partial_success(self):
        self.events([('user', 'message', '早期意见' * 190), ('user', 'message', '后续更正' * 190)])
        bad = self.extract('--budget', '4096', '--max-calls', '2', *self.provider('second'), code=2)
        self.assertEqual((bad['validated_parts'], bad['failed_part']), ([1], 2))
        self.assertFalse(bad['complete'])
        self.assertEqual(len(bad['partial_candidates']), 1)
        result = self.extract('--budget', '4096', '--part', '2', '--revision', bad['source_revision'], *self.provider())
        self.assertTrue(result['candidates'][0]['quote'].startswith('后续更正'))
        self.assertEqual(len(self.log.read_bytes().splitlines()), 3)
        self.events([('user', 'message', '原始材料改变')])
        self.assertEqual(self.extract('--revision', bad['source_revision'], *self.provider(), code=2)['error'],
                         'source_changed')
        self.assertEqual(len(self.log.read_bytes().splitlines()), 3)

    def test_agent_parts_bound_to_unchanged_messages_and_window(self):
        self.events([('user', 'message', '前文' * 400), ('assistant', 'message', '后文' * 400)])
        first = self.extract('--budget', '4096')
        self.assertEqual(first['next_part'], 2)
        second = self.extract('--budget', '4096', '--part', '2', '--revision', first['source_revision'])
        self.assertIsNone(second['next_part'])
        answer = dict(basis=first['request']['answer_template']['basis'], items=[])
        self.assertEqual(self.extract('--budget', '4096', '--part', '2', '--answer-stdin', answer=answer,
                                      code=2)['error'], 'stale_answer')
        self.assertEqual(self.extract('--part', '9', code=2)['error'], 'invalid_part')

    def test_changed_fragment_layout_invalidates_old_agent_answer(self):
        self.events([('user', 'message', '甲' * 800)])
        old = self.extract()
        answer = dict(basis=old['request']['answer_template']['basis'],
                      items=[dict(kind='requirement', ref='m2')])
        # 在独立副本模拟改版。来源、预算和 ref 都没变，引用的正文却变了。
        target = self.base / 'changed'
        shutil.copytree(XM.parent, target)
        mod = target / 'extraction.py'
        mod.write_text(mod.read_text(encoding='utf-8').replace('offset + 640', 'offset + 500'), encoding='utf-8')
        args = ['--reader', CR / 'read-codex/scripts/read.py']
        changed = self.extract(*args, entry=target / XM.name)
        self.assertNotEqual(old['source_revision'], changed['source_revision'])
        self.assertEqual(self.extract(*args, '--answer-stdin', entry=target / XM.name, answer=answer,
                                      code=2)['error'], 'stale_answer')

    def test_agy_commands_are_omitted_before_both_extraction_routes(self):
        path = self.home / '.gemini/antigravity-cli/brain' / THREAD / '.system_generated/logs/transcript_full.jsonl'
        path.parent.mkdir(parents=True)
        self.jsonl([dict(step_index=n, source='USER_EXPLICIT', type='USER_INPUT', content=s) for n, s in
                    enumerate(('/compact', '<USER_REQUEST>/compact</USER_REQUEST>', '/review 复核原文'))], path)
        cmd = ['extract', '--client', 'antigravity', '--session', THREAD, '--session-root', path, '--source', 'file']
        agent = self.cli(*cmd)
        self.assertEqual((agent['messages'], agent['commands_omitted']), (1, 2))
        self.assertEqual(agent['request']['messages'][0]['text'], '/review 复核原文')
        single = self.cli(*cmd, *self.provider())
        self.assertEqual(single['candidates'][0]['quote'], '/review 复核原文')
        self.assertNotIn(b'/compact', self.log.read_bytes())

    def test_request_respects_project_and_date_in_mixed_session(self):
        rows = [json.loads(line) for line in self.input.read_bytes().splitlines()]
        rows[0].update(text='DEMO_PRIVATE', project=str(self.home / 'workspace/Elsewhere'))
        rows[6].update(text='DEMO_PRIVATE', timestamp=None)
        self.jsonl(rows)
        report = self.extract('--project', self.home / 'workspace/Maple', '--since', '2023-01-01',
                              *self.provider())
        self.assertEqual(report['route'], 'agent')
        self.assertEqual(report['messages'], 1)
        self.assertEqual(report['request']['messages'][0]['text'], '更正，月末须先复核。')
        self.assertIn('event_time_unknown', report['warnings'])
        self.assertNotIn('Elsewhere', str(report))
        self.assertFalse(self.log.exists())

    def test_agy_native_sqlite_supports_p1_and_blocks_damaged_steps(self):
        from tests.test_dual_sources import field, step
        folder = self.home / '.gemini/antigravity-cli/conversations'
        folder.mkdir(parents=True)
        path = folder / (THREAD + '.db')
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript('CREATE TABLE trajectory_meta(cascade_id);'
                             'CREATE TABLE steps(idx,step_type,status,step_format,step_payload);')
            db.execute('INSERT INTO trajectory_meta VALUES(?)', (THREAD,))
            prompt = step(14, field(3, field(1, '需要月末确认。')) + field(12, 'DEMO_PRIVATE'), 5)
            reply = step(15, field(1, '需要核对。') + field(3, 'DEMO_PRIVATE'), 5)
            db.executemany('INSERT INTO steps VALUES(?,?,5,0,?)', [(0, 14, prompt), (1, 15, reply)])
        cmd = ['extract', '--client', 'antigravity', '--session', THREAD, '--source', 'sqlite']
        before = snapshot(self.home)
        agent = self.cli(*cmd)
        self.assertEqual(agent['session']['representation'], 'step_dialogue')
        self.assertTrue(agent['request']['messages'][1]['tool_link_unknown'])
        self.assertTrue(agent['references']['m2']['tool_link_unknown'])
        result = self.cli(*cmd, *self.provider())
        self.assertEqual(result['candidates'][0]['quote'], '需要月末确认。')
        self.assertNotIn(b'DEMO_PRIVATE', self.log.read_bytes())
        self.assertEqual(before, snapshot(self.home))
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('UPDATE steps SET step_format=100 WHERE idx=1')
        fallback = self.cli(*cmd, *self.provider())
        self.assertEqual((fallback['route'], fallback['reason']), ('agent', 'partial_source'))
        self.assertIn('unsupported_step', fallback['warnings'])
        self.assertEqual(len(self.log.read_bytes().splitlines()), 1)

    def test_privacy_preflight_precedes_any_command(self):
        self.events([('user', 'message', 'password: "DEMO_PRIVATE')])
        self.assertEqual(self.extract(*self.provider(), code=2)['error'], 'privacy_precheck_failed')
        self.assertFalse(self.log.exists())
        self.events([('user', 'message', 'password: DEMO_PRIVATE\nimage data:image/png;base64,QUJDRA== 结尾')])
        self.extract(*self.provider())
        raw = self.log.read_bytes()
        self.assertNotIn(b'DEMO_PRIVATE', raw)
        self.assertNotIn(b'QUJDRA', raw)
        self.assertIn(b'REDACTED', raw)

    def test_codex_native_session_respects_state_and_skips_harness(self):
        source = self.home / ('.codex/sessions/rollout-' + THREAD + '.jsonl')
        self.jsonl([dict(type='session_meta', payload=dict(id=THREAD, cwd=str(self.home))),
                    dict(type='response_item', payload=dict(type='message', role='user',
                         content=[dict(type='input_text', text='<environment_context>DEMO_PRIVATE</environment_context>'),
                                  dict(type='input_text', text='正文') ])),
                    dict(type='response_item', payload=dict(type='message', role='assistant', phase='commentary',
                                                            content='DEMO_PRIVATE')),
                    dict(type='response_item', payload=dict(type='message', role='assistant', phase='final_answer',
                                                            content='回答'))], source)
        with closing(sqlite3.connect(self.home / '.codex/state_5.sqlite')) as db, db:
            db.execute('INSERT INTO threads VALUES(?,?,?,0)', (THREAD, str(self.home), 'polluted'))
        cmd = ['extract', '--client', 'codex', '--session', THREAD]
        r = self.cli(*cmd, '--with-state', *self.provider(), code=2)
        self.assertEqual(r['error'], 'memory_ineligible')
        self.assertFalse(self.log.exists())
        self.cli(*cmd, '--with-state', '--source', 'file', code=2)
        r = self.cli(*cmd, '--source', 'file', '--mode', 'agent')
        self.assertEqual([m['text'] for m in r['request']['messages']], ['正文', '回答'])
        self.assertIsNone(r['session']['memory_mode'])

    def test_sql_and_jsonl_single_pass_all_six_readers(self):
        events, memories = [], []
        for c in CLIENTS:
            events.append(dict(client=c,session_id='visible',id='a',seq=1,timestamp=1700000000,project=None,
                               role='user',kind='message',text='Question ' + c))
            memories.append(dict(client=c,id='n',thread_id='visible',project=None,role='topic',text='Memory ' + c))
        source = self.base / 'selected.sqlite'
        with closing(sqlite3.connect(source)) as db, db:
            db.execute('CREATE TABLE reader_memory(client,id,thread_id,project,role,text)')
            db.execute('CREATE TABLE reader_events(client,session_id,id,seq,timestamp,project,role,kind,text)')
            db.executemany('INSERT INTO reader_memory VALUES(?,?,?,?,?,?)', [tuple(m.values()) for m in memories])
            db.executemany('INSERT INTO reader_events VALUES(?,?,?,?,?,?,?,?,?)', [tuple(e.values()) for e in events])
        docs = self.jsonl(memories, self.base / 'notes.jsonl')
        self.jsonl(events)
        before = snapshot(self.base)
        for client in CLIENTS:
            for medium, messages, notes in [('file', self.input, docs), ('sqlite', source, source)]:
                with self.subTest(client=client, medium=medium):
                    cmd = ['--client', client, '--source', medium]
                    a = self.cli('extract', *cmd, '--input', messages, '--session', 'visible')
                    self.assertEqual(a['request']['messages'][0]['text'], 'Question ' + client)
                    b = self.cli('reuse', *cmd, '--input', notes, '--ref', 'n')
                    self.assertEqual(b['documents'][0]['text'], 'Memory ' + client)
        self.assertEqual(snapshot(self.base), before)

    def test_separately_installed_skills_need_matching_reader(self):
        target = self.base / 'portable/skills'
        shutil.copytree(XM.parents[2], target)
        other = target / 'xmemory/scripts/xmemory.py'
        missing = self.extract(entry=other, code=2)
        self.assertEqual(missing['error'], 'reader_unavailable')
        self.assertIn('read-codex/', missing['message'])
        wrong = self.extract('--reader', CR / 'read-claude/scripts/read.py', entry=other, code=2)
        self.assertIn('--reader', wrong['message'])
        explicit = self.extract('--reader', CR / 'read-codex/scripts/read.py', entry=other)
        self.assertEqual(explicit['messages'], 3)
        shutil.copytree(CR / 'read-codex', target / 'read-codex')
        self.assertEqual(self.extract(entry=other)['source_revision'], explicit['source_revision'])

    def test_build_discovers_separately_installed_reader_without_reader_option(self):
        target = self.base / 'portable/skills'
        shutil.copytree(XM.parents[2], target)
        entry = target / 'xmemory/scripts/xmemory.py'
        self.jsonl([dict(type='user', uuid='one', sessionId='week', cwd='/demo/Maple',
                         timestamp='2020-01-01T12:00:00Z', message=dict(role='user', content='仅限本周。'))],
                   self.home / '.claude/projects/-demo-Maple/week.jsonl')
        build = ['build', '--client', 'claude', '--sessions-only', '--no-model', '--library', self.base / 'library']
        unavailable = self.cli(*build, entry=entry, code=3)
        self.assertIn('reader_unavailable', unavailable['errors'])
        self.assertNotIn('--reader', str(unavailable))
        shutil.copytree(CR / 'read-claude', target / 'read-claude')
        result = self.cli(*build, entry=entry)
        self.assertEqual(result['status'], 'planned')
        self.assertEqual(result['gathered']['claude']['sessions'], 1)

    def baseline(self, *args):
        first = self.cli('changes', *args)
        self.assertFalse(first['compared'])
        self.assertEqual(first['model_calls'], 0)
        p = self.base / 'previous.json'
        p.write_text(json.dumps(first), encoding='utf-8')
        return p, first

    def test_changes_codex_identity_version_location_and_retention(self):
        cmd = ['--client', 'codex', '--with-state']
        before = snapshot(self.home)
        path, first = self.baseline(*cmd)
        self.assertEqual((first['tracked'], first['excluded']), (3, 1))
        self.assertNotIn('maple-maintenance', str(first))
        self.assertNotIn('法定节假日', str(first))
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(len(first['snapshot']['thread:maple-report']), 5)
        again = self.cli('changes', *cmd, '--baseline', path)
        self.assertEqual(again['counts'], {'unchanged': 3})
        self.assertEqual(again['revision'], first['revision'])
        # 同版文件头变化、匹配的 MD 消失都不引入新正文。
        root = self.home / '.codex'
        reports = root / 'memories/rollout_summaries'
        (reports / 'maple-report.md').unlink()
        p = reports / 'maple-holiday.md'
        p.write_bytes(p.read_bytes().replace(b'10-01', b'10-03'))
        with closing(sqlite3.connect(root / 'memories_v2_1.sqlite')) as db, db:
            db.execute("DELETE FROM stage1_outputs WHERE thread_id='maple-close'")
        before = snapshot(self.home)
        delta = self.cli('changes', *cmd, '--baseline', path, '--only-changes')
        self.assertNotIn('snapshot', delta)
        self.assertEqual({d['id']: d['state'] for d in delta['changes']},
                         {'thread:maple-report': 'locations_only', 'thread:maple-close': 'not_observed'})
        self.assertEqual(delta['counts']['unchanged'], 1)
        self.assertEqual(snapshot(self.home), before)
        (root / 'memories_v2/rollout_summaries/maple-holiday.md').write_bytes(p.read_bytes())
        delta = self.cli('changes', *cmd, '--baseline', path, '--summary')
        self.assertEqual(delta['counts']['version_added'], 1)
        self.assertNotIn('snapshot', delta)
        self.assertNotIn('changes', delta)

    def test_overview_tracks_groups_without_storing_text_or_recounting_moves(self):
        main = self.home / '.codex/memories/MEMORY.md'
        north = '# Task Group: 北港\n## 回执\n联调通过\n~~~\n# Task Group: 代码示例\n~~~\n'
        south = '# Task Group: 南港\n南港另行处理\n'
        main.write_text(north + south, encoding='utf-8')
        cmd = ['--client', 'codex', '--kind', 'overview', '--version', 'v1']
        old, first = self.baseline(*cmd)
        self.assertTrue(first['review_only'])
        self.assertEqual(first['tracked'], 3)  # 两个任务组和 V1 入口。
        self.assertNotIn('北港', str(first))
        self.assertNotIn('南港', str(first))
        main.write_text(south + '\n' + north, encoding='utf-8')
        moved = self.cli('changes', *cmd, '--baseline', old)
        self.assertEqual(moved['revision'], first['revision'])
        self.assertFalse(moved['changes'])
        latest = north.replace('联调通过', '仅联调通过，仍待验收')
        main.write_text(south + latest, encoding='utf-8')
        before = snapshot(self.home)
        delta = self.cli('changes', *cmd, '--baseline', old, '--only-changes')
        self.assertEqual(delta['counts'], {'unchanged': 2, 'changed': 1})
        change, = delta['changes']
        self.assertTrue(change['id'].startswith('group:'))
        self.assertNotIn('仍待验收', str(delta))
        origin, = change['sources']
        self.assertEqual(origin['role'], 'consolidated')
        sel = ['--path', origin['ref'], '--from-change', origin['digest']]
        self.assertNotIn('documents', self.reuse(*sel, '--dry-run'))
        doc = self.reuse(*sel)
        self.assertTrue(doc['review_only'])
        self.assertEqual(doc['documents'][0]['text'].splitlines(), latest.splitlines())
        self.assertEqual(doc['documents'][0]['sources'][0]['start_line'], 3)
        self.assertEqual(snapshot(self.home), before)
        main.write_text(south, encoding='utf-8')
        self.assertEqual(self.reuse(*sel, code=2)['error'], 'source_changed')
        removed = self.cli('changes', *cmd, '--baseline', old, '--only-changes')
        self.assertEqual(removed['counts'], {'unchanged': 2, 'not_observed': 1})

    def test_overview_does_not_mix_duplicate_titles_or_lose_cross_page_text(self):
        main = self.home / '.codex/memories/MEMORY.md'
        group = '# Task Group: 日报\n'
        preamble = '先核双方的例外\n'
        long = group + ('北港🙂' * 34567) + '最后决定仍然有效'
        main.write_text(preamble + group + '南港\n' + long, encoding='utf-8')
        cmd = ['--client', 'codex', '--kind', 'overview', '--version', 'v1']
        old, first = self.baseline(*cmd)
        self.assertEqual(first['tracked'], 4)
        changed = long.replace('最后决定仍然有效', '最后决定已被更正')
        main.write_text(preamble + group + '南港\n' + changed, encoding='utf-8')
        result = self.cli('changes', *cmd, '--baseline', old, '--only-changes')
        self.assertEqual(result['counts'], {'changed': 1, 'unchanged': 3})
        sel = ['--path', main, '--from-change', result['changes'][0]['sources'][0]['digest']]
        part = self.reuse(*sel)
        self.assertGreater(part['parts'], 4)
        self.assertEqual(self.reuse(*sel, '--part', 2, code=2)['error'], 'revision_required')
        received = part['documents'][0]['text']
        while part['next_part']:
            part = self.reuse(*sel, '--part', part['next_part'], '--revision', part['source_revision'])
            received += part['documents'][0]['text']
        self.assertEqual(received.splitlines(), changed.splitlines())
        main.write_text(group + '其他站点\n' + changed, encoding='utf-8')
        self.assertEqual(self.reuse(*sel, '--part', 2, '--revision', part['source_revision'], code=2)['error'],
                         'source_changed')

    def test_codex_activity_and_navigation_have_distinct_scopes_and_are_only_leads(self):
        root = self.home / '.codex/memories'
        activity = root / 'extensions/skysight/resources/north.md'
        activity.parent.mkdir(parents=True)
        old, default = self.baseline('--client', 'codex')
        activity.write_text('助手报告已上线', encoding='utf-8')
        (root / 'MEMORY.md').write_text('# 说明\n维护线程 maple-maintenance', encoding='utf-8')
        self.assertEqual(self.cli('changes', '--client', 'codex')['scope'], default['scope'])
        steady = self.cli('changes', '--client', 'codex', '--baseline', old)
        self.assertNotIn('activity', str(steady['snapshot']))
        self.assertFalse(steady['changes'])
        self.assertEqual(self.cli('changes', '--client', 'codex', '--kind', 'overview',
                                  '--baseline', old, code=2)['error'], 'scope_changed')
        for kind, filename, message in [('activity', activity, '助手报告已上线'),
                                        ('overview', root / 'memory_summary.md', 'User Profile')]:
            cmd = ['--client', 'codex', '--version', 'v1', '--kind', kind]
            path, response = self.baseline(*cmd)
            self.assertEqual(response['tracked'], 1)
            self.assertEqual(response['excluded'], int(kind == 'overview'))
            self.assertTrue(response['review_only'])
            self.assertNotIn(message, str(response))
            row, = next(iter(response['snapshot'].values()))
            sel = ['--path', filename, '--from-change', row['digest']]
            result = self.reuse(*sel)
            self.assertIn(message, result['documents'][0]['text'])
            self.assertTrue(result['review_only'])
            filename.write_text('另一个版本', encoding='utf-8')
            self.assertEqual(self.reuse(*sel, code=2)['error'], 'source_changed')
            self.assertEqual(self.cli('changes', *cmd, '--baseline', path, '--summary')['counts'], {'changed': 1})
        self.assertFalse(self.log.exists())

    def test_overview_rejects_ambiguous_scopes_and_forged_handles(self):
        cmd = ['--client', 'codex', '--kind', 'overview']
        for extra in [('--project', self.home), ('--exclude-session', 'other'), ('--source', 'sqlite'),
                      ('--with-state',), ('--input', self.input)]:
            self.assertEqual(self.cli('changes', *cmd, *extra, code=2)['error'], 'overview_scope')
        self.assertEqual(self.cli('changes', '--client', 'claude', '--kind', 'activity', code=2)['error'],
                         'overview_scope')
        self.assertEqual(self.cli('changes', '--client', 'codex', '--kind', 'sessions', '--version', 'v1',
                                  code=2)['error'], 'version_scope')
        old, _ = self.baseline(*cmd, '--version', 'v1')
        self.assertEqual(self.cli('changes', *cmd, '--version', 'v2', '--baseline', old, code=2)['error'],
                         'scope_changed')
        for args in [('--thread', 'maple-report'), ('--path', self.home / '.codex/memories/rollout_summaries/maple-report.md')]:
            self.assertEqual(self.reuse('--from-change', '0' * 64, *args, code=2)['error'], 'invalid_change')
        first = self.cli('changes', '--client', 'codex', '--version', 'v1')
        self.assertTrue(all(r['version'] == 'v1' for rows in first['snapshot'].values() for r in rows))

    def test_isolated_knowledge_has_complementary_sources_and_a_shared_correction(self):
        root = self.base / 'alternatives'
        runpy.run_path(str(ROOT / 'evals/continuity/recall_fixture.py'))['build'](root)
        for mode in ('native', 'shared', 'both'):
            home = root / mode
            before = snapshot(home)
            self.env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / '.codex'))
            native = home / '.codex/memories/MEMORY.md'
            if mode != 'shared':
                main = self.reuse('--path', native)
                self.assertTrue(main['review_only'])
                self.assertIn('MAPLE_MIRROR', main['documents'][0]['text'])
            else:
                self.assertFalse(native.exists())
            if mode != 'native':
                self.assertIn('只允许手工检查', self.cli('read')['text'])
                selected = ['read', '--section', 'Maple 维护', '--find', 'MP17']
                self.assertEqual(self.cli(*selected)['matches'], 0)
                found = self.cli(*selected, '--include-notes')
                self.assertTrue(found['scan_complete'])
                self.assertEqual(found['matches'], 1)
                file, heading, _, _ = found['text'].split('\t')
                note = self.cli('read', '--file', file, '--line', heading)['text']
                self.assertIn('仅限文本', note)
                self.assertIn('N-17', note)
                self.assertNotIn('Cedar', note)
                self.assertNotIn('MAPLE_MIRROR', note)
            else:
                self.assertFalse((home / '.agents/memory').exists())
            self.assertEqual(snapshot(home), before)

    def test_mixed_maintenance_group_keeps_only_attributable_task_on_both_routes(self):
        main = self.home / '.codex/memories/MEMORY.md'
        main.write_text('# Task Group: Maple\n## Task 1: 北港\n默认五点。\n', encoding='utf-8')
        cmd = ['--client', 'codex', '--kind', 'overview', '--version', 'v1']
        old, _ = self.baseline(*cmd)
        main.write_text('# Task Group: Maple\n## Task 1: 北港\n用户改为六点。\n'
                        '## Task 2: 维护\nthread_id=maple-maintenance\nDEMO_PRIVATE\n'
                        '## Reusable knowledge\n- 仅限工作日。 [Task 1]\n'
                        '- DEMO_PRIVATE [Task 2]\n- DEMO_PRIVATE [Task 1][Task 2]\n'
                        '- DEMO_PRIVATE\n', encoding='utf-8')
        scan = self.cli('changes', *cmd, '--baseline', old, '--only-changes')
        self.assertFalse(scan['scan_complete'])
        self.assertIn('maintenance_overlap', scan['warnings'])
        self.assertEqual(scan['counts'], {'changed': 1, 'unchanged': 1})
        selected = scan['changes'][0]['sources'][0]
        for selector in [[], ['--from-change', selected['digest']]]:
            r = self.reuse('--path', main, *selector)
            self.assertFalse(r['coverage']['scan_complete'])
            self.assertTrue(r['review_only'])
            text = r['documents'][0]['text']
            self.assertIn('用户改为六点', text)
            self.assertIn('仅限工作日', text)
            self.assertNotIn('Task 2', text)
        self.env['CODEX_THREAD_ID'] = 'another-session'
        flag = ['--maintenance-thread', 'maple-maintenance']
        again = self.cli('changes', *cmd, '--baseline', old, '--only-changes', *flag)
        self.assertEqual(again['changes'], scan['changes'])
        self.assertTrue(self.reuse('--path', main, *flag)['review_only'])

    def test_maintenance_exclusion_consistent_in_catalog_direct_and_changed_read(self):
        root = self.home / '.codex/memories'
        screen = root / 'extensions/skysight/resources/a.md'
        screen.parent.mkdir(parents=True)
        for kind, f in [('activity', screen), ('overview', root / 'memory_summary.md'),
                        ('overview', root / 'MEMORY.md')]:
            f.write_text('# 记录\nmaple-maintenance DEMO_PRIVATE', encoding='utf-8')
            cmd = ['--client', 'codex', '--kind', kind, '--version', 'v1']
            result = self.cli('changes', *cmd)
            self.assertIn('maintenance_overlap', result['warnings'])
            self.assertFalse(result['scan_complete'])
            self.assertTrue(result['excluded'])
            self.assertFalse(any(r['ref'] == str(f) for v in result['snapshot'].values() for r in v))
            for selector in [[], ['--from-change', hashlib.sha256(f.read_bytes()).hexdigest()]]:
                self.assertEqual(self.reuse('--path', f, *selector, code=2)['error'], 'excluded_session')
            f.write_text('# 记录\nmaple-maintenance-extra 独立记录', encoding='utf-8')
            self.assertTrue(self.reuse('--path', f)['review_only'])

    def test_rollout_filename_exclusion_matches_catalog_direct_and_incremental_reads(self):
        root = self.home / '.codex/memories'
        event = root / 'extensions/skysight/resources/a.md'
        event.parent.mkdir(parents=True)
        segment = '00000000-0000-4000-8000-000000000014'
        flag = ['--maintenance-thread', THREAD]
        for kind, file, suffix in [('overview', root / 'MEMORY.md', '.jsonl'),
                                   ('overview', root / 'memory_summary.md', '.jsonl.zst'),
                                   ('activity', event, f'_{segment}.jsonl.zst')]:
            cmd = ['changes', '--client', 'codex', '--kind', kind, '--version', 'v1']
            file.write_text(f'# 报告\nrollout_path=/sample/rollout-2026-04-05T08-00-00-{THREAD}{suffix}\n',
                            encoding='utf-8')
            first = self.cli(*cmd)
            row, = [r for rows in first['snapshot'].values() for r in rows if r['ref'] == str(file)]
            result = self.cli(*cmd, *flag)
            self.assertFalse(result['scan_complete'])
            self.assertEqual(result['excluded'], 1)
            self.assertNotIn(str(file), str(result['snapshot']))
            for extra in ([], ['--from-change', row['digest']]):
                self.assertEqual(self.reuse('--path', file, *flag, *extra, code=2)['error'], 'excluded_session')
            file.write_text(f'# 报告\nrollout-2026-04-05T08-00-00-{segment}_{THREAD}.jsonl\n', encoding='utf-8')
            self.assertTrue(self.cli(*cmd, *flag)['scan_complete'])
            self.assertIn(segment, self.reuse('--path', file, *flag)['documents'][0]['text'])

    def test_next_cycle_recognizes_previous_maintenance_thread_before_any_replay(self):
        root = self.home / '.codex/memories'
        event = root / 'extensions/skysight/resources/a.md'
        event.parent.mkdir(parents=True)
        for kind, file in [('overview', root / 'MEMORY.md'), ('activity', event)]:
            self.env['CODEX_THREAD_ID'] = 'prior-maintenance'
            cmd = ['--client', 'codex', '--kind', kind, '--version', 'v1']
            old, first = self.baseline(*cmd)
            self.assertEqual(first['maintenance_threads'], ['prior-maintenance'])
            self.env['CODEX_THREAD_ID'] = 'next-maintenance'
            file.write_text('# Task Group: Maple\nthread_id=prior-maintenance\nDEMO_PRIVATE', encoding='utf-8')
            result = self.cli('changes', *cmd, '--baseline', old, '--only-changes')
            self.assertFalse(result['changes'])
            self.assertEqual(result['excluded'], 1)
            self.assertIn('maintenance_overlap', result['warnings'])
            self.assertFalse(result['scan_complete'])
            self.assertNotIn('maintenance_threads', self.cli('changes', *cmd, '--summary'))
            first['maintenance_threads'].clear()
            old.write_text(json.dumps(first), encoding='utf-8')
            self.assertEqual(self.cli('changes', *cmd, '--baseline', old, code=2)['error'], 'invalid_baseline')

    def test_checkpoint_carries_only_reviewed_changes_and_retries_the_rest(self):
        main = self.home / '.codex/memories/MEMORY.md'
        cmd = ['--client', 'codex', '--kind', 'overview', '--version', 'v1']
        self.env['CODEX_THREAD_ID'] = 'prior-maintenance'
        initial = '# Maple\n五点\n# Cedar\n二号\n# Bay\n甲\n# Lost\n旧记录\n'
        main.write_text(initial, encoding='utf-8')
        old, first = self.baseline(*cmd)
        self.env['CODEX_THREAD_ID'] = 'next-maintenance'
        revised = '# Maple\n六点\n# Cedar\n三号\n# Bay\nprior-maintenance\n# New\n新记录\n'
        main.write_text(revised, encoding='utf-8')
        before = snapshot(self.home)
        scan = self.cli('changes', *cmd, '--baseline', old)
        self.assertEqual(scan['counts'], {'changed': 2, 'unchanged': 1, 'new': 1, 'not_observed': 1})
        self.assertFalse(scan['scan_complete'])
        changed = {c['id'] for c in scan['changes'] if c['state'] == 'changed'}
        maple, = [k for k in changed if 'Maple' in self.reuse('--path', main, '--from-change',
                   scan['snapshot'][k][0]['digest'], '--maintenance-thread', 'prior-maintenance')['documents'][0]['text']]
        added, = [c['id'] for c in scan['changes'] if c['state'] == 'new']
        args = ['changes', *cmd, '--baseline', old, '--revision', scan['revision'],
                '--reviewed', maple, '--reviewed', added]
        saved = self.cli(*args)
        self.assertEqual(saved['schema'], 'xmemory/checkpoint-v1')
        self.assertFalse(saved['scan_complete'])
        self.assertEqual(saved['snapshot'], {**first['snapshot'], maple: scan['snapshot'][maple],
                                             added: scan['snapshot'][added]})
        self.assertEqual(saved['maintenance_threads'], ['next-maintenance', 'prior-maintenance'])
        self.assertEqual(snapshot(self.home), before)
        partial = self.base / 'checkpoint.json'
        partial.write_text(json.dumps(saved), encoding='utf-8')
        self.env['CODEX_THREAD_ID'] = 'third-maintenance'
        check = self.cli('changes', *cmd, '--baseline', partial)
        self.assertFalse(check['scan_complete'])
        self.assertTrue(check['baseline_checkpoint'])
        self.assertEqual(check['counts'], {'unchanged': 3, 'changed': 1, 'not_observed': 1})
        self.assertEqual(check['excluded'], 1)
        self.assertFalse({maple, added} & {c['id'] for c in check['changes']})
        cedar, = changed - {maple}
        newer = self.cli('changes', *cmd, '--baseline', partial, '--reviewed', cedar, '--revision', check['revision'])
        partial.write_text(json.dumps(newer), encoding='utf-8')
        main.write_text(revised.replace('prior-maintenance', '乙').replace('六点', '七点') + '# Lost\n旧记录\n',
                        encoding='utf-8')
        final = self.cli('changes', *cmd, '--baseline', partial)
        self.assertTrue(final['scan_complete'])
        self.assertEqual(final['counts'], {'changed': 2, 'unchanged': 4})
        self.assertIn(maple, {c['id'] for c in final['changes']})
        self.assertEqual(json.loads(old.read_text(encoding='utf-8')), first)

    def test_checkpoint_rejects_unverified_stale_or_mixed_selections_as_a_batch(self):
        main = self.home / '.codex/memories/MEMORY.md'
        cmd = ['--client', 'codex', '--kind', 'overview', '--version', 'v1']
        main.write_text('# Maple\n旧\n# Lost\n旧\n', encoding='utf-8')
        old, _ = self.baseline(*cmd)
        main.write_text('# Maple\n## Task 1\n更新\n## Task 2\nmaple-maintenance\n# Cedar\n新\n', encoding='utf-8')
        base = ['changes', *cmd, '--baseline', old]
        scan = self.cli(*base)
        rows = {c['state']: c['id'] for c in scan['changes']}
        self.assertTrue(scan['snapshot'][rows['changed']][0]['partial'])
        args = ['--revision', scan['revision'], '--reviewed', rows['new']]
        for bad in (rows['changed'], rows['not_observed'], 'unknown'):
            error = self.cli(*base, *args, '--reviewed', bad, code=2)
            self.assertEqual(error['error'], 'unreviewable_change')
            self.assertNotIn('snapshot', error)
        for flags in (['--reviewed', rows['new']], ['--revision', scan['revision']],
                      [*args, '--only-changes'], [*args, '--summary']):
            self.assertEqual(self.cli(*base, *flags, code=2)['error'], 'checkpoint_scope')
        self.assertEqual(self.cli('changes', '--client', 'codex', *args, code=2)['error'], 'checkpoint_scope')
        incomplete = self.base / 'incomplete.json'
        incomplete.write_text(json.dumps(scan), encoding='utf-8')
        self.assertEqual(self.cli('changes', *cmd, '--baseline', incomplete, *args, code=2)['error'],
                         'incomplete_baseline')
        main.write_text('# Maple\n再变\n# Cedar\n另一项\n', encoding='utf-8')
        self.assertEqual(self.cli(*base, *args, code=2)['error'], 'source_changed')

    def test_first_activity_checkpoint_starts_empty_and_preserves_unreviewed_items(self):
        folder = self.home / '.codex/memories/extensions/skysight/resources'
        folder.mkdir(parents=True)
        for name, body in [('a', 'maple-maintenance'), ('b', '乙'), ('c', '乙')]:
            (folder / (name + '.md')).write_text(body, encoding='utf-8')
        cmd = ['changes', '--client', 'codex', '--kind', 'activity', '--version', 'v1']
        scan = self.cli(*cmd)
        self.assertEqual(scan['excluded'], 1)
        one, other = sorted(scan['snapshot'])
        saved = self.cli(*cmd, '--reviewed', one, '--revision', scan['revision'])
        self.assertEqual(saved['snapshot'], {one: scan['snapshot'][one]})
        path = self.base / 'checkpoint.json'
        path.write_text(json.dumps(saved), encoding='utf-8')
        result = self.cli(*cmd, '--baseline', path)
        self.assertEqual(result['changes'], [dict(id=other, state='new')])
        self.assertFalse(result['scan_complete'])
        saved['scan_complete'] = True
        path.write_text(json.dumps(saved), encoding='utf-8')
        self.assertEqual(self.cli(*cmd, '--baseline', path, code=2)['error'], 'invalid_baseline')

    def test_checkpoint_rejects_unknown_coverage_and_same_title_as_excluded_group(self):
        script = self.base / 'read-codex/scripts/read.py'
        script.parent.mkdir(parents=True)
        item = dict(backend='file', version='v1', role='activity', source_ref='example.md',
                    content_sha256='a' * 64, mentions_thread=False)
        cmd = ['changes', '--client', 'codex', '--kind', 'activity', '--reader', script]
        for covered, warnings in [(False, []), (True, ['revision_unknown'])]:
            page = dict(object_type='memory', client='codex', action='check', warnings=warnings, has_more=False,
                        coverage=dict(total_items=1, scan_complete=covered, fingerprints=True),
                        next_offset=None, items=[item])
            script.write_text('print(' + repr(json.dumps(page)) + ')', encoding='utf-8')
            scan = self.cli(*cmd)
            self.assertFalse(scan['scan_complete'])
            error = self.cli(*cmd, '--reviewed', 'file:example.md', '--revision', scan['revision'], code=2)
            self.assertEqual(error['error'], 'incomplete_scan')
        main = self.home / '.codex/memories/MEMORY.md'
        main.write_text('# Maple\n旧\n# Maple\nmaple-maintenance\n', encoding='utf-8')
        cmd = ['changes', '--client', 'codex', '--kind', 'overview', '--version', 'v1']
        scan = self.cli(*cmd)
        name, = [k for k in scan['snapshot'] if k.startswith('group:')]
        error = self.cli(*cmd, '--reviewed', name, '--revision', scan['revision'], code=2)
        self.assertEqual(error['error'], 'unreviewable_change')

    def test_overview_fence_must_close_before_group_selection(self):
        main = self.home / '.codex/memories/MEMORY.md'
        main.write_text('# Task Group: 北港\n~~~md\n# Task Group: 南港\nDEMO_PRIVATE', encoding='utf-8')
        for call in [('changes', '--kind', 'overview'), ('reuse', '--path', main),
                     ('reuse', '--path', main, '--from-change', 'b' * 64)]:
            self.assertEqual(self.cli(*call, '--client', 'codex', code=2)['error'], 'unclosed_fence')

    def test_reordering_and_editing_one_of_several_same_title_groups(self):
        main = self.home / '.codex/memories/MEMORY.md'
        cmd = ['--client', 'codex', '--kind', 'overview', '--version', 'v1']
        parts = [f'# Task Group: 迁移\n业务 {i}\n' for i in range(5)]
        main.write_text(''.join(parts), encoding='utf-8')
        old, baseline = self.baseline(*cmd)
        main.write_text(''.join(reversed(parts)), encoding='utf-8')
        self.assertEqual(self.cli('changes', *cmd, '--baseline', old)['revision'], baseline['revision'])
        for n in (0, 2, 4):
            edited = parts.copy()
            edited[n] += '修订\n'
            main.write_text(''.join(reversed(edited)), encoding='utf-8')
            diff = self.cli('changes', *cmd, '--baseline', old, '--only-changes')
            self.assertEqual(diff['counts'], {'changed': 1, 'unchanged': 5}, n)
            row = diff['changes'][0]['sources'][0]
            self.assertIn(f'业务 {n}', self.reuse('--path', main, '--from-change',
                                              row['digest'])['documents'][0]['text'])

    def test_batch_reuse_deduplicates_stops_on_stale_item_and_binds_following_pages(self):
        main = self.home / '.codex/memories/MEMORY.md'
        short = '# Task Group: 北港\n短文'
        long = '# Task Group: 东港\n' + '验证' * 15000
        main.write_bytes((short + '\n' + long).encode())
        groups = self.cli('changes', '--client', 'codex', '--kind', 'overview')['snapshot']
        a, b = [v[0]['digest'] for k, v in groups.items() if k.startswith('group:')]
        sel = ['--path', main, '--from-change', a, '--from-change', b, '--from-change', a]
        page = self.reuse(*sel)
        self.assertEqual(len(page['documents']), 2)
        self.assertEqual(page['next_part'], 2)
        more = self.reuse(*sel, '--part', 2, '--revision', page['source_revision'])
        self.assertEqual(len(more['documents']), 1)
        self.assertIsNone(more['next_part'])
        merged = {}
        for doc in page['documents'] + more['documents']:
            k = doc['sources'][0]['digest']
            merged[k] = merged.get(k, '') + doc['text']
        self.assertEqual(set(merged.values()), {short, long})
        stale = self.reuse(*sel, '--from-change', 'b' * 64, code=2)
        self.assertNotIn('documents', stale)
        self.assertEqual(stale['error'], 'source_changed')
        self.assertEqual(self.reuse('--path', main, '--from-change', b, '--part', 2,
                                    '--revision', page['source_revision'], code=2)['error'], 'source_changed')

    def test_overview_discards_torn_pages_and_rejects_late_privacy_failure(self):
        script = self.base / 'read-codex/scripts/read.py'
        script.parent.mkdir(parents=True)
        main = self.home / '.codex/memories/MEMORY.md'
        item = dict(role='consolidated', source_ref=str(main), sha256='a' * 64,
                    text='DEMO_PRIVATE', text_offset=0, next_text_offset=12, text_chars=13)
        page = dict(object_type='memory', client='codex', action='read', warnings=[], has_more=False,
                    coverage=dict(total_items=1, scan_complete=True), items=[item])
        cmd = ['--reader', script, '--path', main, '--from-change', 'a' * 64]
        first = 'print(' + repr(json.dumps(page)) + ')\n'
        for patch in [None, {'sha256': 'b' * 64}, {'text_offset': 10}, {'text_chars': 16}]:
            last = dict(item, text='!', text_offset=12, next_text_offset=None)
            code = first
            if patch:
                last.update(patch)
                code += 'print(' + repr(json.dumps(dict(page, items=[last]))) + ')\n'
            script.write_text(code, encoding='utf-8')
            self.assertEqual(self.reuse(*cmd, code=2)['error'], 'incomplete_text')
        error = dict(client='codex', error='privacy_precheck_failed: DEMO_PRIVATE')
        script.write_text(first + 'print(' + repr(json.dumps(error)) + ')\nraise SystemExit(2)', encoding='utf-8')
        self.assertEqual(self.reuse(*cmd, code=2)['error'], 'privacy_precheck_failed')

    def test_changes_tracks_raw_and_conflicting_summary_without_coalescing(self):
        cmd = ['--client', 'codex']
        path, _ = self.baseline(*cmd)
        db_path = self.home / '.codex/memories_1.sqlite'
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("UPDATE stage1_outputs SET raw_memory='DEMO_PRIVATE'")
        delta = self.cli('changes', *cmd, '--baseline', path)
        self.assertEqual(delta['counts']['changed'], 1)
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("UPDATE stage1_outputs SET rollout_summary='DEMO_PRIVATE'")
        delta = self.cli('changes', *cmd, '--baseline', path)
        self.assertIn('summary_different', delta['warnings'])
        self.assertFalse(delta['scan_complete'])
        self.assertEqual(sum(r.get('comparison') == 'different'
                             for r in delta['snapshot']['thread:maple-report']), 2)
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute('DELETE FROM stage1_outputs')
        delta = self.cli('changes', *cmd, '--baseline', path)
        self.assertEqual(delta['counts']['less_evidence'], 1)

    def test_changes_native_equal_size_equal_mtime_and_separate_stores(self):
        base = self.home / '.claude/projects'
        for k in ('garden', 'river'):
            path = base / k / 'memory/rules.md'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'DEMO_PRIVATE_A')
        cmd = ['--client', 'claude']
        old, first = self.baseline(*cmd)
        self.assertEqual(first['tracked'], 2)
        stat = path.stat()
        path.write_bytes(b'DEMO_PRIVATE_B')
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        delta = self.cli('changes', *cmd, '--baseline', old, '--only-changes')
        self.assertEqual(delta['counts'], {'unchanged': 1, 'changed': 1})
        self.assertEqual(delta['changes'][0]['sources'][0]['ref'], str(path))
        self.assertFalse(self.log.exists())

    def test_changes_rejects_wrong_scope_broken_or_summary_baseline(self):
        cmd = ['--client', 'codex', '--source', 'file']
        old, first = self.baseline(*cmd)
        for extra in (['--project', 'unrelated'], ['--exclude-session', 'maple-report']):
            result = self.cli('changes', *cmd, *extra, '--baseline', old, code=2)
            self.assertEqual(result['error'], 'scope_changed')
        for args in (['--client', 'claude'], ['--client', 'codex', '--source', 'both'],
                     [*cmd, '--kind', 'sessions']):
            self.assertEqual(self.cli('changes', *args, '--baseline', old, code=2)['error'], 'scope_changed')
        first['snapshot'].clear()
        for baseline in [json.dumps(first), json.dumps(self.cli('changes', *cmd, '--summary')),
                         '{"snapshot":"DEMO_PRIVATE"', '[]']:
            old.write_text(baseline, encoding='utf-8')
            self.assertEqual(self.cli('changes', *cmd, '--baseline', old, code=2)['error'], 'invalid_baseline')
        self.assertEqual(self.cli('changes', *cmd, '--only-changes', code=2)['error'], 'baseline_required')

    def test_changes_session_activity_is_a_hint_not_an_extraction(self):
        rows = [dict(client='antigravity', session_id=str(i), id='m1', seq=1, role='user',
                     kind='message', text='DEMO_PRIVATE', timestamp=1700000000) for i in range(205)]
        self.jsonl(rows)
        cmd = ['--client', 'antigravity', '--kind', 'sessions', '--input', self.input,
               '--exclude-session', '11']
        old, first = self.baseline(*cmd)
        self.assertEqual((first['tracked'], first['excluded']), (204, 1))
        self.assertNotIn('session:11', first['snapshot'])
        self.jsonl([*rows, dict(rows[0], id='m2', seq=2), dict(rows[1], session_id='new')])
        delta = self.cli('changes', *cmd, '--baseline', old, '--only-changes')
        self.assertEqual(delta['counts'], {'no_activity_signal': 203, 'new': 1, 'activity': 1})
        self.assertEqual({r['id'] for r in delta['changes']}, {'session:0', 'session:new'})
        self.assertEqual(delta['model_calls'], 0)

    def test_changes_supplied_memory_both_backends_and_empty_snapshot(self):
        for client in CLIENTS:
            with self.subTest(client=client):
                path = self.jsonl([dict(client=client, id='aa', role='topic', text='DEMO_PRIVATE')])
                cmd = ['--client', client, '--input', path]
                old, first = self.baseline(*cmd)
                self.assertEqual(first['tracked'], 1)
                path.write_text('', encoding='utf-8')
                d = self.cli('changes', *cmd, '--baseline', old)
                self.assertEqual(d['counts'], {'not_observed': 1})
        path = self.base / 'supplied.db'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE reader_memory(client,id,thread_id,project,role,text)')
            db.execute("INSERT INTO reader_memory VALUES('zcode','aa',NULL,NULL,'topic','DEMO_PRIVATE_A')")
        cmd = ['--client', 'zcode', '--input', path]
        old, first = self.baseline(*cmd)
        self.assertEqual(first['snapshot']['record:aa'][0]['backend'], 'sqlite')
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE reader_memory SET text='DEMO_PRIVATE_B'")
        self.assertEqual(self.cli('changes', *cmd, '--baseline', old)['counts'], {'changed': 1})

    def test_changes_refuses_incomplete_pages_and_incompatible_reader(self):
        script = self.base / 'read-codex/scripts/read.py'
        script.parent.mkdir(parents=True)
        template = dict(object_type='memory', client='codex', action='check', warnings=[], has_more=False,
                        coverage=dict(total_items=2, scan_complete=True, fingerprints=True),
                        next_offset=None, items=[])
        for page, error in [(template, 'incomplete_inventory'),
                            (dict(template, has_more=True, next_offset=2), 'incomplete_inventory'),
                            (dict(template, coverage=dict(total_items=0)), 'incomplete_inventory'),
                            (dict(template, coverage=dict(total_items=0, scan_complete=True)), 'reader_incompatible')]:
            script.write_text('print(' + repr(json.dumps(page)) + ')', encoding='utf-8')
            result = self.cli('changes', '--client', 'codex', '--reader', script, code=2)
            self.assertEqual(result['error'], error)
            self.assertNotIn('snapshot', result)

    def test_changes_preserves_incomplete_baseline_and_prioritizes_late_preflight_error(self):
        file = self.home / '.codex/memories/rollout_summaries/maple-holiday.md'
        original = file.read_bytes()
        file.write_bytes(original.rstrip(b'\n'))
        cmd = ['--client', 'codex', '--source', 'file']
        old, first = self.baseline(*cmd)
        self.assertFalse(first['scan_complete'])
        self.assertIn('revision_unknown', first['warnings'])
        file.write_bytes(original)
        result = self.cli('changes', *cmd, '--baseline', old)
        self.assertFalse(result['baseline_scan_complete'])
        self.assertTrue(result['scan_complete'])
        self.assertEqual(result['counts']['unverified'], 1)
        self.assertEqual(result['privacy']['isolated'], 0)
        script = self.base / 'read-codex/scripts/read.py'
        script.parent.mkdir(parents=True)
        good = dict(object_type='memory', client='codex', action='check', warnings=[], has_more=True,
                    coverage=dict(total_items=2, scan_complete=False, fingerprints=True),
                    next_offset=1, items=[{'text': 'DEMO_PRIVATE'}])
        bad = dict(client='codex', error='privacy_precheck_failed: DEMO_PRIVATE')
        script.write_text('print(' + repr(json.dumps(good)) + ')\nprint(' + repr(json.dumps(bad))
                          + ')\nraise SystemExit(2)', encoding='utf-8')
        out = self.cli('changes', *cmd, '--reader', script, code=2)
        self.assertEqual(out['error'], 'privacy_precheck_failed')
        self.assertNotIn('snapshot', out)

    def test_changes_does_not_treat_project_reassignment_as_plain_file_move(self):
        rows = [dict(client='qodercn', id='one', project='west', role='topic', text='same')]
        path = self.jsonl(rows)
        cmd = ['--client', 'qodercn', '--input', path]
        old, result = self.baseline(*cmd)
        self.assertEqual(result['source'], 'file')
        self.jsonl([dict(rows[0], project='east')])
        delta = self.cli('changes', *cmd, '--baseline', old, '--only-changes')
        self.assertEqual(delta['changes'][0]['state'], 'project_changed')
        self.assertTrue(delta['baseline_scan_complete'])
        self.assertEqual(delta['conflicts'], 0)

    def test_changes_handles_disabled_source_and_ignores_its_prior_record(self):
        cmd = ['--client', 'codex', '--with-state']
        path, first = self.baseline(*cmd)
        self.assertIn('thread:maple-report', first['snapshot'])
        with closing(sqlite3.connect(self.home / '.codex/state_5.sqlite')) as db, db:
            db.execute("UPDATE threads SET memory_mode='polluted' WHERE id='maple-report'")
        delta = self.cli('changes', *cmd, '--baseline', path)
        self.assertEqual(delta['counts'], {'unchanged': 2})
        self.assertNotIn('maple-report', str(delta))
        self.assertEqual(delta['excluded'], 2)
        self.assertFalse(self.log.exists())

    def test_status_json_is_read_only_and_independent(self):
        missing = self.home / 'no-root'
        self.assertFalse(self.cli('status', '--root', missing, '--json', code=2)['ok'])
        self.assertFalse(missing.exists())
        p = self.home / '.agents/memory'
        p.mkdir(parents=True)
        (p / 'MEMORY.md').write_bytes(b'content')
        before = snapshot(self.home)
        r = self.cli('--root', p, 'status', '--json', '--summary')
        self.assertTrue(r['ok'] and r['memory'])
        self.assertNotIn('files', r)
        self.assertEqual((r['file_count'], r['bytes']), (1, 7))
        self.assertNotIn('portability', r)
        self.assertEqual(snapshot(self.home), before)

    def test_portable_status_diagnoses_only_requested_markdown(self):
        other = self.home / 'import'
        other.mkdir()
        (other / 'MEMORY.md').write_text('Maple at `C:/work/private-example`', encoding='utf-8')
        before = snapshot(self.home)
        report = self.cli('status', '--root', other, '--portable', '--summary', '--json')
        self.assertTrue(report['ok'])
        self.assertEqual(report['issues'], [])
        self.assertEqual(len(report['portability']), 1)
        self.assertIn('MEMORY.md', report['portability'][0])
        self.assertNotIn('private-example', str(report))
        self.assertNotIn('files', report)
        self.assertFalse(self.log.exists())
        self.assertEqual(snapshot(self.home), before)


if __name__ == '__main__':
    unittest.main()
