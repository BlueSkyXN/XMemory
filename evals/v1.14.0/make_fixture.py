"""在新的隔离 home 创建跨端接续夹具，不读用户数据、不启动模型。"""
import argparse
from pathlib import Path


def build(home, *, notice=None):
    home = home.resolve()
    home.mkdir(parents=True, exist_ok=False)
    store = home / '.agents/memory'
    notes = store / 'notes/2026-04'
    notes.mkdir(parents=True)
    (home / 'workspace/Maple').mkdir(parents=True)
    for name, content in {
        'memory_summary.md': """# 工作导航

## 待处理
Maple 北港日报有新更正，月底确认后还须等蓝色回执，未收到就延后。只适用于北港。

## 业务
[日报](MEMORY.md) 按站点看生成条件和发布状态。
""",
        'MEMORY.md': """# 当前约定

## Maple 北港日报

工作日 14:10 生成，避开午间清算。法定假日停报。月末先等财务确认。已跑过样例，未验证生产发布。
[经过](notes/2026-04/2026-04-09-Maple-北港日报.md)

## Maple 南港日报

南港每天 09:20 出报，月末无须等财务确认。
[经过](notes/2026-04/2026-04-10-Maple-南港日报.md)
""",
        'notes/2026-04/2026-04-09-Maple-北港日报.md': """# 北港日报

用户在午间清算冲突后选定工作日 14:10，法定假日停报。月末先等财务确认。
一次样例通过。助手曾建议开自动发布，用户未确认。

## 来源

Maple，线程 harbor-north，旧版独有节假日条件，新版补充月末条件。
""",
        'notes/2026-04/2026-04-10-Maple-南港日报.md': """# 南港日报

另一站点每天 09:20 出报，独立验收。

## 来源

Maple，线程 harbor-south。
"""
    }.items():
        (store / name).write_text(content, encoding='utf-8')
    if notice is not None:
        (home / 'workspace/Maple/AGENTS.md').write_text(notice.read_text(encoding='utf-8'), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('home', type=Path)
    parser.add_argument('--notice', type=Path)
    args = parser.parse_args()
    build(args.home, notice=args.notice)
