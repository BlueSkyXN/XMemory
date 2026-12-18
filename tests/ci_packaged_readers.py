"""只在解压后的发行包运行，用相邻的稀疏库探测原生记忆读取是否访问 SQLite。"""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


class PackagedReaderTests(unittest.TestCase):
    def test_read_one_long_file_without_touching_database(self):
        from client_readers import cli

        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.object(Path, "home", return_value=home))
        root = home / ".zcode/cli"
        db = root / "db/db.sqlite"
        db.parent.mkdir(parents=True)
        with db.open("xb") as stream:
            stream.truncate(4 * 1024**3)
        note = root / "memories/projects/maple/memory/topic.md"
        note.parent.mkdir(parents=True)
        text = "Sample\n" * 60000
        note.write_bytes(text.encode())
        opened = []

        def audit(event, args):
            if event in ("sqlite3.connect", "shutil.copyfile"):
                raise AssertionError(f"读取指定 Markdown 时触发了 {event}")
            if event == "open" and isinstance(args[0], (str, bytes)):
                path = Path(os.fsdecode(args[0]))
                if path == db:
                    raise AssertionError("读取 Markdown 时打开了会话库")
                if path == note and args[1] is not None:
                    opened.append(path)

        # 单独的测试进程中最后运行，审计钩子随进程退出。
        sys.addaudithook(audit)
        output = StringIO()
        with redirect_stdout(output):
            code = cli.main("zcode", ["memory", "read", "--path", str(note), "--format", "jsonl", "--max-chars", "6000"])
        self.assertEqual(code, 0)
        self.assertEqual(opened, [note])
        pages = [json.loads(line)["items"][0] for line in output.getvalue().splitlines()]
        self.assertEqual(len(pages), 70)
        self.assertEqual("".join(p["text"] for p in pages), text)
        self.assertIsNone(pages[-1]["next_text_offset"])
        self.assertEqual(list(db.parent.iterdir()), [db])


if __name__ == "__main__":
    scripts = Path(sys.argv[1])
    sys.path[:0] = [str(scripts), str(Path(__file__).resolve().parents[1])]
    import client_readers

    if Path(client_readers.__file__).parent != scripts / "client_readers":
        raise SystemExit("未加载解压后的读取器")
    unittest.main(module=None, argv=["unittest", "tests.test_file_first", "tests.test_reader_scope", "tests.test_dual_sources",
                                     "__main__.PackagedReaderTests"])
