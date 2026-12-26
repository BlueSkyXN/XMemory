#!/usr/bin/env python3
"""从同一份运行代码生成可直接拷走的 xmem 目录，无需安装 Skill。"""
import argparse
from pathlib import Path
import shutil

from check_package import ROOT, SCRIPTS, check
from build_client_readers import check as check_readers
from sync_client_readers import SKILLS


def build(output: Path):
    plugin = ROOT / 'plugins/client-readers'
    errors = check() + check_readers(plugin)
    if errors:
        raise ValueError(errors)
    output.mkdir(parents=True, exist_ok=False)
    runtime = ROOT / 'plugins/xmemory/skills/xmemory/scripts'
    for name in sorted(SCRIPTS):
        shutil.copyfile(runtime/name, output/('xmem' if name == 'xmemory.py' else name))
    (output/'xmem').chmod(0o755)
    shutil.copyfile(ROOT/'tools/xmemory_openai.py', output/'xmemory_openai.py')
    shutil.copyfile(ROOT/'LICENSE', output/'LICENSE')
    references = runtime.parent / 'references'
    shutil.copyfile(references/'collection.md', output/'README.md')
    shutil.copyfile(references/'build.md', output/'build.md')
    for skill in SKILLS.values():
        src = plugin/'skills'/skill/'scripts'
        dst = output/'readers'/skill/'scripts'
        for script in src.rglob('*.py'):
            path = dst/script.relative_to(src)
            path.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(script, path)
    return output/'xmem'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='新建的独立程序目录')
    target = parser.parse_args().output.resolve()
    if target.exists():
        parser.error('输出目录已存在，请选择新目录')
    print(build(target))
