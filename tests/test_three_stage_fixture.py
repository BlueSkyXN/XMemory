"""通过公开的四端夹具和正式入口检查初次采集、短更正与无变化复跑。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.test_build import CLI, ROOT


class ThreeStageFixtureTests(unittest.TestCase):
    def test_three_offline_rounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp).resolve() / 'case'
            home, library = case / 'home', case / 'library'
            env = {k: v for k, v in os.environ.items() if not k.startswith(('XMEMORY_', 'CODEX_', 'ZCODE_'))}
            env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / '.codex'))
            generator = ROOT / 'evals/three-stage/make_fixture.py'

            def invoke(*args, code=0):
                proc = subprocess.run([sys.executable, '-I', '-B', *args], env=env, cwd=tmp,
                                      capture_output=True, timeout=60)
                self.assertEqual(proc.returncode, code, (proc.stdout + proc.stderr).decode('utf-8')[:1000])
                return proc.stdout

            def collect():
                report = json.loads(invoke(CLI, 'build', '--library', library, '--no-model', '--run'))
                self.assertNotIn('model', report)
                self.assertEqual(report['status'], 'complete')
                return report['gathered']

            def snapshot():
                return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in library.rglob('*') if p.is_file()}

            invoke(generator, case)
            collect()
            data = json.loads((library / 'sources/manifest.json').read_text(encoding='utf-8'))
            sessions = {row['session_id'][-3:]: row for row in data['sessions'].values()}
            self.assertEqual(set(sessions), {'101', '102', '103', '104', '105'})
            self.assertEqual([sessions[k]['messages'] for k in sorted(sessions)], [2, 6, 4, 2, 2])
            self.assertFalse(sessions['103']['parent'])
            native, = data['natives'].values()
            self.assertEqual((native['session_id'], native['project']), (sessions['101']['session_id'], 'Maple'))
            before = snapshot()
            invoke(generator, case, '--phase', 'incremental')
            invoke(generator, case, '--phase', 'incremental', code=2)
            collect()
            after = snapshot()
            dialogue = library / sessions['101']['file']
            self.assertEqual({p for p in before.keys() | after.keys() if before.get(p) != after.get(p)},
                             {dialogue, library / 'sources/manifest.json'})
            with dialogue.open(encoding='utf-8') as f:
                records = [json.loads(line) for line in f]
            self.assertEqual([(r['role'], r['text']) for r in records[2:]], [('user', '先别发'), ('assistant', '收到。')])
            self.assertEqual(sum(client['unchanged'] for client in collect().values()), 6)
            self.assertEqual(snapshot(), after)
            self.assertFalse((home / '.agents').exists())
