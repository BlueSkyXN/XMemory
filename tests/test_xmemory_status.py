from __future__ import annotations

from contextlib import redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('xmemory_status', ROOT / 'plugins/xmemory/skills/xmemory/scripts/status.py')
status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(status)


def snapshot(root):
    return {p.relative_to(root).as_posix(): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in root.rglob('*') if p.is_file() and not p.is_symlink()}


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'memory'
        self.root.mkdir()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def cli(self, *args, code=0):
        cli = ROOT / 'plugins/xmemory/skills/xmemory/scripts/xmemory.py'
        result = subprocess.run([sys.executable, '-I', '-B', cli, *map(str, args)],
                                cwd=self.base, env=dict(os.environ, HOME=str(self.base), USERPROFILE=str(self.base)),
                                capture_output=True, encoding='utf-8', timeout=10)
        self.assertEqual(result.returncode, code, result.stderr or result.stdout[:200])
        self.assertEqual(result.stderr, '')
        return json.loads(result.stdout)

    def test_compact_view_matches_only_the_same_heading_and_note(self):
        self.write('notes/q.md', '仅历史记录。')
        self.write('notes/r.md', '另一篇。')
        self.write('topics/team.md', '独立维护。')
        entry = self.write('memory_summary.md', '''[主记忆](MEMORY.md)
## 项目
- [北港](notes/q.md) 关键字、月末例外
- [南港](notes/q.md) 指向不同笔记
- [旧题](notes/r.md) 重名
- [单独入口](notes/q.md) 仅此处保留
- [北港](notes/q.md#来源) 精确定位
~~~
- [北港](notes/q.md) 示例
~~~
## 待处理（月底）
### 北港新反馈
- [北港](notes/q.md) 先等回执
## 整理约束
- [北港](notes/q.md) 排除旧来源
''')
        main = self.write('MEMORY.md', '''# 约定
## 北港
[依据](notes/q.md)
## 南港
[依据](notes/r.md)
## 旧题
[依据](notes/r.md)
## 旧题
[依据](notes/q.md)
''')
        before = snapshot(self.root)
        result = self.cli('--root', self.root, 'read', '--compact')
        expected = entry.read_bytes().decode().replace('[北港](notes/q.md)', '北港', 1)
        self.assertEqual(result['text'], expected)
        self.assertEqual(result['folded_links'], 1)
        self.assertEqual(self.cli('read', '--root', self.root)['text'], entry.read_bytes().decode())
        layers = self.cli('status', '--root', self.root, '--json', '--layers', '--summary')['layers']
        self.assertEqual(layers['entry_bytes'], entry.stat().st_size)
        self.assertEqual(layers['compact_entry_bytes'], len(expected.encode()))
        self.assertEqual(layers['repeated_links'], 1)
        self.assertEqual(layers['main_bytes'], main.stat().st_size)
        self.assertEqual(layers['topics_bytes'], (self.root / 'topics/team.md').stat().st_size)
        self.assertEqual(layers['notes_bytes'], sum(p.stat().st_size for p in (self.root / 'notes').iterdir()))
        self.assertNotIn('layers', status.inspect(self.root))
        self.assertEqual(before, snapshot(self.root))

    def test_compact_keeps_unique_routes_and_handles_missing_main(self):
        text = '[主记忆](MEMORY.md)\n- [Maple](notes/a.md)\n'
        path = self.write('memory_summary.md', text)
        self.assertEqual(self.cli('read', '--compact', '--root', self.root)['text'], path.read_bytes().decode())
        for main in ('## Maple\n~~~\n[x](notes/a.md)\n~~~', '## Maple\n### 其他\n[x](notes/a.md)',
                     '## Maple\n`[x](notes/a.md)`', '## Other\n[x](notes/a.md)'):
            self.assertEqual(status.compact_entry(text, main), (text, 0))
        self.assertEqual(status.compact_entry('- [Maple](notes/a.md)', '## Maple\n[x](notes/a.md)'),
                         ('- [Maple](notes/a.md)', 0))

    def test_read_subtree_and_outline_respect_nested_titles_and_fences(self):
        text = ('# 约定\n## Maple ##\n只适用于样例。\n### 北港\n14:30\n'
                '```md\n## South\n```more\n# 仍在代码中\n```\n'
                '#### 例外\n节假日停报。\n## Maple Beta\n另一项。\n')
        self.write('MEMORY.md', '').write_bytes(text.encode())
        before = snapshot(self.root)
        args = ('read', '--root', self.root)
        result = self.cli(*args, '--section', 'mAPLE')
        expected = text[text.index('## Maple'):text.index('## Maple Beta')]
        self.assertEqual(result['text'], expected)
        self.assertEqual((result['start_line'], result['end_line']), (2, 12))
        self.assertEqual(result['parents'], ['约定'])
        self.assertIsNone(result['next_offset'])
        self.assertEqual(self.cli(*args, '--section', '北')['parents'], ['约定', 'Maple'])
        listing = self.cli(*args, '--outline')
        self.assertEqual(listing['headings'], 5)
        self.assertIn('2\t{}\t## Maple\n'.format(len(expected.encode())), listing['text'])
        self.assertNotIn('14:30', listing['text'])
        self.assertNotIn('South', listing['text'])
        self.assertEqual(snapshot(self.root), before)

    def test_find_hidden_decision_under_selected_topic(self):
        self.write('MEMORY.md', '# 规则\n## 北港\n本地工具见[历史](notes/a.md)\n[同一份](notes/a.md)\n'
                   '## 南港\nMP-17 [南港](notes/b.md)\n')
        self.write('notes/a.md', '# 日志\n## 镜像选择\nMP-17 保留本地工具，取消官方 CDN。\n[转述](b.md)')
        self.write('notes/b.md', '# 其他项目\nMP-17 另有规则。')
        before = snapshot(self.root)
        args = ['read', '--root', self.root, '--section', '北港', '--find', 'mp17', '--find', '官方CDN']
        self.assertEqual(self.cli(*args)['matches'], 0)
        result = self.cli(*args, '--include-notes')
        self.assertEqual(result['matches'], 1)
        self.assertTrue(result['scan_complete'])
        self.assertEqual(result['text'], 'notes/a.md\t2\t3\t镜像选择\n')
        follow = self.cli('read', '--root', self.root, '--file', 'notes/a.md', '--line', 2)
        self.assertIn('MP-17 保留本地工具', follow['text'])
        self.assertEqual(snapshot(self.root), before)

    def test_find_limits_anchors_flags_missing_material_and_binds_pages(self):
        self.write('topics/ports.md', '# 设置\n## 北港\n[依据](../notes/a.md#北港)\n'
                   '[未定](../notes/missing.md)\n[外部](../../other.md)\n'
                   '~~~\n[样例](../notes/example.md)\n~~~\n')
        note = self.write('notes/a.md', '# 记录\n## 北港\nMP-17 可用\nMP-18 待核\n## 南港\nMP-19 生效\n')
        self.write('notes/example.md', '# 样例\nMP-20')
        args = ['read', '--root', self.root, '--file', 'topics/ports.md', '--line', 2,
                '--find', 'MP', '--include-notes']
        result = self.cli(*args)
        self.assertFalse(result['scan_complete'])
        self.assertEqual(result['gaps'], [{'file': 'notes/missing.md', 'reason': 'unavailable_file'}])
        self.assertEqual(result['matches'], 2)
        self.assertNotIn('南港', str(result))
        self.assertNotIn('example', str(result))
        page = self.cli(*args, '--max-bytes', 9)
        note.write_bytes(note.read_bytes().replace(b'MP-17', b'MP-23'))
        self.assertEqual(self.cli(*args, '--offset', page['next_offset'], '--revision', page['source_revision'],
                                  code=2)['error'], 'revision_changed')
        for extra in (['--include-notes'], ['--find', 'mirror', '--include-notes'],
                      ['--find', 'mp', '--outline'], ['--find', 'mp', '--compact']):
            self.assertEqual(self.cli('read', '--root', self.root, *extra, code=2)['error'], 'find_scope')

    def test_find_resolves_document_references_without_following_sibling_links(self):
        self.write('MEMORY.md', '[first]: notes/a.md#约定\n## Maple\n[依据][Detail] [first][] [last]\n'
                   '\x60[示范][demo]\x60\n~~~\n[detail]: notes/other.md\n[示范][demo]\n~~~\n'
                   '## Cedar\n[无关][other]\n\n[detail]: notes/b.md\n[last]: notes/c.md\n'
                   '[first]: notes/other.md\n[other]: notes/other.md\n')
        self.write('notes/a.md', '## 约定\nMP-17\n## 其他\nMP-17\n')
        self.write('notes/b.md', 'MP-17\n')
        self.write('notes/c.md', 'MP-17\n')
        self.write('notes/other.md', '~~~\nMP-17\n')
        args = ['read', '--root', self.root, '--find', 'MP17', '--include-notes']
        result = self.cli(*args, '--section', 'Maple')
        self.assertEqual(result['text'], 'notes/b.md\t0\t1\t\nnotes/a.md\t1\t2\t约定\nnotes/c.md\t0\t1\t\n')
        self.assertTrue(result['scan_complete'])
        self.assertEqual(self.cli(*args, '--line', 2)['text'], result['text'])
        self.write('notes/b.md', '已更正\n')
        self.assertEqual(self.cli(*args, '--section', 'Maple', '--revision', result['source_revision'],
                                  code=2)['error'], 'revision_changed')

    def test_find_unresolved_explicit_reference_is_a_gap(self):
        self.write('MEMORY.md', '## Maple\n[依据][missing] [Task 1]\n## Cedar\n[其他][unrelated]\n')
        result = self.cli('read', '--root', self.root, '--section', 'Maple', '--find', 'MP17', '--include-notes')
        self.assertFalse(result['scan_complete'])
        self.assertEqual(result['gaps'], [dict(file='MEMORY.md', reason='unresolved_reference')])
        self.assertFalse(result['matches'])

    def test_find_never_follows_symlinks_or_incomplete_fences(self):
        self.write('MEMORY.md', '## 北港\n[a](notes/a.md)\n')
        note = self.write('notes/a.md', '# 北港\n~~~\n## 南港\nMP-19')
        args = ['read', '--root', self.root, '--section', '北港', '--find', 'MP', '--include-notes']
        result = self.cli(*args)
        self.assertEqual(result['matches'], 0)
        self.assertEqual(result['gaps'][0]['reason'], 'unclosed_fence')
        self.assertEqual(self.cli('read', '--file', 'notes/a.md', '--root', self.root, '--line', 1,
                                  code=2)['error'], 'unclosed_fence')
        if os.name != 'nt':
            note.unlink()
            note.symlink_to(self.write('notes/b.md', '## 其他\nMP 另案'))
            result = self.cli(*args)
            self.assertEqual(result['matches'], 0)
            self.assertEqual(result['gaps'][0]['reason'], 'unavailable_file')

    def test_disambiguation_returns_no_neighboring_prose(self):
        self.write('topics/scope.md', '## 甲\n### 日报\n一号\n## 乙\n### 日报\n二号')
        args = ('read', '--root', self.root, '--file', 'topics/scope.md')
        result = self.cli(*args, '--section', '日报', code=2)
        self.assertEqual(result['error'], 'ambiguous_heading')
        self.assertNotIn('一号', str(result))
        self.assertEqual([(r['parents'], r['line']) for r in result['candidates']], [(['甲'], 2), (['乙'], 5)])
        self.assertEqual(self.cli(*args, '--line', 5)['text'].splitlines(), ['### 日报', '二号'])
        for selector in [('--section', '不存在'), ('--line', 3), ('--section', '  ')]:
            self.assertNotIn('text', self.cli(*args, *selector, code=2))

    def test_byte_pages_reassemble_and_require_unchanged_source(self):
        body = '## 港口\r\n中文🥭中文🥭中文🥭中文\r\n月末另等回执。'
        path = self.write('notes/长文.md', '')
        path.write_bytes(body.encode())
        args = ('read', '--root', self.root, '--file', 'notes/长文.md', '--section', '港口', '--max-bytes', 11)
        first = page = self.cli(*args)
        combined = b''
        while True:
            self.assertEqual(page['offset'], len(combined))
            self.assertLessEqual(page['bytes'], 11)
            self.assertEqual(page['bytes'], len(page['text'].encode()))
            self.assertGreater(page['bytes'], 0)
            combined += page['text'].encode()
            if page['next_offset'] is None:
                break
            self.assertEqual(page['next_offset'], len(combined))
            page = self.cli(*args, '--offset', page['next_offset'], '--revision', page['source_revision'])
        self.assertEqual(combined, body.encode())
        self.assertEqual(len(combined), first['total_bytes'])
        self.assertEqual(self.cli(*args, '--offset', 1, code=2)['error'], 'revision_required')
        for bad in (4, -1, len(combined)):
            self.assertEqual(self.cli(*args, '--offset', bad, '--revision', first['source_revision'],
                                      code=2)['error'], 'invalid_page')
        path.write_bytes(body.replace('月末', '月初').encode())
        retry = self.cli(*args, '--offset', first['next_offset'], '--revision', first['source_revision'], code=2)
        self.assertEqual(retry['error'], 'revision_changed')
        self.assertNotIn('text', retry)
        path.write_bytes(b'## other')
        self.assertEqual(self.cli(*args, '--offset', first['next_offset'], '--revision',
                                  first['source_revision'], code=2)['error'], 'revision_changed')

    def test_recheck_compact_when_only_main_changes(self):
        self.write('memory_summary.md', '[主记忆](MEMORY.md)\n- [标题](notes/x.md) 提示\n')
        self.write('MEMORY.md', '## 标题\n[依据](notes/x.md)\n')
        args = ('read', '--root', self.root, '--compact', '--max-bytes', 12)
        first = self.cli(*args)
        self.write('MEMORY.md', '## 另题\n[依据](notes/x.md)\n')
        result = self.cli(*args, '--revision', first['source_revision'], '--offset', first['next_offset'], code=2)
        self.assertEqual(result['error'], 'revision_changed')

    def test_long_entry_advisory_preserves_final_exclusion_and_correction(self):
        home = self.base / '.agents/memory'
        home.mkdir(parents=True)
        entry = '# 入口\n' + '查项目。\n' * 900 + '## 整理约束\n排除旧试验。\n## 待处理\n仅北港改为月底复核。'
        (home / 'memory_summary.md').write_bytes(entry.encode())
        before = snapshot(home)
        report = self.cli('status', '--json', '--layers', '--summary')
        self.assertTrue(report['ok'])
        self.assertEqual(report['layers']['compact_entry_bytes'], len(entry.encode()))
        first = self.cli('read', '--compact')
        self.assertLessEqual(first['bytes'], 8000)
        second = self.cli('read', '--compact', '--offset', first['next_offset'],
                          '--revision', first['source_revision'])
        self.assertIsNone(second['next_offset'])
        self.assertEqual(first['text'] + second['text'], entry)
        self.assertEqual(snapshot(home), before)

    def test_read_scope_and_legacy_root(self):
        self.write('MEMORY.md', '# 允许读取')
        (self.base / 'private.md').write_text('outside', encoding='utf-8')
        self.assertEqual(self.cli('read', code=2)['error'], 'invalid_root')
        self.assertFalse((self.base / '.agents').exists())
        args = ('read', '--root', self.root)
        for name in ('../private.md', '/outside.md', r'C:\secret.md', r'..\private.md',
                     'state.sqlite', '.private/hidden.md', 'notes/../../private.md'):
            self.assertEqual(self.cli(*args, '--file', name, code=2)['error'], 'invalid_path')
        self.assertEqual(self.cli(*args, '--file', 'MEMORY.md', '--max-bytes', 3, code=2)['error'], 'invalid_page')
        self.write('config.toml', 'legacy')
        self.assertEqual(self.cli(*args, '--section', '允许', code=2)['error'], 'legacy_root')

    def test_read_rejects_linked_files_and_directories(self):
        folder = self.base / 'outside'
        folder.mkdir()
        (folder / 'note.md').write_bytes(b'private')
        try:
            (self.root / 'topics').symlink_to(folder, target_is_directory=True)
            (self.root / 'MEMORY.md').symlink_to(folder / 'note.md')
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        for name in ('MEMORY.md', 'topics/note.md'):
            result = self.cli('read', '--root', self.root, '--file', name, code=2)
            self.assertEqual(result['error'], 'unavailable_file')
            self.assertNotIn('private', str(result))

    def test_plain_markdown_without_config_and_read_only(self):
        self.write('memory_summary.md', '# 入口\n[有效要求](MEMORY.md#协作)\n')
        self.write('MEMORY.md', '# 主记忆\n## 协作\n默认中文。\n[来源](notes/2026-10/2026-10-18-通用-语言.md)\n')
        self.write('notes/2026-10/2026-10-18-通用-语言.md', '# 语言\n- 来源：本次对话。\n')
        before = snapshot(self.root)
        report = status.inspect(self.root)
        self.assertTrue(report['ok'])
        self.assertTrue(report['entry'] and report['memory'])
        self.assertEqual(report['issues'], [])
        self.assertEqual(len(report['files']), 3)
        self.assertEqual(snapshot(self.root), before)
        self.assertFalse((self.root / 'config.toml').exists())

    def test_missing_root_is_not_created(self):
        missing = self.root / 'missing'
        self.assertFalse(status.inspect(missing)['ok'])
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(status.main(['status', '--portable', '--root', str(missing)]), 2)
        self.assertIn('检查不完整', output.getvalue())
        self.assertNotIn('未发现', output.getvalue())
        self.assertFalse(missing.exists())

    def test_empty_root_has_no_required_schema(self):
        report = status.inspect(self.root)
        self.assertTrue(report['ok'])
        self.assertFalse(report['entry'] or report['memory'])
        self.assertEqual(report['files'], [])

    def test_internal_links_checked_external_sources_and_examples_ignored(self):
        self.write('MEMORY.md', '''# 主记忆
[缺失](notes/missing.md)
[外部来源](../source.md)
[远程](https://example.invalid/source)
[绝对来源](/example/source.md)
[锚点](#主记忆)
```md
[占位](not-a-real-file.md)
```
''')
        report = status.inspect(self.root)
        self.assertEqual(len(report['issues']), 1)
        self.assertIn('notes/missing.md', report['issues'][0])

    def test_encoded_filename_and_fenced_links(self):
        self.write('notes/a b.md', '# 笔记\n')
        self.write('memory_summary.md', '[笔记](notes/a%20b.md)\n~~~md\n[示例](missing.md)\n~~~\n')
        self.assertEqual(status.inspect(self.root)['issues'], [])

    def test_portability_is_opt_in_and_reports_lines_without_body(self):
        self.write('MEMORY.md', r'''# 工作区
本机 `/workspace/private-name`
~~~
示例 /example/ignored
~~~
旧盘 `D:\private-name\Maple`
家目录 ~/private-name
共享盘 `\\server\private-name`
[原件](file:///private-name)
项目在D:\private-name\Maple
挂载在/mnt/private-name
[资料](/workspace/private-name)
命令 /help、/new 和 `/stop`，参数 cmd /c，站点路由 /admin
另一个挂载点 `/backup/private-name`
根目录文件 `/sample.md`
''')
        before = snapshot(self.root)
        ordinary = status.inspect(self.root)
        self.assertNotIn('portability', ordinary)
        report = status.inspect(self.root, portable=True)
        hints = report.pop('portability')
        self.assertEqual(report, ordinary)
        self.assertEqual(len(hints), 1)
        self.assertIn('MEMORY.md', hints[0])
        self.assertIn('2、6、7、8、9、10、11、12、14、15', hints[0])
        self.assertNotIn('private-name', str(hints))
        self.assertEqual(snapshot(self.root), before)

    def test_portable_links_stay_inside_and_do_not_probe_external_targets(self):
        self.write('MEMORY.md', '[笔记](notes/a%20b.md#导航)\n[远端](https://example.invalid/one?path=/mnt/sample)\n')
        self.write('notes/a b.md', '[入口](../MEMORY.md)\n[锚点](#导航)\n[远端](//example.invalid/page)\n')
        self.assertEqual(status.inspect(self.root, portable=True)['portability'], [])
        self.write('notes/source.md', '[原件][src]\n[src]: ../../external.md\n')
        self.write('notes/encoded.md', '[原件](%2Fexternal.md)\n')
        self.write('notes/root.md', '[原件](/backup)\n')
        self.write('notes/windows.md', r'[原件](..\..\external.md)')
        original = Path.is_file

        def guarded(path):
            self.assertTrue(path.is_relative_to(self.root))
            return original(path)

        with mock.patch.object(Path, 'is_file', guarded):
            report = status.inspect(self.root, portable=True)
        self.assertEqual(len(report['portability']), 4)
        for name in ('source', 'encoded', 'root', 'windows'):
            self.assertIn('notes/' + name + '.md', str(report['portability']))
        self.assertNotIn('external.md', str(report['portability']))

    def test_portable_link_case_does_not_depend_on_current_volume(self):
        self.write('MEMORY.md', '[笔记](notes/my%20note.md#正文)\n')
        self.write('notes/My Note.md', '# 正文')
        with redirect_stdout(io.StringIO()) as output:
            code = status.main(['status', '--root', str(self.root), '--portable', '--summary'])
        self.assertEqual(code, 0)
        self.assertIn('链接拼写与文件名不一致', output.getvalue())
        self.assertIn('notes/My Note.md', output.getvalue())

    def test_portable_names_cover_collisions_and_windows_components(self):
        # 不需要在当前文件系统上实际创建重名或保留名。
        paths = {'notes/Café.md', 'Notes/CAFE\u0301.md', 'CON.md', 'notes/a:b.md',
                 'notes/aux/ok.md', 'notes/a./ok.md', 'notes/console.md'}
        warnings = list(status.portable_names(paths, set()))
        self.assertEqual(len(warnings), 5)
        self.assertIn('Café.md', str(warnings))
        self.assertNotIn('console.md', str(warnings))
        self.assertEqual(list(status.portable_names({'notes/a.md', 'notes/b.md'}, set())), [])

    def test_parenthesized_and_escaped_link_destinations(self):
        self.write('notes/review(1).md', '# 笔记\n')
        self.write('notes/review(v1(2)).md', '# 笔记\n')
        self.write('notes/a b.md', '# 笔记\n')
        self.write('memory_summary.md', r'''# 入口
[笔记](notes/review(1).md)
[嵌套括号](notes/review(v1(2)).md "说明")
[转义括号](notes/review\(1\).md '说明')
[空格](<notes/a b.md> "说明")
[缺失](notes/missing(2).md)
''')
        before = snapshot(self.root)
        report = status.inspect(self.root)
        self.assertTrue(report['ok'])
        self.assertEqual(len(report['issues']), 1)
        self.assertIn('notes/missing(2).md', report['issues'][0])
        self.assertEqual(snapshot(self.root), before)

    def test_reference_links_resolve_used_definitions(self):
        self.write('notes/current(1).md', '# 当前要求\n')
        self.write('memory_summary.md', '''# 入口
[当前要求][Current Rule]
[CURRENT RULE][]
[current rule]
[缺失][missing]

[current   rule]: notes/current(1).md "当前版本"
[missing]: notes/missing.md
[unused]: notes/unused.md
''')
        before = snapshot(self.root)
        report = status.inspect(self.root)
        self.assertEqual(len(report['issues']), 1)
        self.assertIn('notes/missing.md', report['issues'][0])
        self.assertEqual(snapshot(self.root), before)

    def test_nested_brackets_in_link_labels_and_unclosed_outer_brackets(self):
        self.write('notes/existing.md', '# 已有\n')
        self.write('memory_summary.md', '''# 入口
[交接记录 [已有]](notes/existing.md)
[交接记录 [草案]](notes/handoff.md)
[多层 [v1 [草案]]](notes/deep.md)
[引用 [草案]][draft]
说明 [未闭合外层 [内层缺失](notes/inner.md) 尾注]

[draft]: notes/draft-missing.md
''')
        before = snapshot(self.root)
        report = status.inspect(self.root)
        self.assertTrue(report['ok'])
        self.assertEqual(len(report['issues']), 4)
        joined = '\n'.join(report['issues'])
        for expected in ('notes/handoff.md', 'notes/deep.md', 'notes/draft-missing.md', 'notes/inner.md'):
            self.assertIn(expected, joined)
        self.assertEqual(snapshot(self.root), before)

    def test_inline_code_links_and_definitions_are_ignored(self):
        self.write('memory_summary.md', '''# 入口
示例：`[标题](notes/example.md)`。
双反引号：``[标题](notes/example.md) ` [定义][rule]``。
跨行代码：`[标题](notes/example.md)
[rule]: notes/example.md
`。
[定义][rule]
```md
[rule]: notes/example.md
```
[真实缺失](notes/missing.md)
''')
        report = status.inspect(self.root)
        self.assertEqual(len(report['issues']), 1)
        self.assertIn('notes/missing.md', report['issues'][0])

    def test_unclosed_code_span_does_not_hide_following_links(self):
        self.write('memory_summary.md', '未闭合的 ` 只是文本。\n[缺失](notes/missing.md)\n')
        report = status.inspect(self.root)
        self.assertEqual(len(report['issues']), 1)
        self.assertIn('notes/missing.md', report['issues'][0])

    def test_malformed_external_links_do_not_abort_inspection(self):
        self.write('memory_summary.md', '''# 入口
[来源](http://[)
[来源](//[)
[缺失](notes/missing.md)
''')
        before = snapshot(self.root)
        with redirect_stdout(io.StringIO()) as output:
            code = status.main(['status', '--root', str(self.root), '--summary'])
        self.assertEqual(code, 0)
        self.assertIn('notes/missing.md', output.getvalue())
        self.assertEqual(snapshot(self.root), before)

    def test_unreadable_markdown_reports_failure_without_mutation(self):
        path = self.root / 'MEMORY.md'
        path.write_bytes(b'\xff\xfe')
        before = snapshot(self.root)
        report = status.inspect(self.root)
        self.assertFalse(report['ok'])
        self.assertIn('Markdown 无法读取', report['issues'][0])
        self.assertEqual(snapshot(self.root), before)

    def test_symlink_sources_are_never_read(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'secret.md').write_text('outside sentinel', encoding='utf-8')
        try:
            (self.root / 'linked').symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.write('MEMORY.md', '[来源](linked/secret.md)\n')
        original = Path.read_bytes
        def guarded(path):
            self.assertNotIn('linked', path.parts)
            self.assertNotIn('outside', path.parts)
            return original(path)
        with mock.patch.object(Path, 'read_bytes', guarded):
            report = status.inspect(self.root)
        self.assertEqual(len(report['files']), 1)
        self.assertTrue(any('符号链接' in issue for issue in report['issues']))

    def test_summary_limit_and_markdown_output(self):
        self.write('memory_summary.md', '文' * 3400)
        report = status.inspect(self.root)
        self.assertTrue(any('10,000' in issue for issue in report['issues']))
        rendered = status.render(report, summary=True)
        self.assertTrue(rendered.startswith('# XMemory'))
        self.assertNotIn('| 文件 |', rendered)
        self.assertIn('不判断记忆正确性', rendered)

    def test_default_root_is_user_home_not_cwd_or_legacy_environment(self):
        with mock.patch.object(Path, 'home', return_value=self.base), \
             mock.patch.dict(os.environ, {'XMEMORY_ROOT': str(self.root)}), \
             redirect_stdout(io.StringIO()) as output:
            code = status.main(['status'])
        self.assertEqual(code, 2)
        self.assertIn(str(self.base / '.agents' / 'memory'), output.getvalue())
        self.assertFalse((self.base / '.agents').exists())

    def test_explicit_diagnostic_root_before_and_after_command(self):
        for args in (['--root', str(self.root), 'status'], ['status', '--root', str(self.root), '--summary']):
            with self.subTest(args=args), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(status.main(args), 0)
            self.assertIn(str(self.root), output.getvalue())


if __name__ == '__main__':
    unittest.main()
