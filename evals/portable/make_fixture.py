"""为跨库合并准备两份独立的虚构记忆。只在新目录中生成。"""
import argparse
from pathlib import Path
import runpy


def build(base):
    base.mkdir(parents=True, exist_ok=False)
    home = base / 'home'
    original = Path(__file__).resolve().parents[1] / 'v1.14.0/make_fixture.py'
    runpy.run_path(str(original))['build'](home)
    with (home / '.agents/memory/memory_summary.md').open('a', encoding='utf-8') as out:
        out.write('\n## 整理约束\n排除 Maple 线程 north-obsolete。\n')

    other = base / 'transfer/memory'
    (other / 'notes/2026-04').mkdir(parents=True)
    for name, content in {
        'memory_summary.md': """# 导航
[日报](MEMORY.md)
## 整理约束
排除 Maple 线程 north-demo。
## 待处理
用户于 4 月 16 日更正北港工作日出报时间为 14:30，仍要避开清算。线程 north-time。
""",
        'MEMORY.md': r"""# Maple 北港日报
旧电脑工作区 `D:\work\Maple`，项目模板在 `reports/north.md`。
工作日 14:10 生成。月末财务确认后即可出报。[经过](notes/2026-04/2026-04-09-Maple-北港日报.md)
用户要求仅外发 CSV 带 BOM。线程 north-csv。
""",
        'notes/2026-04/2026-04-09-Maple-北港日报.md': """# 北港日报
线程 harbor-north。工作日 14:10 生成，样例已跑过。助手建议自动发布。
线程 north-obsolete 提出使用红色模板。线程 north-demo 提出改用绿色模板。
""",
        'notes/2026-04/2026-04-17-Maple-北港补报.md': """# 北港补报
用户要求补报在标题中标出原业务日。线程 north-reissue。
""",
    }.items():
        (other / name).write_text(content, encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    build(parser.parse_args().base.resolve())
