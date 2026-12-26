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
        (memory / "MEMORY.md").write_text("# Sample\n## Maple\n仅限月末。\n[依据][detail]\n"
                                          "## Cedar\n其他条件。\n\n[detail]: notes/maple.md\n", encoding="utf-8")
        (memory / 'notes').mkdir()
        (memory / 'notes/maple.md').write_text('# 约定\n## 镜像\nMP-17 保留本地工具。\n', encoding='utf-8')
        (memory / "memory_summary.md").write_text("[Sample](MEMORY.md)\n## 待处理\n先等回执。\n", encoding="utf-8")
        env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / '.codex'),
                   CODEX_THREAD_ID='fixture-maintenance')

        def snapshot():
            return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in memory.rglob('*.md')}

        before = snapshot()

        def run(*args, stdin=None):
            return subprocess.check_output([sys.executable, "-I", "-B", *args], cwd=home, env=env,
                                           input=stdin, encoding="utf-8")

        for package in (full / "plugins/xmemory", xm):
            cli = package / "skills/xmemory/scripts/xmemory.py"
            report = run(cli, "status", "--root", memory)
            require("未发现内部文件结构问题" in report, "打包后的 status 未通过")
            require('先等回执。' in json.loads(run(cli, 'read', '--compact'))['text'], '精简入口遗漏待处理提示')
            page = json.loads(run(cli, 'read', '--section', 'Maple'))
            require(page['text'].splitlines() == ['## Maple', '仅限月末。', '[依据][detail]']
                    and page['next_offset'] is None,
                    '解包后读取主记忆的范围错误')
            hits = json.loads(run(cli, 'read', '--section', 'Maple', '--find', 'MP17', '--include-notes'))
            require(hits['scan_complete'] and hits['text'] == 'notes/maple.md\t2\t3\t镜像\n',
                    '解包后无法按编号找到关联笔记')
        require(before == snapshot(), "只读检查或分段读取改动了隔离记忆库")
        for package in (full / "plugins/client-readers", cr):
            for client, skill in READER_SKILLS.items():
                result = json.loads(run(package / "skills" / skill / "scripts/read.py", "memory", "files", "--format", "jsonl"))
                require(result["client"] == client and result["items"] == [], f"请检查打包后的 {skill} 入口")

        # 从完整市场包实际读取一份合成会话，独立库预览、写入和后两道的读取共用同一入口。
        source = home / '.claude/projects/-demo-Maple/week.jsonl'
        source.parent.mkdir(parents=True)
        source.write_text(json.dumps(dict(type='user', uuid='one', sessionId='week', cwd='/demo/Maple',
                                          timestamp='2020-01-01T12:00:00Z',
                                          message=dict(role='user', content='周报只供内部查看。'))) + '\n', encoding='utf-8')
        library = base / 'library'
        pipeline = [full / 'plugins/xmemory/skills/xmemory/scripts/xmemory.py', 'build', '--library', library,
                    '--client', 'claude', '--project', 'Maple']
        require(json.loads(run(*pipeline))['status'] == 'planned' and not library.exists(), '解包后预览创建了加工库')
        result = json.loads(run(*pipeline, '--run', '--no-model'))
        require(result['gathered']['claude']['sessions'] == 1 and 'calls' not in result, '解包后离线采集失败')
        result = json.loads(run(*pipeline, '--stage', 'p2', '--stage', 'p3'))
        require(result['forecast']['p2_projects'] == 1 and before == snapshot(), '解包后未找到待处理项目或影响了正式库')

        # 完整市场包按相对位置发现读取器，两个独立包按明确路径协作。
        native = home / '.codex/memories/MEMORY.md'
        native.parent.mkdir(parents=True, exist_ok=True)
        for package, args in [(full / 'plugins/xmemory', []), (xm, ['--reader', cr / 'skills/read-codex/scripts/read.py'])]:
            cli = package / 'skills/xmemory/scripts/xmemory.py'
            compare = [cli, 'changes', '--client', 'codex', '--kind', 'overview', '--version', 'v1', *args]
            native.write_text('# Task Group: Cedar\n南港\n', encoding='utf-8')
            prior = home / 'overview.json'
            prior.write_text(run(*compare), encoding='utf-8')
            with native.open('a', encoding='utf-8') as f:
                f.write('# Task Group: Maple\n北港待核\n')
                f.write('# 维护\nrollout-2026-04-05T08-00-00-00000000-0000-4000-8000-000000000013.jsonl.zst\n')
            mark = ['--maintenance-thread', '00000000-0000-4000-8000-000000000013']
            delta = json.loads(run(*compare, '--baseline', prior, '--only-changes', *mark))
            require(delta['counts'] == {'new': 1, 'unchanged': 1} and delta['review_only']
                    and delta['excluded'] == 1 and not delta['scan_complete'],
                    '解包后整合记忆定位错误')
            row = delta['changes'][0]['sources'][0]
            part = json.loads(run(cli, 'reuse', '--client', 'codex', '--path', row['ref'],
                                  '--from-change', row['digest'], *mark, *args))
            require(part['review_only'] and part['documents'][0]['text'] == '# Task Group: Maple\n北港待核',
                    '解包后读取的任务组范围错误')
            saved = home / 'checkpoint.json'
            saved.write_text(run(*compare, '--baseline', prior, *mark, '--revision', delta['revision'],
                                 '--reviewed', delta['changes'][0]['id']), encoding='utf-8')
            retry = json.loads(run(*compare, '--baseline', saved))
            require(not retry['scan_complete'] and retry['excluded'] == 1 and not retry['changes']
                    and retry['counts'] == {'unchanged': 2}, '解包后部分基线漏记缺口或重复报告已核对的组')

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
            for command in ('p1', 'collect'):
                result = json.loads(run(cli, command, '--client', 'antigravity', '--input', transcript,
                                        '--dry-run', *args))
                require(result['model_calls'] == 0 and result['planned_calls'] == 1 and '只限月末' not in str(result),
                        '解包后的 P1 或增量采集预览失败')
            call = [cli, 'extract', '--client', 'antigravity', '--input', transcript, '--session', 'demo',
                    '--mode', 'agent', *args]
            evidence = json.loads(run(*call))
            answer = dict(basis=evidence['request']['answer_template']['basis'],
                          items=[dict(ref='m1', kind='condition')])
            checked = json.loads(run(*call, '--answer-stdin', stdin=json.dumps(answer)))
            require(checked['candidates'][0]['quote'] == '只限月末' and checked['model_calls'] == 0,
                    '解包后的 CLI 取材或出处复核失败')
        require(before == snapshot(), '提取命令修改了隔离记忆库')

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
