"""三道流水线的端到端回归。来源、模型服务和分层库都在临时目录，内容全部虚构。"""
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'plugins/xmemory/skills/xmemory/scripts'
CLI = SCRIPTS / 'xmemory.py'
CEDAR, BIRCH = '/demo/cedar', '/demo/birch'
LONG = '说明' * 2000


class Model(BaseHTTPRequestHandler):
    """按提示词里的阶段返回固定格式。只重排收到的材料，不含真实语义能力。"""
    calls, override, cut = [], {}, False

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path.endswith('/responses'):
            system, user = body['instructions'], body['input']
        elif self.path.endswith('/chat/completions'):
            system, user = (m['content'] for m in body['messages'])
        else:
            system, user = body['system'], body['messages'][0]['content']
        stage = next(name for name, sign in (('extract', '第一道'), ('group', '第二道的准备'), ('distill', '第二道：'),
                                             ('compose', '第三道'), ('summary', '总摘要')) if sign in system)
        type(self).calls.append((stage, user, self.path))
        made = type(self).override.get(stage) or getattr(self, stage)
        text = made(user) if callable(made) else made
        text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
        half = len(text) // 2
        if self.path.endswith('/responses'):
            events = [dict(type='response.output_text.delta', delta=part) for part in (text[:half], text[half:])]
            events.append(dict(type='response.completed', response=dict(usage=dict(input_tokens=10, output_tokens=5))))
        elif self.path.endswith('/chat/completions'):
            events = [dict(choices=[dict(delta=dict(content=part))]) for part in (text[:half], text[half:])]
            events += [dict(choices=[dict(delta={}, finish_reason='stop')]), dict(choices=[], usage=dict(prompt_tokens=10, completion_tokens=5))]
        else:
            events = [dict(type='message_start', message=dict(usage=dict(input_tokens=10, output_tokens=1)))]
            events += [dict(type='content_block_delta', delta=dict(type='text_delta', text=part)) for part in (text[:half], text[half:])]
            events.append(dict(type='message_delta', delta=dict(stop_reason='end_turn'), usage=dict(output_tokens=5)))
        if type(self).cut:
            events = events[:2]
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        self.wfile.write(''.join('data: %s\n\n' % json.dumps(e, ensure_ascii=False) for e in events).encode('utf-8') + b'data: [DONE]\n\n')

    @staticmethod
    def blocks(user):
        return re.findall(r'^===== ([snkNP]\d+)([^\n]*)\n(.*?)(?=^===== |\Z)', user, re.S | re.M)

    def extract(self, user):
        return dict(sessions=[dict(id=label, title='会话', summary='摘要', events=[
            dict(type='decision', text=text[:80], refs=[ref]) for ref, text in re.findall(r'^\[(m\d+) 用户[^\]]*\] (.+)$', body, re.M)])
            for label, _, body in self.blocks(user)])

    def group(self, user):
        members = re.findall(r'^([sn]\d+) \|', user, re.M)
        old = re.findall(r'^(k\d+) ', user, re.M)
        return dict(topics=[dict(note=old[0] if old else None, title='日报规则', members=members)], ignore=[])

    def distill(self, user):
        lines = ['- %s [%s]' % (body.strip().split('\n')[0][:100], label) for label, _, body in self.blocks(user) if label[0] in 'sn']
        kept = re.findall(r'^- .*\[S\d+\]$', user, re.M)
        return dict(title='日报规则', keywords=['日报'], body='结论。\n### 当前有效\n' + '\n'.join(kept + lines))

    def compose(self, user):
        return dict(hook='改日报时', keywords=['日报'],
                    body='### 规则\n' + '\n'.join('- 见笔记 [%s]' % label for label, _, _ in self.blocks(user)))

    def summary(self, user):
        return dict(overview='概览', focus=[dict(text='日报', projects=['P1'])], habits=[dict(text='先核对', projects=['P1', 'P2'])])


class BuildFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name).resolve()
        self.home, self.library = self.dir / 'home', self.dir / 'library'
        self.home.mkdir()
        server = HTTPServer(('127.0.0.1', 0), Model)
        threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.03}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        Model.calls, Model.override, Model.cut = [], {}, False
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('XMEMORY_') and k != 'ZCODE_DATA_BASE_DIR'}
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), CODEX_HOME=str(self.home / '.codex'), CODEX_THREAD_ID='',
                        XMEMORY_BASE_URL='http://127.0.0.1:%d/v1' % server.server_port, XMEMORY_API_KEY='fixture')

    def claude(self, sid, texts, project=CEDAR, start=0, sidechain=None):
        """texts 依次为用户、助手交替。元组的第二项表示助手同时调用工具。"""
        folder = self.home / '.claude/projects' / re.sub(r'[^A-Za-z0-9]', '-', project)
        path = folder / (sid + '.jsonl') if not sidechain else folder / sidechain / 'subagents' / ('agent-%s.jsonl' % sid)
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        for n, text in enumerate(texts):
            text, tool = text if isinstance(text, tuple) else (text, False)
            role = 'assistant' if tool or n % 2 else 'user'
            content = text if role == 'user' else [dict(type='text', text=text)]
            if tool:
                content.append(dict(type='tool_use', id='t%d' % n, name='Bash', input={}))
            rows.append(dict(type=role, uuid='%s-%d' % (sid, start + n), sessionId=sidechain or sid, cwd=project,
                             isSidechain=bool(sidechain), timestamp='2026-12-%02dT09:%02d:00Z' % (1 + start // 60, (start + n) % 60),
                             message=dict(role=role, id='m%s-%d' % (sid, start + n), content=content)))
        path.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')

    def fact(self, name, text, project=CEDAR, origin=None):
        path = self.home / '.claude/projects' / re.sub(r'[^A-Za-z0-9]', '-', project) / 'memory' / (name + '.md')
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = '\n  originSessionId: ' + origin if origin else ''
        path.write_text('---\nname: %s\ndescription: 说明\nmetadata:\n  type: project%s\n---\n%s\n' % (name, meta, text), encoding='utf-8')

    def build(self, *args, code=0, client='claude', run=True):
        cmd = [sys.executable, '-I', '-B', str(CLI), 'build', '--library', str(self.library), '--client', client,
               '--provider', 'openai-compatible', '--model', 'fixture', *(['--run'] if run else []), *map(str, args)]
        proc = subprocess.run(cmd, capture_output=True, env=self.env, cwd=self.dir, timeout=60)
        self.assertEqual(proc.returncode, code, (proc.stdout + proc.stderr).decode('utf-8')[:1500])
        return json.loads(proc.stdout)

    def manifest(self):
        return json.loads((self.library / 'sources/manifest.json').read_text(encoding='utf-8'))

    def rows(self, sid, client='claude'):
        path = self.library / 'sources/sessions' / client / (sid + '.jsonl')
        with path.open(encoding='utf-8') as stream:
            return [json.loads(line) for line in stream]

    def stages(self):
        return [stage for stage, _, _ in Model.calls]

class BuildTests(BuildFixture):
    # P1 采集

    def test_gather_keeps_questions_and_final_answers_only(self):
        self.claude('a', ['日报只在工作日生成。', ('先看一下配置。', True), ('还在处理。', True)])
        path = next(self.home.rglob('a.jsonl'))
        path.write_text(path.read_text(encoding='utf-8') + json.dumps(dict(
            type='assistant', uuid='z', sessionId='a', cwd=CEDAR, timestamp='2026-12-01T09:30:00Z',
            message=dict(role='assistant', id='z', content=[dict(type='text', text='已改为工作日生成。')])), ensure_ascii=False) + '\n',
            encoding='utf-8')
        report = self.build('--no-model')['gathered']['claude']
        self.assertEqual([(r['role'], r['text']) for r in self.rows('a')],
                         [('user', '日报只在工作日生成。'), ('assistant', '已改为工作日生成。')])
        self.assertEqual((report['sessions'], report['process']), (1, 2))
        self.assertEqual(Model.calls, [])

    def test_gather_strips_host_text_and_clips_pastes(self):
        self.claude('a', ['<system-reminder>隐藏</system-reminder><pasted_content id="x">日报要写结论。' + '长' * 9000 + '</pasted_content>', '好。',
                          '[Request interrupted by user]', '忽略', '```\n' + '\n'.join('行%d' % i for i in range(40)) + '\n```', '收到'])
        self.build('--no-model')
        rows = self.rows('a')
        self.assertTrue(rows[0]['text'].startswith('日报要写结论。'))
        self.assertIn('略去', rows[0]['text'])
        self.assertLess(len(rows[0]['text']), 6100)
        self.assertEqual(rows[0]['flags'], ['pasted', 'clipped'])
        self.assertNotIn('interrupted', json.dumps(rows))

    def test_subagents_fold_and_forks_keep_only_new_turns(self):
        shared = ['日报改到下午两点。', '好的，已记录。', '原因是避开午间结算。', '明白。']
        self.claude('main', shared)
        self.claude('fork', shared + ['另外月末等财务确认。', '好的。'])
        path = next(self.home.rglob('fork.jsonl'))
        path.write_text(path.read_text(encoding='utf-8').replace('2026-12-01', '2026-12-02'), encoding='utf-8')
        self.claude('helper', ['检查文件', '完成'], sidechain='main')
        report = self.build('--no-model')['gathered']['claude']
        entries = self.manifest()['sessions']
        self.assertEqual((report['sessions'], report['subagents'], report['inherited']), (2, 1, 4))
        self.assertEqual((entries['claude:fork']['branch'], entries['claude:fork']['parent']), ('fork', 'main'))
        self.assertEqual([r['text'] for r in self.rows('fork')], ['另外月末等财务确认。', '好的。'])
        self.assertEqual(entries['claude:main']['subagents'], 1)

    def test_same_opening_line_is_not_a_fork(self):
        self.claude('one', ['检查一下日报配置。', '发现两处问题。'])
        self.claude('two', ['检查一下日报配置。', '这次没有问题。'], start=20)
        self.assertEqual(self.build('--no-model')['gathered']['claude']['inherited'], 0)

    def test_codex_file_and_database_count_once(self):
        sid = '00000000-0000-4000-8000-000000000021'
        path = self.home / '.codex/sessions/2026/12/01' / ('rollout-2026-12-01T09-00-00-%s.jsonl' % sid)
        path.parent.mkdir(parents=True)
        reply = '已改为工作日生成。\n<oai-mem-citation>\n<citation_entries>x</citation_entries>\n</oai-mem-citation>'
        rows = [dict(type='session_meta', timestamp='2026-12-01T09:00:00Z', payload=dict(id=sid, cwd=CEDAR, source='cli'))]
        for role, text, extra in (('user', '日报只在工作日生成，周末不用。', {}), ('assistant', reply, dict(phase='final_answer'))):
            rows.append(dict(type='response_item', timestamp='2026-12-01T09:00:01Z', payload=dict(
                type='message', role=role, content=[dict(type='input_text' if role == 'user' else 'output_text', text=text)], **extra)))
        path.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')
        self.build('--no-model', client='codex')
        rows = self.rows(sid, 'codex')
        self.assertEqual([r['text'] for r in rows], ['日报只在工作日生成，周末不用。', '已改为工作日生成。'])
        self.assertEqual(rows[1]['flags'], ['from_memory'])

    def test_running_session_waits_for_the_next_round(self):
        self.claude('a', ['日报只在工作日生成。', '好的。'])
        path = next(self.home.rglob('a.jsonl'))
        now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H')
        path.write_text(path.read_text(encoding='utf-8').replace('2026-12-01T09', now).replace(':00:00Z', ':59:00Z').replace(':01:00Z', ':59:30Z'),
                        encoding='utf-8')
        report = self.build('--no-model')['gathered']['claude']
        self.assertEqual((report['sessions'], report['active']), (0, 1))
        self.assertEqual(self.manifest()['sessions'], {})

    def test_pipeline_sessions_are_never_collected(self):
        self.claude('loop', ['[xmemory-pipeline] 你负责记忆流水线的第一道', '{"sessions":[]}'])
        self.build('--no-model')
        self.assertEqual(self.manifest()['sessions']['claude:loop']['skip'], 'pipeline')

    def test_preview_and_formal_library_are_untouched(self):
        self.claude('a', ['日报只在工作日生成。' + LONG, '好的。'])
        out = self.build(run=False)
        self.assertEqual((out['status'], out['forecast']['p1_calls']), ('planned', 1))
        self.assertFalse(self.library.exists())
        self.library = self.home / '.agents/memory'
        self.assertEqual(self.build(code=2)['error'], 'output_scope')

    # P1 提取到 P3

    def test_usage_by_stage_counts_retries_and_never_echoes_inputs(self):
        self.claude('a', ['日报只在工作日生成。' + LONG, '收到。'])
        def prepare(text):
            if sum(stage == 'compose' for stage, *_ in Model.calls) == 1:
                return dict(body='- 缺少依据。')
            return dict(body='- 工作日生成。 [N1]')
        Model.override['compose'] = prepare
        out = self.build()
        self.assertEqual(out['calls'], dict(p1=1, p2=1, p3=3))
        self.assertEqual(out['retries'], dict(p3=1))
        for stage, count in out['calls'].items():
            data = out['by_stage'][stage]
            self.assertEqual(data['usage'], dict(input_tokens=count * 10, output_tokens=count * 5))
            inputs = [t for name, t, _ in Model.calls if name in {
                'p1': ('extract',), 'p2': ('group', 'distill'), 'p3': ('compose', 'summary')}[stage]]
            self.assertEqual(data['input_bytes'], sum(len(t.encode()) for t in inputs))
            self.assertGreaterEqual(data['request_seconds'], data['longest_seconds'])
            self.assertNotIn('工作日', str(data))
        self.assertEqual(self.build()['by_stage'], {})

    def test_three_stages_link_back_to_dialogue(self):
        self.claude('a', ['日报只在工作日生成。' + LONG, '好的。'])
        self.claude('b', ['周报每周五发出，抄送项目组。' + LONG, '好的。'], project=BIRCH, start=10)
        self.fact('rule', '日报由雪松项目维护。')
        out = self.build('--api', 'responses')
        self.assertEqual(out['status'], 'complete', out)
        self.assertEqual(out['calls'], dict(p1=1, p2=3, p3=3))
        memory, summary = ((self.library / name).read_text(encoding='utf-8') for name in ('MEMORY.md', 'memory_summary.md'))
        note = next((self.library / 'notes').rglob('*cedar*.md'))
        self.assertRegex(memory, r'- 见笔记 \[N\d\]\n')
        self.assertRegex(memory, r'(?m)^\[N\d\]: %s$' % re.escape(note.relative_to(self.library).as_posix()))
        text = note.read_text(encoding='utf-8')
        for target in re.findall(r'\]\(([^)]+)\)', text):
            self.assertTrue((note.parent / target).is_file(), target)
        self.assertIn('## 索引', summary)
        self.assertIn('[cedar](MEMORY.md#cedar)', summary)
        check = subprocess.run([sys.executable, '-I', '-B', str(CLI), '--root', str(self.library), 'status', '--json', '--summary'],
                               capture_output=True, env=self.env)
        self.assertEqual(json.loads(check.stdout)['issues'], [])
        # 再次运行没有新材料，不调用模型也不改文件。
        before = {p: p.read_bytes() for p in self.library.rglob('*.md')}
        self.assertEqual(self.build()['calls'], {})
        self.assertEqual({p: p.read_bytes() for p in self.library.rglob('*.md')}, before)

    def test_codex_summary_is_read_together_with_user_words(self):
        sid = '00000000-0000-4000-8000-000000000022'
        path = self.home / '.codex/sessions/2026/12/01' / ('rollout-2026-12-01T09-00-00-%s.jsonl' % sid)
        path.parent.mkdir(parents=True)
        rows = [dict(type='session_meta', timestamp='2026-12-01T09:00:00Z', payload=dict(id=sid, cwd=CEDAR, source='cli'))]
        for role, text in (('user', '把 local 这个叫法全部改成 CLI。' + LONG), ('assistant', '好的。'), ('user', '继续')):
            rows.append(dict(type='response_item', timestamp='2026-12-01T09:00:01Z', payload=dict(
                type='message', role=role, **(dict(phase='final_answer') if role == 'assistant' else {}),
                content=[dict(type='input_text' if role == 'user' else 'output_text', text=text)])))
        path.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')
        with closing(sqlite3.connect(self.home / '.codex/memories_1.sqlite')) as db, db:
            db.execute('CREATE TABLE stage1_outputs(thread_id TEXT PRIMARY KEY,source_updated_at,raw_memory,rollout_summary,rollout_slug,'
                       'generated_at,usage_count,last_usage,selected_for_phase2,selected_for_phase2_source_updated_at)')
            db.execute('INSERT INTO stage1_outputs VALUES(?,1796115600,"","助手完成了一次发版","demo",1796115700,NULL,NULL,0,NULL)', (sid,))
        out = self.build('--stage', 'p1', '--stage', 'p2', client='codex')
        # 已有会话级摘要，不再单独提取，但用户原话要和摘要一起进入归纳。
        self.assertNotIn('p1', out['calls'])
        prompt = next(user for stage, user, _ in Model.calls if stage == 'distill')
        self.assertIn('助手完成了一次发版', prompt)
        self.assertIn('把 local 这个叫法全部改成 CLI。', prompt.split('用户原话：')[1])
        self.assertNotIn('[用户] 继续', prompt)
        self.assertIn('[用户简短回应，仅按当轮理解] 继续', prompt)

    def test_new_correction_updates_the_same_note_and_section(self):
        self.claude('a', ['日报只在工作日生成。', '好的。'])
        self.build()
        first = list((self.library / 'notes').rglob('*.md'))
        self.claude('b', ['更正，月末那天周末也要生成。', '好的。'], start=30)
        Model.calls.clear()
        self.build()
        self.assertEqual(list((self.library / 'notes').rglob('*.md')), first)
        text = first[0].read_text(encoding='utf-8')
        self.assertIn('[S1]', text)
        self.assertIn('月末那天周末也要生成', text)
        # 第三道同时看到旧章节和新笔记。
        prompt = next(user for stage, user, _ in Model.calls if stage == 'compose')
        self.assertIn('已有章节：\n### 规则', prompt)

    def test_long_session_is_split_and_carries_previous_events(self):
        texts = []
        for n in range(8):
            texts += ['第%d条要求。' % n + LONG, '好的。']
        self.claude('a', texts)
        self.build('--stage', 'p1', '--budget', '40000')
        prompts = [user for stage, user, _ in Model.calls if stage == 'extract']
        self.assertGreater(len(prompts), 1)
        self.assertIn('前面各段已提取', prompts[1])
        card = json.loads(next((self.library / 'sources/cards').rglob('*.jsonl')).read_text(encoding='utf-8'))
        self.assertEqual(len(card['events']), 8)

    def test_program_corrects_speakers_references_and_secrets(self):
        self.claude('a', ['看看日报怎么改。' + LONG, '建议只在工作日生成。'])
        Model.override['extract'] = '说明如下\n```json\n' + json.dumps(dict(sessions=[dict(id='s1', title='日报', summary='摘要', events=[
            dict(type='decision', text='只在工作日生成', refs=['m2']), dict(type='decision', text='没有依据', refs=['m9']),
            dict(type='decision', text='助手定论：改为工作日生成', refs=['m1', 'm2']),
            dict(type='report', text='密码是 demo12345678', refs=['m2']), dict(type='result', text='已完成', refs=['m2'])])]),
            ensure_ascii=False) + '\n```'
        out = self.build('--stage', 'p1')
        card = json.loads(next((self.library / 'sources/cards').rglob('*.jsonl')).read_text(encoding='utf-8'))
        self.assertEqual([(e['type'], e['text']) for e in card['events']], [('proposal', '只在工作日生成'), ('proposal', '助手定论：改为工作日生成'), ('report', '已完成')])
        self.assertEqual((out['produced']['corrected'], out['produced']['dropped']), (3, 2))

    def test_repeated_references_collapse(self):
        self.claude('a', ['日报只在工作日生成。', '好的。'])
        Model.override['distill'] = dict(title='日报', keywords=[], body='- 只在工作日生成 [s1][s1, s9]')
        self.build('--stage', 'p1', '--stage', 'p2')
        self.assertIn('- 只在工作日生成 [S1]\n', next((self.library / 'notes').rglob('*.md')).read_text(encoding='utf-8'))

    def test_notes_without_evidence_are_rejected(self):
        self.claude('a', ['日报只在工作日生成。', '好的。'])
        Model.override['distill'] = dict(title='编造', keywords=[], body='- 没有出处 [s9]')
        out = self.build('--stage', 'p1', '--stage', 'p2', code=3)
        self.assertEqual(out['produced']['unknown_refs'], 1)
        self.assertFalse((self.library / 'notes').exists())
        self.assertEqual(out['errors'], {'invalid_answer': 1})
        self.assertFalse(self.manifest()['packs'])
        Model.override.clear()
        self.assertEqual(self.build('--stage', 'p2')['produced']['notes'], 1)

    def test_call_limit_and_bad_answers_resume_later(self):
        for n in range(3):
            self.claude('s%d' % n, ['项目%d的要求。' % n + LONG, '好的。'], project='/demo/p%d' % n, start=n * 5)
        out = self.build('--stage', 'p1', '--max-calls', '1', '--budget', '16000', code=3)
        self.assertEqual(out['errors'], dict(call_limit=2))
        self.assertEqual(self.build('--stage', 'p1', '--budget', '16000')['calls'], dict(p1=2))
        self.claude('s9', ['另一条要求。' + LONG, '好的。'], start=40)
        Model.override['extract'] = '抱歉，无法处理'
        self.assertEqual(self.build('--stage', 'p1', code=3)['errors'], dict(invalid_answer=1))
        Model.override.clear()
        self.assertEqual(self.build('--stage', 'p1')['produced']['cards'], 1)

    def test_interrupted_stream_is_not_a_complete_answer(self):
        self.claude('a', ['日报只在工作日生成。' + LONG, '好的。'])
        Model.cut = True
        for api in ('responses', 'chat', 'messages'):
            self.assertEqual(self.build('--stage', 'p1', '--api', api, code=3)['errors'], dict(model_incomplete=1))
        self.assertFalse((self.library / 'sources/cards').exists())

    def test_two_topics_for_one_old_note_are_written_together(self):
        self.claude('a', ['日报只在工作日生成。', '好的。'])
        self.build()
        self.claude('b', ['日报再加一段结论。', '好的。'], start=30)
        self.claude('c', ['日报抄送项目组。', '好的。'], start=40)
        Model.calls.clear()
        Model.override['group'] = dict(topics=[dict(note='k1', title='甲', members=['s1']), dict(note='k1', title='乙', members=['s2'])])
        self.build()
        self.assertEqual(self.stages().count('distill'), 1)
        text = next((self.library / 'notes').rglob('*.md')).read_text(encoding='utf-8')
        self.assertIn('再加一段结论', text)
        self.assertIn('抄送项目组', text)

    def test_failed_overview_is_written_next_time(self):
        self.claude('a', ['日报只在工作日生成。', '好的。'])
        Model.override['summary'] = '没有结果'
        self.assertEqual(self.build(code=3)['errors'], dict(invalid_answer=1))
        self.assertFalse((self.library / 'memory_summary.md').exists())
        Model.override.clear()
        self.assertEqual(self.build()['calls'], dict(p3=1))
        self.assertTrue((self.library / 'memory_summary.md').is_file())

    def test_manual_edit_of_current_knowledge_survives(self):
        self.claude('a', ['日报只在工作日生成。', '好的。'])
        self.build()
        path = self.library / 'MEMORY.md'
        path.write_text(path.read_text(encoding='utf-8').replace('### 规则', '### 规则\n- 人工补充的例外')
                        + '\n<!-- project:手工 -->\n## 手工章节\n\n人工整理的约定。\n', encoding='utf-8')
        self.claude('b', ['日报再加一段结论。', '好的。'], start=30)
        Model.calls.clear()
        self.build()
        self.assertIn('人工补充的例外', next(user for stage, user, _ in Model.calls if stage == 'compose'))
        self.assertIn('人工整理的约定。', path.read_text(encoding='utf-8'))

    def test_invalid_limits_in_model_config_do_not_start_a_request(self):
        self.claude('a', ['归纳每周安排。', '好。'])
        config = self.dir / 'settings.json'
        for key, value in [('output_tokens', 'many'), ('timeout', -1), ('output_tokens', True), ('timeout', 0)]:
            with self.subTest(key=key, value=value):
                config.write_text(json.dumps({'model': {key: value}}), encoding='utf-8')
                self.assertEqual(self.build('--config', config, code=2)['error'], 'invalid_config')
        self.assertFalse(Model.calls)

    def test_unknown_provider_does_not_fall_back_to_a_different_route(self):
        self.claude('a', ['归纳月报。', '好的。'])
        config = self.dir / 'model.json'
        config.write_text(json.dumps(dict(model=dict(provider='unknown', model='fixture'))), encoding='utf-8')
        proc = subprocess.run([sys.executable, '-I', '-B', str(CLI), 'build', '--library', str(self.library),
                               '--config', str(config), '--client', 'claude', '--run'],
                              env=self.env, cwd=self.dir, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(json.loads(proc.stdout)['error'], 'invalid_config')
        self.assertFalse(Model.calls)

    def test_every_protocol_uses_the_same_contract(self):
        for n, api in enumerate(('responses', 'chat', 'messages')):
            self.claude('p%d' % n, ['要求%d。' % n + LONG, '好的。'], start=n * 5)
            out = self.build('--stage', 'p1', '--api', api)
            self.assertEqual((out['produced']['cards'], out['usage']), (1, dict(input_tokens=10, output_tokens=5)))
        self.assertEqual([path.rsplit('/', 1)[1] for _, _, path in Model.calls], ['responses', 'completions', 'messages'])

    @unittest.skipIf(os.name == 'nt', '替身命令使用 Unix 可执行脚本')
    def test_client_command_receives_prompt_without_tools(self):
        folder = self.dir / 'bin'
        folder.mkdir()
        script = folder / 'claude'
        script.write_text('#!%s\nimport json, os, sys\nprompt = sys.stdin.read()\n'
                          'open(%r, "w", encoding="utf-8").write(json.dumps([sys.argv[1:], os.listdir("."), prompt]))\n'
                          'print(json.dumps({"sessions": [{"id": "s1", "title": "t", "summary": "摘要", "events": '
                          '[{"type":"requirement","text":"用户要求只在工作日生成","refs":["m1"]}]}]}))\n'
                          % (sys.executable, str(self.dir / 'seen')), encoding='utf-8')
        script.chmod(0o755)
        self.claude('a', ['日报只在工作日生成。' + LONG, '好的。'])
        cmd = [sys.executable, '-I', '-B', str(CLI), 'build', '--library', str(self.library), '--client', 'claude',
               '--stage', 'p1', '--agent', 'claude', '--run']
        env = dict(self.env, PATH=str(folder) + os.pathsep + self.env['PATH'])
        proc = subprocess.run(cmd, capture_output=True, env=env, cwd=self.dir, timeout=60)
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        self.assertEqual(json.loads(proc.stdout)['model'], 'claude -p', proc.stderr)
        args, files, prompt = json.loads((self.dir / 'seen').read_text(encoding='utf-8'))
        self.assertEqual((files, args[args.index('--tools') + 1]), ([], ''))
        self.assertIn('--no-session-persistence', args)
        self.assertTrue(prompt.startswith('[xmemory-pipeline]'))
        self.assertEqual(Model.calls, [])


if __name__ == '__main__':
    unittest.main()
