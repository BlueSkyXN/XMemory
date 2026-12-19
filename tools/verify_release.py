#!/usr/bin/env python3
"""核对正式发行的六个文件。仅在只读构建任务中解压并执行隔离验收。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

from sync_client_readers import ROOT, SKILLS as READER_SKILLS


def require(valid, message):
    if not valid:
        raise ValueError(message)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def versions():
    def version(name):
        path = ROOT / "plugins" / name / "plugin.json"
        value = json.loads(path.read_text(encoding="utf-8"))["version"]
        require(re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", value), f"请检查 {name} 版本号")
        return value
    return version("xmemory"), version("client-readers")


def assets(directory, xmemory, readers):
    """只允许三个安装包及同名校验文件。发布任务只读字节，不执行产物中的代码。"""
    archives = [f"XMemory-{xmemory}.zip", f"XMemory-{xmemory}-skills.zip",
                f"ClientReaders-{readers}-skills.zip"]
    expected = {name + suffix for name in archives for suffix in ("", ".sha256")}
    require({p.name for p in directory.iterdir()} == expected, "请核对发行目录，必须恰好包含三个 ZIP 和三个校验文件")
    result = {}
    for name in sorted(expected):
        path = directory / name
        require(path.is_file() and not path.is_symlink(), f"附件必须是普通文件 {name}")
        data = path.read_bytes()
        result[name] = {"size": len(data), "digest": "sha256:" + sha256(data)}
    for name in archives:
        digest = result[name]["digest"].removeprefix("sha256:")
        require((directory / (name + ".sha256")).read_bytes() == f"{digest}  {name}\n".encode(),
                f"外部 SHA256 不匹配，请重新构建 {name}")
    return result


def fingerprint(files, commit):
    return sha256(json.dumps([commit, files], sort_keys=True).encode())


def verify_zip(path, expected, target):
    prefix = path.stem + "/"
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        require(len(names) == len(set(names)) and set(names) == {prefix + k for k in [*expected, "SHA256SUMS"]},
                f"{path.name} 的文件清单与源码不一致")
        sums = []
        for key, source in sorted(expected.items()):
            data = archive.read(prefix + key)  # ZipFile.read 同时核对 CRC。
            require(data == source.read_bytes(), f"{path.name} 中 {key} 与源码不一致")
            sums.append(f"{sha256(data)}  {key}\n")
        require(archive.read(prefix + "SHA256SUMS") == "".join(sums).encode(), f"{path.name} 内部 SHA256 不匹配")
        archive.extractall(target)
    return target / path.stem


def unpack(directory, target, xmemory, readers):
    def tree(folder):
        return {p.relative_to(folder).as_posix(): p for p in folder.rglob("*")
                if p.is_file() and ".DS_Store" not in p.relative_to(folder).parts}

    full = {"INSTALL.md": ROOT / "docs/release-install.md", "tools/xmemory_openai.py": ROOT / "tools/xmemory_openai.py"}
    for name in ("plugins/marketplace.json", ".claude-plugin/marketplace.json", ".agents/plugins/marketplace.json"):
        full[name] = ROOT / name
    for plugin in ("xmemory", "client-readers"):
        full.update({f"plugins/{plugin}/{k}": p for k, p in tree(ROOT / "plugins" / plugin).items()})
    marketplace = verify_zip(directory / f"XMemory-{xmemory}.zip", full, target)
    portable = []
    for plugin, label, extras in (("xmemory", f"XMemory-{xmemory}", ["LICENSE"]),
                                  ("client-readers", f"ClientReaders-{readers}", ["LICENSE", "README.md", "docs/validation.md"])):
        root = ROOT / "plugins" / plugin
        members = {"skills/" + k: p for k, p in tree(root / "skills").items()}
        members.update({k: root / k for k in extras})
        if plugin == "xmemory":
            members["INSTALL.md"] = full["INSTALL.md"]
            members["tools/xmemory_openai.py"] = full["tools/xmemory_openai.py"]
        portable.append(verify_zip(directory / f"{label}-skills.zip", members, target))
    return marketplace, *portable


def smoke(directory, xmemory, readers):
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp).resolve()
        full, xm, cr = unpack(directory, base, xmemory, readers)
        home = base / "home"
        memory = home / ".agents/memory"
        memory.mkdir(parents=True)
        (memory / "MEMORY.md").write_text("# Sample\n## Maple\n仅限月末。\n## Cedar\n其他条件。\n", encoding="utf-8")
        (memory / "memory_summary.md").write_text("[Sample](MEMORY.md)\n## 待处理\n先等回执。\n", encoding="utf-8")
        env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in memory.iterdir()}

        def run(*args, stdin=None):
            return subprocess.check_output([sys.executable, "-I", "-B", *args], cwd=home, env=env,
                                           input=stdin, encoding="utf-8")

        for package in (full / "plugins/xmemory", xm):
            cli = package / "skills/xmemory/scripts/xmemory.py"
            report = run(cli, "status", "--root", memory)
            require("未发现内部文件结构问题" in report, "打包后的 status 未通过")
            require('先等回执。' in json.loads(run(cli, 'read', '--compact'))['text'], '精简入口遗漏待处理提示')
            page = json.loads(run(cli, 'read', '--section', 'Maple'))
            require(page['text'].splitlines() == ['## Maple', '仅限月末。'] and page['next_offset'] is None,
                    '解包后读取主记忆的范围错误')
        require(before == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in memory.iterdir()},
                "只读检查或分段读取改动了隔离记忆库")
        for package in (full / "plugins/client-readers", cr):
            for client, skill in READER_SKILLS.items():
                result = json.loads(run(package / "skills" / skill / "scripts/read.py", "memory", "files", "--format", "jsonl"))
                require(result["client"] == client and result["items"] == [], f"请检查打包后的 {skill} 入口")

        # 完整市场包按相对位置发现读取器，两个独立包按明确路径协作。只用虚构问答。
        transcript = home / 'audit.jsonl'
        transcript.write_text(json.dumps(dict(client='antigravity', session_id='demo', id='q1', seq=1,
                                              role='user', kind='message', text='只限月末')) + '\n', encoding='utf-8')
        for package, args in [(full / 'plugins/xmemory', []),
                              (xm, ['--reader', cr / 'skills/read-antigravity/scripts/read.py'])]:
            cli = package / 'skills/xmemory/scripts/xmemory.py'
            compare = [cli, 'changes', '--client', 'antigravity', '--kind', 'sessions',
                       '--input', transcript, *args]
            initial = run(*compare)
            require('只限月末' not in initial and json.loads(initial)['tracked'] == 1,
                    '解包后的会话清单泄露正文或缺少来源')
            prior = home / 'prior.json'
            prior.write_text(initial, encoding='utf-8')
            delta = json.loads(run(*compare, '--baseline', prior, '--only-changes'))
            require(not delta['changes'] and delta['counts'] == {'no_activity_signal': 1},
                    '解包后的同源复核误报会话变化')
            call = [cli, 'extract', '--client', 'antigravity', '--input', transcript, '--session', 'demo',
                    '--mode', 'agent', *args]
            evidence = json.loads(run(*call))
            answer = dict(basis=evidence['request']['answer_template']['basis'],
                          items=[dict(ref='m1', kind='condition')])
            checked = json.loads(run(*call, '--answer-stdin', stdin=json.dumps(answer)))
            require(checked['candidates'][0]['quote'] == '只限月末' and checked['model_calls'] == 0,
                    '解包后的 CLI 取材或出处复核失败')
        require(before == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in memory.iterdir()},
                '提取命令修改了正式内容')

        # 六份运行时已逐字节核对。先导入解压包，再复用已有的范围、分页、WAL 用例。
        scripts = cr / "skills/read-zcode/scripts"
        run(ROOT / "tests/ci_packaged_readers.py", scripts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    xmemory, readers = versions()
    files = assets(args.directory, xmemory, readers)
    smoke(args.directory, xmemory, readers)
    digest = fingerprint(files, os.environ.get("GITHUB_SHA", ""))
    print("已核对三个 ZIP、内外 SHA256、解压后的入口和读取器回归", digest)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
            print(f"bundle={digest}", file=stream)


if __name__ == "__main__":
    main()
