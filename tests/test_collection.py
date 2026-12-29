"""独立脚本、时间窗口和恢复行为。只用合成输入与本地替身。"""
from contextlib import closing
from datetime import datetime, timezone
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
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / 'plugins/xmemory/skills/xmemory/scripts/xmemory.py'
THREAD = '00000000-0000-4000-8000-000000000013'
RUNNER = """
from pathlib import Path
import json, sys
log=Path(sys.argv[1])
obj=json.load(sys.stdin.buffer)
with log.open('a',encoding='utf-8') as f: f.write(json.dumps(obj)+'\\n')
if len(log.read_text(encoding='utf-8').splitlines())==int(sys.argv[2]):sys.exit(7)
print(json.dumps(dict(basis=obj['answer_template']['basis'],items=[
 dict(ref=m['ref'],kind='condition') for m in obj['messages'] if m['text']!='忽略'])) )
"""

HISTORY = """
CREATE TABLE thread_items(thread_id,turn_id,item_id,rollout_ordinal,created_at_ms,item_json);
CREATE TABLE thread_history_projection_state(thread_id PRIMARY KEY,next_rollout_byte_offset);
INSERT INTO thread_history_projection_state VALUES ('%s', 900);
""" % THREAD


class CollectTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name).resolve()
        self.home = self.dir / 'home'
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        CODEX_HOME=str(self.home / '.codex'), CODEX_THREAD_ID='active')
        self.env = {k: v for k, v in self.env.items() if not k.startswith('XMEMORY_')}
        self.input = self.dir / 'sample.jsonl'
        self.state = self.dir / 'private'
        self.log = self.dir / 'calls'
        self.runner = self.dir / 'runner.py'
        self.runner.write_text(RUNNER, encoding='utf-8')
        self.args = ['collect', '--client', 'antigravity', '--kind', 'sessions',
                     '--input', self.input, '--state-dir', self.state]
        self.write(['初始决定'])

    def write(self, texts, times=None, session='sample'):
        rows = [dict(client='antigravity', session_id=session, seq=i, id='r'+str(i),
                     role='user', kind='message', text=text, timestamp=times[i] if times else 1000+i)
                for i, text in enumerate(texts)]
        self.input.write_text(''.join(json.dumps(r, ensure_ascii=False)+'\n' for r in rows),encoding='utf-8')

    def run_cli(self, *cmd, code=0, data=b'', entry=CLI):
        p = subprocess.run([sys.executable, '-I', '-B', str(entry), *map(str, cmd)], input=data,
                           capture_output=True, env=self.env, cwd=self.dir, timeout=40)
        self.assertEqual(p.returncode, code, (p.stderr+p.stdout)[:500])
        self.assertNotIn(b'PRIVATE_FIXTURE', p.stdout+p.stderr)
        return json.loads(p.stdout)

    def invoke(self, *args, code=0, fail=0):
        return self.run_cli(*self.args, '--runner', sys.executable, '--runner-arg=-I', '--runner-arg=-B',
                            '--runner-arg', self.runner, '--runner-arg', self.log, '--runner-arg', fail,
                            *args, code=code)

    def sent(self):
        return [[m['text'] for m in json.loads(line)['messages']]
                for line in self.log.read_text(encoding='utf-8').splitlines()]

    def claude_install(self):
        # 独立技能的 read.py 在两版中相同。让旧副本像 0.10.0 一样忽略插话，再原位换回配套实现。
        skills = self.dir / 'skills'
        runtime = skills / 'xmemory/scripts'
        reader = skills / 'read-claude/scripts'
        shutil.copytree(CLI.parent, runtime)
        shutil.copytree(ROOT / 'plugins/client-readers/skills/read-claude/scripts', reader)
        module = reader / 'client_readers/clients/claude.py'
        original = module.read_bytes()

        def select(legacy=False):
            override = b"\ndef attachment_kind(row):\n    return 'metadata'\n" if legacy else b''
            module.write_bytes(original + override)

        select(legacy=True)
        return runtime / 'xmemory.py', select

    def queued_session(self, sid, *, only=False, notification=False, duplicate=False):
        path = self.home / '.claude/projects/-demo-cedar' / (sid + '.jsonl')
        path.parent.mkdir(parents=True, exist_ok=True)
        common = dict(cwd='/demo/cedar', sessionId=sid)
        stamp = '2026-12-01T09:01:00Z'
        origin = 'task-notification' if notification else 'human'
        queue = dict(type='queued_command', humanTurn=True, origin=dict(kind=origin), commandMode='prompt',
                     prompt='先别发。', source_uuid='pause', timestamp=stamp)
        rows = [] if only else [dict(common, type='user', uuid='permit', timestamp='2026-12-01T09:00:00Z',
                                    message=dict(role='user', content='允许自动发送日报。'))]
        rows.append(dict(common, type='attachment', uuid='delivery', renderedRole='system', timestamp=stamp,
                         attachment=queue))
        if duplicate:
            rows.append(dict(common, type='user', uuid='pause', timestamp=stamp, message=dict(role='user', content=queue['prompt'])))
        rows.append(dict(common, type='assistant', uuid='reply', timestamp='2026-12-01T09:02:00Z',
                         message=dict(role='assistant', content='收到。')))
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        return path

    def test_build_rechecks_skipped_claude_sessions_after_a_reader_upgrade(self):
        cli, upgrade = self.claude_install()
        self.queued_session('only', only=True)
        self.queued_session('notice', only=True, notification=True)
        self.queued_session('copy', duplicate=True)
        self.queued_session('stable', notification=True)
        library = self.dir / 'library'
        args = ['build', '--client', 'claude', '--sessions-only', '--library', library, '--no-model']
        manifest = library / 'sources/manifest.json'
        self.assertEqual(self.run_cli(*args, '--run', entry=cli)['gathered']['claude']['skipped'], {'no_user': 2})
        before = manifest.read_bytes()
        old = json.loads(before)['sessions']
        stable = library / old['claude:stable']['file']
        initial = stable.read_bytes(), stable.stat().st_mtime_ns
        upgrade()
        self.run_cli(*args, entry=cli)
        self.assertEqual(manifest.read_bytes(), before)
        self.run_cli(*args, '--run', '--exclude-session', 'only', entry=cli)
        self.assertEqual(json.loads(manifest.read_bytes())['sessions']['claude:only'], old['claude:only'])
        self.assertEqual((stable.read_bytes(), stable.stat().st_mtime_ns), initial)
        self.run_cli(*args, '--run', entry=cli)
        sessions = json.loads(manifest.read_bytes())['sessions']
        self.assertIsNone(sessions['claude:only']['skip'])
        self.assertEqual(sessions['claude:notice']['skip'], 'no_user')
        for sid in ('only', 'copy'):
            rows = (library / sessions['claude:' + sid]['file']).read_text(encoding='utf-8').splitlines()
            self.assertEqual([json.loads(line)['text'] for line in rows].count('先别发。'), 1)
        self.assertEqual(self.run_cli(*args, '--run', entry=cli)['gathered']['claude']['unchanged'], 4)

    def test_less_capable_reader_cannot_erase_a_verified_interruption(self):
        cli, select = self.claude_install()
        original = self.queued_session('daily')
        library = self.dir / 'library'
        args = ['build', '--client', 'claude', '--sessions-only', '--library', library, '--no-model', '--run']
        select()
        self.run_cli(*args, entry=cli)
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in library.rglob('*') if p.is_file()}
        select(legacy=True)
        failed = self.run_cli(*args, entry=cli, code=3)
        self.assertEqual(failed['errors'], {'reader_incompatible': 1})
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in before})
        select()
        self.assertEqual(self.run_cli(*args, entry=cli)['gathered']['claude']['unchanged'], 1)
        # 真正改过原件时应按新材料采集。
        rows = [line for line in original.read_bytes().splitlines() if json.loads(line)['type'] != 'attachment']
        original.write_bytes(b'\n'.join(rows) + b'\n')
        self.assertEqual(self.run_cli(*args, entry=cli)['gathered']['claude']['sessions'], 1)
        self.assertNotIn('先别发。', (library / 'sources/sessions/claude/daily.jsonl').read_text(encoding='utf-8'))

    def test_reader_downgrade_cannot_hide_the_only_message_inside_the_window(self):
        cli, select = self.claude_install()
        path = self.queued_session('pause')
        library = self.dir / 'library'
        args = ['build', '--client', 'claude', '--sessions-only', '--no-model', '--library', library,
                '--since', '2026-12-01T09:00:30Z', '--until']
        end = '2026-12-01T09:01:30Z'
        select()
        self.assertEqual(self.run_cli(*args, end, '--run', entry=cli)['next_stage'], 'p2')
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in library.rglob('*') if p.is_file()}
        select(legacy=True)
        for flags in ([], ['--run']):
            failed = self.run_cli(*args, end, *flags, entry=cli, code=3)
            self.assertEqual((failed['coverage'], failed['next_stage']), ('partial', 'p1'))
            self.assertEqual(failed['errors'], {'reader_incompatible': 1})
            self.assertNotIn('outside_window', failed['gathered']['claude']['skipped'])
        narrow = self.run_cli(*args, '2026-12-01T09:01:00Z', '--run', entry=cli)
        self.assertEqual(narrow['gathered']['claude']['skipped'], {'window_conflict': 1})
        select()
        back = self.run_cli(*args, end, '--run', entry=cli)
        self.assertEqual((back['next_stage'], back['gathered']['claude']['unchanged']), ('p2', 1))
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in before})
        select(legacy=True)
        rows = [line for line in path.read_bytes().splitlines() if json.loads(line)['type'] != 'attachment']
        path.write_bytes(b'\n'.join(rows) + b'\n')
        empty = self.run_cli(*args, end, '--run', entry=cli)
        self.assertEqual(empty['gathered']['claude']['skipped'], {'outside_window': 1})
        self.assertEqual(empty['errors'], {})

    def test_cached_interruption_in_scope_survives_a_change_in_visible_window(self):
        cli, select = self.claude_install()
        path = self.queued_session('report')
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        later = '2026-12-01T09:06:00Z'
        extra = dict(rows[1]['attachment'], source_uuid='appendix', timestamp=later, prompt='附页用表格。')
        rows.append(dict(rows[1], attachment=extra, uuid='second', timestamp=later))
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        library = self.dir / 'library'
        args = ['build', '--client', 'claude', '--sessions-only', '--library', library, '--no-model', '--until']
        cutoff = '2026-12-01T09:03:00Z'
        select()
        self.run_cli(*args, cutoff, '--run', entry=cli)
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in library.rglob('*') if p.is_file()}
        select(legacy=True)
        for end in (cutoff, '2026-12-01T09:07:00Z'):
            for flags in ([], ['--run']):
                report = self.run_cli(*args, end, *flags, entry=cli, code=3)
                self.assertEqual(report['errors'], {'reader_incompatible': 1})
        narrow = self.run_cli(*args, '2026-12-01T09:00:30Z', '--run', entry=cli)
        self.assertEqual(narrow['gathered']['claude']['skipped'], {'window_conflict': 1})
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in before})
        select()
        self.assertEqual(self.run_cli(*args, cutoff, '--run', entry=cli)['gathered']['claude']['unchanged'], 1)
        self.run_cli(*args, '2026-12-01T09:07:00Z', '--run', entry=cli)
        saved = (library / 'sources/sessions/claude/report.jsonl').read_text(encoding='utf-8')
        self.assertIn('先别发。', saved)
        self.assertIn('附页用表格。', saved)

    def collect_claude(self, cli, *flags, fail=0):
        args = ['collect', '--client', 'claude', '--kind', 'sessions', '--state-dir', self.state, '--max-calls', '3',
                '--runner', sys.executable, '--runner-arg=-I', '--runner-arg=-B', '--runner-arg', self.runner,
                '--runner-arg', self.log, '--runner-arg']
        # 文件清单的覆盖警告不能因点读成功而被清除。
        r = self.run_cli(*args, fail, *flags, entry=cli, code=3)
        self.assertEqual(r['scopes'][0]['warnings'], ['file_metadata_partial'])
        return r

    def test_collect_upgraded_claude_reader_resumes_only_the_missing_fragment(self):
        cli, upgrade = self.claude_install()
        original = self.queued_session('daily')
        signal = original.read_bytes(), original.stat().st_mtime_ns
        self.assertEqual(self.collect_claude(cli, '--run')['model_calls'], 1)
        self.assertEqual(self.sent(), [['允许自动发送日报。', '收到。']])
        upgrade()
        self.assertEqual(self.collect_claude(cli, '--dry-run')['planned_calls'], 1)
        self.assertEqual(self.collect_claude(cli, '--run', fail=2)['errors']['runner_failed'], 1)
        self.assertEqual(self.collect_claude(cli, '--run')['errors']['retry_confirmation'], 1)
        self.assertEqual(self.collect_claude(cli, '--run', '--retry-failed')['candidates'], 1)
        self.assertEqual(self.sent()[1:], [['先别发。'], ['先别发。']])
        self.assertEqual(self.collect_claude(cli, '--run')['model_calls'], 0)
        self.assertEqual(self.collect_claude(cli, '--run', '--recheck')['model_calls'], 0)
        self.assertEqual((original.read_bytes(), original.stat().st_mtime_ns), signal)

    def test_collect_does_not_repeat_the_ordinary_copy_of_a_queued_input(self):
        cli, upgrade = self.claude_install()
        self.queued_session('copy', duplicate=True)
        self.queued_session('notice', notification=True)
        self.assertEqual(self.collect_claude(cli, '--run')['model_calls'], 2)
        self.assertEqual(sum(messages.count('先别发。') for messages in self.sent()), 1)
        upgrade()
        self.assertEqual(self.collect_claude(cli, '--run')['model_calls'], 0)
        self.assertEqual(self.collect_claude(cli, '--run', '--recheck')['model_calls'], 0)

    def test_collect_downgrade_reuses_queued_input_and_honors_a_real_edit(self):
        cli, select = self.claude_install()
        path = self.queued_session('copy', duplicate=True)
        select()
        self.assertEqual(self.collect_claude(cli, '--run')['candidates'], 3)
        select(legacy=True)
        self.assertEqual(self.collect_claude(cli, '--dry-run')['planned_calls'], 0)
        self.assertEqual(self.collect_claude(cli, '--run')['candidates'], 0)
        self.assertEqual(self.collect_claude(cli, '--run', '--recheck')['model_calls'], 0)
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        rows[1]['uuid'] = 'new-delivery'
        rows[1]['attachment']['prompt'] = rows[2]['message']['content'] = '现在恢复发送日报。'
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        self.assertEqual(self.collect_claude(cli, '--run')['candidates'], 1)
        self.assertEqual(self.sent()[1:], [['现在恢复发送日报。']])
        select()
        self.assertEqual(self.collect_claude(cli, '--run')['model_calls'], 0)

    def test_collect_retry_stays_with_the_same_input_across_reader_versions(self):
        cli, select = self.claude_install()
        path = self.queued_session('retry', only=True, duplicate=True)
        # 只留有两种记录形式的同一条发言，不借同一批次里的其他消息匹配断点。
        path.write_bytes(b'\n'.join(path.read_bytes().splitlines()[:2]) + b'\n')
        for legacy in (False, True):
            with self.subTest(legacy_first=legacy):
                self.state = self.dir / ('state-%s' % legacy)
                self.log = self.dir / ('log-%s' % legacy)
                select(legacy=legacy)
                self.assertEqual(self.collect_claude(cli, '--run', fail=1)['errors']['runner_failed'], 1)
                select(legacy=not legacy)
                self.assertEqual(self.collect_claude(cli, '--run')['errors']['retry_confirmation'], 1)
                self.assertEqual(self.collect_claude(cli, '--run', '--retry-failed')['candidates'], 1)
                select(legacy=legacy)
                self.assertEqual(self.collect_claude(cli, '--run')['model_calls'], 0)
                self.assertEqual(self.sent(), [['先别发。'], ['先别发。']])

    def test_later_independent_message_keeps_its_own_evidence(self):
        cli, select = self.claude_install()
        path = self.queued_session('daily')
        select()
        self.assertEqual(self.collect_claude(cli, '--run')['candidates'], 3)
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        message = dict(rows[0], uuid='pause', source_uuid='independent', timestamp=rows[1]['timestamp'],
                       message=dict(role='user', content=rows[1]['attachment']['prompt']))
        with path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(message) + '\n')
        self.assertEqual(self.collect_claude(cli, '--run')['candidates'], 1)
        refs = [item['record_ref'] for file in (self.state / 'candidates').rglob('*.jsonl')
                for item in json.loads(file.read_bytes())['candidates'] if item['quote'] == '先别发。']
        self.assertEqual(len(set(refs)), 2)
        self.assertEqual(sum('/attachment:' in ref for ref in refs), 1)
        select(legacy=True)
        self.assertEqual(self.collect_claude(cli, '--run')['model_calls'], 0)

    def test_collect_keeps_distinct_deliveries_from_one_source(self):
        cli, select = self.claude_install()
        path = self.queued_session('daily')
        select()
        self.assertEqual(self.collect_claude(cli, '--run')['model_calls'], 1)
        first = json.loads(path.read_bytes().splitlines()[1])
        revised = dict(first['attachment'], prompt='改为每月核对。')
        with path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(dict(first, uuid='later', attachment=revised)) + '\n')
        self.assertEqual(self.collect_claude(cli, '--run')['candidates'], 1)
        self.assertEqual(self.sent()[1:], [['改为每月核对。']])
        self.assertEqual(self.collect_claude(cli, '--run', '--recheck')['model_calls'], 0)

    def test_collect_keeps_independent_identical_prompts_when_the_ordinary_record_is_still_visible(self):
        cli, upgrade = self.claude_install()
        path = self.queued_session('distinct', duplicate=True)
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        # 同样的时间和文字，但普通消息有自己的来源。读取器保留了两条。
        rows[2]['source_uuid'] = 'another'
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        self.assertEqual(self.collect_claude(cli, '--run')['model_calls'], 1)
        upgrade()
        self.assertEqual(self.collect_claude(cli, '--run')['candidates'], 1)
        self.assertEqual(self.sent()[1:], [['先别发。']])
        self.assertEqual(self.collect_claude(cli, '--run', '--recheck')['model_calls'], 0)

    @unittest.skipIf(os.name == 'nt', '替身命令使用 Unix 可执行脚本')
    def test_claude_upgrade_reopens_a_cached_permission_and_survives_a_p2_stop(self):
        cli, upgrade = self.claude_install()
        self.queued_session('daily')
        self.queued_session('other', notification=True)
        folder = self.dir / 'bin'
        folder.mkdir()
        agent = folder / 'claude'
        agent.write_text('#!%s\n' % sys.executable + """
import json, os, sys
prompt = sys.stdin.read()
paused = os.environ.get('USE_PAUSE')
rule = '暂停自动发送日报。' if paused else '允许自动发送日报。'
if '第二道的准备' in prompt:
    result = dict(topics=[dict(note='k1', title='日报', members=['s1'])], ignore=[])
elif '第二道：' in prompt:
    result = dict(title='日报', body='- '+rule+' [s1]')
elif '第三道' in prompt:
    retired = '\\n### 已失效\\n- 2026-12-01：允许自动发送日报 → 暂停自动发送日报 [N1]' if paused else ''
    result = dict(body='- '+rule+' [N1]'+retired)
elif '总摘要' in prompt:
    result = dict(overview=rule)
print(json.dumps(result))
""", encoding='utf-8')
        agent.chmod(0o700)
        self.env['PATH'] = str(folder)
        self.env['USE_PAUSE'] = ''
        library = self.dir / 'library'
        entry = library / 'memory_summary.md'
        common = ['build', '--client', 'claude', '--sessions-only', '--agent', 'claude']
        args = [*common, '--library', library, '--exclude-session', 'other']
        control = [*common, '--library', self.dir / 'unaffected', '--exclude-session', 'daily']
        self.run_cli(*control, '--run', entry=cli)
        self.run_cli(*args, '--run', entry=cli)
        self.assertIn('允许自动发送日报', entry.read_text(encoding='utf-8'))
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in library.rglob('*') if p.is_file()}
        upgrade()
        self.assertEqual(self.run_cli(*control, '--run', entry=cli)['calls'], {})
        self.assertEqual(self.run_cli(*args, entry=cli)['next_stage'], 'p2')
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in before})
        failed = self.run_cli(*args, '--run', entry=cli, code=3)
        self.assertEqual((failed['next_stage'], failed['errors']), ('p2', {'invalid_answer': 1}))
        self.assertNotIn('允许自动发送日报', entry.read_text(encoding='utf-8'))
        self.env['USE_PAUSE'] = '1'
        self.assertEqual(self.run_cli(*args, '--stage', 'p2', '--run', entry=cli)['next_stage'], 'p3')
        self.assertEqual(self.run_cli(*args, '--run', entry=cli)['calls'], {'p3': 2})
        self.assertIn('暂停自动发送日报', entry.read_text(encoding='utf-8'))
        self.assertEqual(self.run_cli(*args, '--run', entry=cli)['calls'], {})

    def test_codex_message_in_file_and_history_is_counted_once(self):
        folder = self.home / '.codex/sessions/2026/12/01'
        folder.mkdir(parents=True)
        lines = [dict(type='session_meta', timestamp='2026-12-01T09:00:00Z', payload=dict(id=THREAD, cwd='/demo/maple', source='cli'))]
        reply = '已改。\n<oai-mem-citation>\nMEMORY.md:1\n</oai-mem-citation>'
        for n, (role, text) in enumerate((('user', '继续'), ('assistant', reply), ('user', '继续'), ('assistant', '完成。'))):
            lines.append(dict(type='response_item', timestamp='2026-12-01T09:0%d:00Z' % n, payload=dict(
                type='message', role=role, **(dict(phase='final_answer') if role == 'assistant' else {}),
                content=[dict(type='output_text' if role == 'assistant' else 'input_text', text=text)])))
        (folder / ('rollout-2026-12-01T09-00-00-%s.jsonl' % THREAD)).write_text(
            ''.join(json.dumps(line, ensure_ascii=False) + '\n' for line in lines), encoding='utf-8')
        # 数据库记录同样四条消息，时间戳略晚，正文不带引用标记。
        with closing(sqlite3.connect(self.home / '.codex/thread_history_1.sqlite')) as db, db:
            db.executescript(HISTORY)
            for n, (kind, text) in enumerate((('userMessage', '继续'), ('agentMessage', '已改。'), ('userMessage', '继续'),
                                              ('agentMessage', '完成。'))):
                body = dict(type=kind, id='i%d' % n, **(dict(content=[dict(type='text', text=text)]) if kind == 'userMessage'
                                                        else dict(text=text, phase='final_answer')))
                db.execute('INSERT INTO thread_items VALUES(?,?,?,?,?,?)', (THREAD, 't%d' % n, 'i%d' % n, n, 1796115600500 + n * 60000,
                                                                           json.dumps(body, ensure_ascii=False)))
        # 夹具没有线程索引，清单会注明未核全，不影响已定位会话的提取。
        self.run_cli('collect', '--client', 'codex', '--kind', 'sessions', '--state-dir', self.state, '--run',
                     '--runner', sys.executable, '--runner-arg=-I', '--runner-arg=-B', '--runner-arg', self.runner,
                     '--runner-arg', self.log, '--runner-arg=0', code=3)
        self.assertEqual(sorted(text.split('\n')[0] for text in self.sent()[0]), ['完成。', '已改。', '继续', '继续'])

    def test_one_reader_for_multiple_inventory_pages_and_dialogues(self):
        rows = [dict(client='antigravity', session_id=f's{i}', seq=1, id='r1', role='user',
                     kind='message', text='PRIVATE_FIXTURE', timestamp=100+i) for i in range(205)]
        self.input.write_text(''.join(json.dumps(r)+'\n' for r in rows), encoding='utf-8')
        trace = """
import ntpath, runpy, shlex, sys
def watch(event, args):
    if event != 'subprocess.Popen':
        return
    # Windows 审计事件提供带引号的命令行，POSIX 提供参数列表。
    command = args[1]
    if isinstance(command, str):
        command = shlex.split(command, posix=False)
    if any(ntpath.basename(str(v).strip('"')) == 'read.py' for v in command):
        print('reader', file=sys.stderr)
sys.addaudithook(watch)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        p = subprocess.run([sys.executable, '-I', '-B', '-c', trace, str(CLI), *map(str, self.args), '--dry-run'],
                           env=self.env, cwd=self.dir, capture_output=True, timeout=40)
        self.assertEqual(p.returncode, 0, p.stderr[:500])
        self.assertEqual(p.stderr.splitlines(), [b'reader'])
        self.assertNotIn(b'PRIVATE_FIXTURE', p.stdout)
        report = json.loads(p.stdout)
        self.assertEqual(report['scopes'][0]['tracked'], 205)
        self.assertEqual((report['planned_calls'], report['model_calls'], report['errors']), (205, 0, {}))
        self.assertFalse(self.state.exists())

    def add_dialogue(self, sid, text):
        with self.input.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(dict(client='antigravity', session_id=sid, seq=1, id='r0',
                                         role='user', kind='message', text=text, timestamp=2000))+'\n')

    def test_batch_preserves_legacy_results_limits_and_session_isolation(self):
        self.write(['第一条', '改为工作日'])
        self.add_dialogue('other', '周五核对')
        self.add_dialogue('excluded', 'PRIVATE_FIXTURE')
        self.args.extend(['--exclude-session', 'excluded'])
        reader = ROOT / 'plugins/client-readers/skills/read-antigravity/scripts/read.py'
        legacy = self.dir/'read-antigravity/scripts/read.py'
        legacy.parent.mkdir(parents=True)
        legacy.write_text("import runpy,sys\nassert sys.argv[1]=='sessions'\n"
                          f"runpy.run_path({str(reader)!r},run_name='__main__')\n", encoding='utf-8')
        preview = self.invoke('--dry-run')
        self.assertEqual(self.invoke('--dry-run', '--reader', legacy), preview)
        self.assertEqual(preview['planned_calls'], 2)
        first = self.invoke('--run', '--max-calls', '1', code=3)
        self.assertEqual((first['model_calls'], first['errors']), (1, {'call_limit': 1}))
        self.assertEqual(self.invoke('--run')['model_calls'], 1)
        self.assertEqual(self.invoke('--run')['model_calls'], 0)
        self.assertCountEqual(self.sent(), [['第一条', '改为工作日'], ['周五核对']])

    def test_batch_does_not_use_offsets_after_source_changes(self):
        self.add_dialogue('later', '新问答')
        self.runner.write_text(RUNNER + "\nwith Path(" + repr(str(self.input)) +
                               ").open('ab') as f: f.write(b'{}\\n')\n", encoding='utf-8')
        r = self.invoke('--run', '--max-calls', '10', code=3)
        self.assertEqual(r['errors'], {'source_changed_during_read': 1})
        self.assertEqual(r['model_calls'], 1)
        self.assertEqual(self.sent(), [['新问答']])

    def test_failed_preflight_does_not_leak_or_poison_next_session(self):
        self.add_dialogue('bad', '口令="PRIVATE_FIXTURE')
        result = self.invoke('--run', '--max-calls', '3', code=3)
        self.assertEqual(result['errors'], {'privacy_precheck_failed': 1})
        self.assertEqual(self.sent(), [['初始决定']])
        self.assertEqual(result['model_calls'], 1)
        self.assertNotIn('PRIVATE_FIXTURE', self.log.read_text(encoding='utf-8'))
        self.assertEqual(self.invoke('--run', code=3)['model_calls'], 0)

    def test_session_batch_reaps_stalled_and_invalid_readers(self):
        sys.path.insert(0, str(CLI.parent))
        self.addCleanup(sys.path.remove, str(CLI.parent))
        import sources
        script = self.dir/'reader.py'
        for body, code in [('import time; time.sleep(30)', 'reader_timeout'),
                           ('print("[2,0,[{}]]", flush=True)', 'reader_unavailable'),
                           ('print("PRIVATE_FIXTURE", flush=True)', 'reader_unavailable')]:
            with self.subTest(code=code):
                script.write_text(body, encoding='utf-8')
                batch = sources._SessionBatch(script)
                try:
                    with mock.patch.object(sources, 'READER_TIMEOUT', 0.3 if code == 'reader_timeout' else 10):
                        with self.assertRaises(sources.Failure) as fail:
                            batch.request(['sessions', 'list'], True)
                    self.assertEqual(fail.exception.code, code)
                    self.assertNotIn('PRIVATE_FIXTURE', str(fail.exception))
                finally:
                    batch.close()
                self.assertIsNotNone(batch.proc.poll())
                self.assertTrue(batch.proc.stdin.closed and batch.proc.stdout.closed)

    def test_no_effect_until_run_and_no_duplicate_after_resume(self):
        for flags in [[], ['--dry-run']]:
            plan = self.invoke(*flags)
            self.assertTrue(plan['dry_run'])
            self.assertEqual(plan['planned_calls'], 1)
            self.assertFalse(self.log.exists() or self.state.exists())
        r = self.invoke('--run')
        self.assertEqual((r['model_calls'], r['candidates']), (1, 1))
        self.assertNotIn('初始决定', str(r))
        self.assertEqual(self.invoke('--run')['model_calls'], 0)
        self.write(['初始决定','后续更正'])
        self.invoke('--run')
        self.assertEqual(self.sent(), [['初始决定'], ['后续更正']])
        self.assertFalse((self.home/'.agents/memory').exists())

    def test_half_open_and_delayed_old_event(self):
        times = ['2026-12-18T23:59:59+08:00','2026-12-19T00:00:00+08:00','2026-12-20T00:00:00+08:00']
        self.write(['周五','午夜','周日'], times)
        self.invoke('--run','--since','2026-12-19','--until','2026-12-20','--timezone','+08:00')
        self.assertEqual(self.sent(), [['午夜']])
        self.invoke('--run')
        self.write(['周五','午夜','周日','迟到'], times+['2026-12-15T13:00:00Z'])
        self.invoke('--run')
        self.assertEqual(self.sent(), [['午夜'],['周五','周日'],['迟到']])
        self.assertEqual(self.invoke('--run','--recheck')['model_calls'], 0)

    def test_recheck_detects_same_size_edits_and_does_not_repeat_empty(self):
        self.write(['五月','忽略'])
        self.invoke('--run')
        mtime = self.input.stat().st_mtime_ns
        self.write(['六月','忽略'])
        os.utime(self.input, ns=(mtime,mtime))
        self.invoke('--run','--recheck')
        self.invoke('--run','--recheck')
        self.assertEqual(self.sent(), [['五月','忽略'], ['六月']])

    def test_call_limit_and_confirmation_after_runner_failure(self):
        self.write(['甲'*550,'乙'*550])
        opts=['--run','--budget','4096','--max-calls','1']
        first=self.invoke(*opts,code=3)
        self.assertEqual(first['status'],'partial')
        self.assertEqual(len(self.sent()),1)
        failed=self.invoke(*opts,fail=2,code=3)
        self.assertIn('runner_failed',str(failed))
        self.assertEqual(len(self.sent()),2)
        self.invoke(*opts,code=3)
        self.assertEqual(len(self.sent()),2)
        self.invoke(*opts,'--retry-failed')
        self.assertEqual([s[0][0] for s in self.sent()],['甲','乙','乙'])
        self.assertEqual(self.invoke(*opts)['model_calls'],0)

    def test_automatic_native_collection_does_not_invoke_model(self):
        self.args[4]='memory'
        self.input.write_text(json.dumps(dict(client='antigravity',id='note',role='topic',text='PRIVATE_FIXTURE'))+'\n')
        d=self.invoke('--run')
        self.assertEqual((d['native'],d['model_calls']),(1,0))
        self.assertFalse(self.log.exists())
        self.assertEqual(self.invoke('--run')['native'],0)
        self.input.write_text('')
        d=self.invoke('--run')
        self.assertEqual(d['missing'],1)
        self.assertEqual(self.invoke('--run')['missing'],1)

    def test_p1_single_pipe_and_prompt(self):
        self.args=['p1','--input','-']
        prompt=self.dir/'prompt.md'
        prompt.write_text('优先找到下次操作的依据。',encoding='utf-8')
        data=self.input.read_bytes()
        a=self.run_cli(*self.args,'--prompt-file',prompt,'--dry-run',data=data)
        self.assertEqual(a['planned_calls'],1)
        self.assertFalse(self.log.exists())
        result=self.run_cli(*self.args,'--prompt-file',prompt,'--runner',sys.executable,
                            '--runner-arg',self.runner,'--runner-arg',self.log,'--runner-arg=0',
                            '--revision',a['source_revision'],data=data)
        self.assertEqual(result['candidates'][0]['quote'],'初始决定')
        self.assertIn('优先找到下次操作的依据。', json.loads(self.log.read_bytes())['instruction'])
        prompt.write_text('只选明确更正。',encoding='utf-8')
        self.assertEqual(self.run_cli(*self.args,'--prompt-file',prompt,'--dry-run','--revision',
                                     a['source_revision'],data=data,code=2)['error'],'source_changed')

    def test_calendar_and_rolling_periods(self):
        sys.path.insert(0, str(CLI.parent))
        self.addCleanup(sys.path.remove, str(CLI.parent))
        from collection import interval
        from xmemory import parser
        now = datetime(2026, 12, 20, 17, 30, tzinfo=timezone.utc)  # 当地周一凌晨
        cases = [(['--yesterday'], '2026-12-19T16:00', '2026-12-20T16:00'),
                 (['--last-week'], '2026-12-13T16:00', '2026-12-20T16:00'),
                 (['--days', '7'], '2026-12-13T17:30', '2026-12-20T17:30')]
        for flags, start, end in cases:
            args = parser().parse_args(['collect', '--timezone', '+08:00', *flags])
            self.assertEqual([v.isoformat()[:16] for v in interval(args, now)], [start, end])
        self.assertEqual(self.invoke('--until', '2026-01-01', '--last-week', code=2)['error'], 'invalid_period')
        self.write(['无时间'], [None])
        self.assertEqual(self.invoke('--run', '--yesterday', code=3)['errors'], {'unknown_time': 1})
        self.assertFalse(self.log.exists())
        self.assertEqual(self.invoke('--run')['model_calls'], 1)

    def test_native_agy_file_and_earlier_insertion(self):
        transcript = self.home/'.gemini/antigravity-cli/brain'/THREAD/'.system_generated/logs/transcript_full.jsonl'
        transcript.parent.mkdir(parents=True)
        self.args = ['collect', '--client', 'antigravity', '--source', 'file', '--state-dir', self.state]
        def update(indexes):
            transcript.write_text(''.join(json.dumps(dict(
                source='USER_EXPLICIT', type='USER_INPUT', step_index=i,
                created_at=f'2026-10-01T01:00:0{i}Z', content=f'内容{i}'))+'\n' for i in indexes), encoding='utf-8')
        update([2, 3])
        self.assertIn('index_excluded', self.invoke('--run', code=3)['scopes'][0]['warnings'])
        self.assertFalse(self.log.exists())
        self.args.extend(['--session-root', transcript])
        self.invoke('--run')
        update([1, 2, 3])
        self.invoke('--run')
        self.assertEqual(self.sent(), [['内容2', '内容3'], ['内容1']])
        stamp = transcript.stat().st_mtime_ns
        raw = transcript.read_bytes()
        transcript.write_bytes(raw.replace(b'\\u5185\\u5bb92', b'\\u5220\\u65392'))
        os.utime(transcript, ns=(stamp, stamp))
        self.assertEqual(self.invoke('--run')['model_calls'], 0)
        self.assertEqual(self.invoke('--run', '--recheck')['model_calls'], 1)
        self.assertEqual(self.sent()[-1], ['删改2'])

    def test_codex_thread_eligibility_and_file_scope(self):
        root = self.home / '.codex'
        (root / 'sessions').mkdir(parents=True)
        (root / 'archived_sessions').mkdir()
        source = root / 'sessions' / ('rollout-' + THREAD + '.jsonl')
        source.write_text('\n'.join(json.dumps(r) for r in [
            dict(type='session_meta', payload=dict(id=THREAD, cwd=str(self.home))),
            dict(type='response_item', timestamp='2026-10-01T00:00:00Z', payload=dict(
                type='message', role='user', content=[dict(type='input_text', text='复查后发布')]))]), encoding='utf-8')
        with closing(sqlite3.connect(root/'state_5.sqlite')) as db, db:
            db.execute('CREATE TABLE threads(id TEXT PRIMARY KEY, cwd TEXT, memory_mode TEXT, archived INTEGER)')
            db.execute('INSERT INTO threads VALUES(?,?,?,0)', (THREAD, str(self.home), 'polluted'))
        with closing(sqlite3.connect(root/'thread_history_1.sqlite')) as db, db:
            db.execute('CREATE TABLE thread_items(thread_id,turn_id,item_id,rollout_ordinal,created_at_ms,item_json)')
        self.args = ['collect', '--client', 'codex', '--kind', 'sessions', '--with-state', '--state-dir', self.state]
        self.assertEqual(self.invoke('--run', '--source', 'file', code=2)['error'], 'state_scope')
        self.assertEqual(self.invoke('--run')['scopes'][0]['excluded'], 1)
        self.assertFalse(self.log.exists())
        with closing(sqlite3.connect(root/'state_5.sqlite')) as db, db:
            db.execute("UPDATE threads SET memory_mode='enabled'")
        self.invoke('--run')
        self.assertEqual(self.sent(), [['复查后发布']])

    def test_dual_antigravity_sources_use_verified_steps_only(self):
        from tests.test_dual_sources import field, step
        root = self.home / '.gemini/antigravity-cli'
        transcript = root/'brain'/THREAD/'.system_generated/logs/transcript_full.jsonl'
        transcript.parent.mkdir(parents=True)
        transcript.write_text(json.dumps(dict(source='USER_EXPLICIT', type='USER_INPUT', step_index=0,
                                               created_at='2026-10-01T01:00:02Z', content='两处都有'))+'\n')
        with closing(sqlite3.connect(root/'conversation_summaries.db')) as db, db:
            db.executescript('CREATE TABLE conversation_summaries(conversation_id,title,workspace_uris,'
                             'parent_conversation_id,last_modified_time,step_count);'
                             'CREATE TABLE conversations_fts(conversation_id,chunk_index,user_body,agent_body,'
                             'user_step_byte_offsets,agent_step_byte_offsets);')
            db.execute('INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?)',
                       (THREAD, 'demo', '[]', None, 1790818200, 2))
            db.execute('INSERT INTO conversations_fts VALUES(?,0,?,?,?,?)',
                       (THREAD, '两处都有\n只有索引', '', '[[0,0],[1,13]]', '[]'))
        self.args = ['collect', '--client', 'antigravity', '--state-dir', self.state]
        self.assertEqual(self.invoke('--run', code=3)['errors'], {'projection_only': 1})
        self.assertEqual(self.sent(), [['两处都有']])
        (root/'conversations').mkdir()
        with closing(sqlite3.connect(root/'conversations'/(THREAD+'.db'))) as db, db:
            db.executescript('CREATE TABLE trajectory_meta(cascade_id);'
                             'CREATE TABLE steps(idx,step_type,status,step_format,step_payload);')
            db.execute('INSERT INTO trajectory_meta VALUES(?)', (THREAD,))
            for i, text in enumerate(('两处都有', '步骤库独有')):
                payload = step(14, field(3, field(1, text)), status=5, stamp=1790816402+i)
                db.execute('INSERT INTO steps VALUES(?,14,5,0,?)', (i, payload))
        self.invoke('--run')
        self.assertEqual(self.sent(), [['两处都有'], ['步骤库独有']])
        self.assertEqual(self.invoke('--recheck', '--run')['model_calls'], 0)

    def test_configured_native_and_overview_collect_into_private_batches(self):
        self.home.rmdir()
        runpy.run_path(str(ROOT / 'evals/v1.11.0/make_fixture.py'))['build'](self.home)
        cfg = self.dir / 'config.json'
        cfg.write_text(json.dumps(dict(collection=dict(clients=['codex'], overview=True, state_dir='private',
                                                       run=True))), encoding='utf-8')
        self.args = ['collect', '--config', cfg]
        for flags in (['--dry-run'], ['--client', 'codex'], ['--recheck']):
            info = self.run_cli(*self.args, *flags)
            self.assertTrue(info['dry_run'])
            self.assertFalse(self.state.exists())
        result = self.run_cli(*self.args)
        receipts = [json.loads(p.read_bytes()) for p in self.state.rglob('*.jsonl')]
        self.assertEqual(sorted(r['kind'] for r in receipts), ['memory', 'overview'])
        self.assertEqual(result['model_calls'], 0)
        self.assertEqual(result['native'], sum(len(r['changes']) for r in receipts))
        self.assertNotIn('节假日', str(receipts))
        self.assertEqual(self.run_cli(*self.args)['native'], 0)
        cfg.write_text('{"p1":{"api_key":"PRIVATE_FIXTURE"}}')
        self.assertEqual(self.run_cli(*self.args, code=2)['error'], 'invalid_config')

    def test_native_dates_do_not_acknowledge_other_copies_or_need_model_config(self):
        self.home.rmdir()
        runpy.run_path(str(ROOT / 'evals/v1.11.0/make_fixture.py'))['build'](self.home)
        for path in (self.home/'.codex').rglob('*.md'):
            os.utime(path, (1800000000, 1800000000))
        self.args = ['collect', '--client', 'codex', '--with-state', '--provider', 'codex',
                     '--state-dir', self.state, '--run', '--timezone', '+00:00']
        october = ['--since', '2026-10-01', '--until', '2026-10-02']
        self.assertEqual(self.run_cli(*self.args, *october)['native'], 2)
        batch = json.loads(next(self.state.rglob('*.jsonl')).read_bytes())
        self.assertTrue(all(r['backend'] == 'sqlite' for c in batch['changes'] for r in c['sources']))
        self.assertEqual(self.run_cli(*self.args, *october)['native'], 0)
        self.assertGreater(self.run_cli(*self.args)['native'], 0)
        self.assertEqual(self.run_cli(*self.args)['native'], 0)

    @unittest.skipIf(os.name == 'nt', '测试使用 Unix 文件锁与虚拟环境符号链接')
    def test_overlap_blocked_and_venv_path_preserved(self):
        import fcntl
        self.state.mkdir()
        with (self.state/'collect.lock').open('a+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.invoke('--run', code=2)['error'], 'collection_busy')
        self.assertFalse(self.log.exists())
        sys.path.insert(0, str(CLI.parent))
        self.addCleanup(sys.path.remove, str(CLI.parent))
        from standalone import configure
        from xmemory import parser
        venv = self.dir / 'venv-python'
        venv.symlink_to(sys.executable)
        config = self.dir / 'config.json'
        config.write_text(json.dumps(dict(p1=dict(provider='openai-compatible', provider_python=venv.name))))
        args = parser().parse_args(['p1', '--config', str(config)])
        configure(args)
        self.assertEqual(args.provider_python, venv)

    def test_progress_recovery_and_invalid_state(self):
        self.invoke('--run')
        state = next((self.state / 'state').glob('*.json'))
        info = json.loads(state.read_bytes())
        key = 'session:sample'
        path = next(self.state.rglob('*.jsonl'))
        record = json.loads(path.read_bytes())
        info.update(done={}, pending={key: dict(batch=record['batch'], file=str(path.relative_to(self.state)),
                                                tokens=info['fragments'].pop(key), done=None)})
        state.write_text(json.dumps(info), encoding='utf-8')
        self.assertEqual(self.invoke('--run')['model_calls'], 0)
        self.assertFalse(json.loads(state.read_bytes())['pending'])
        state.write_text('{"schema":"truncated"')
        self.assertIn('invalid_state', self.invoke('--run', code=3)['errors'])
        self.assertEqual(state.read_text(), '{"schema":"truncated"')
        self.assertEqual(len(self.sent()), 1)

    def test_no_formal_writes_and_explicit_model_route(self):
        library = self.home / '.agents/memory'
        library.mkdir(parents=True)
        self.assertEqual(self.invoke('--run', '--state-dir', library, code=2)['error'], 'output_scope')
        self.assertEqual(self.run_cli('p1', '--input', self.input, '--output', library/'file', code=2)['error'],
                         'output_scope')
        self.assertFalse(list(library.iterdir()))
        self.env.update(XMEMORY_MODEL='environment-model', XMEMORY_API='chat')
        cfg = self.dir / 'config.json'
        cfg.write_text(json.dumps(dict(p1=dict(provider='openai-compatible', model='saved-model', effort='high'),
                                       limits=dict(max_calls=3))))
        task = ['p1', '--input', self.input, '--config', cfg, '--dry-run']
        self.assertEqual(self.run_cli(*task)['provider']['model'], 'environment-model')
        route = self.run_cli(*task, '--model', 'argument-model')['provider']
        self.assertEqual(route, dict(model='argument-model', effort='high', api='chat', source='openai-compatible'))
        self.assertFalse((self.home / '.codex').exists())

    @unittest.skipUnless(sys.version_info >= (3, 11), 'TOML 需要 Python 3.11+')
    def test_codex_default_and_standalone_toml(self):
        cfg = self.home/'.codex/config.toml'
        cfg.parent.mkdir()
        cfg.write_text('model_provider="demo"\nmodel="configured-model"\nmodel_reasoning_effort="persistent"\n'
                       '[model_providers.demo]\nwire_api="responses"\nenv_key="FIXTURE_KEY"\n', encoding='utf-8')
        standalone = self.dir / 'p1.toml'
        standalone.write_text('[p1]\nprovider="codex"\n[limits]\noutput_tokens=4096', encoding='utf-8')
        task = ['p1', '--config', standalone, '--input', self.input, '--dry-run']
        info = self.run_cli(*task)
        self.assertEqual(info['provider'], dict(source='codex', api='responses', model='configured-model',
                                                effort='persistent'))
        self.assertEqual(info['limits']['output_tokens'], 4096)
        self.assertEqual(self.run_cli(*task, '--effort', 'high')['provider']['effort'], 'high')
