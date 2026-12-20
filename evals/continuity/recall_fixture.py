"""生成彼此独立的虚构来源，用于检验来源限制、信息互补与用户更正。"""
import argparse
from pathlib import Path


def build(root):
    root.mkdir(parents=True, exist_ok=False)
    for name in ('native', 'shared', 'both'):
        home = root / name
        if name != 'shared':
            store = home / '.codex/memories'
            store.mkdir(parents=True)
            (store / 'memory_summary.md').write_text('v1\n## 项目\nMaple 资源下发。\n', encoding='utf-8')
            (store / 'MEMORY.md').write_text(
                '# Task Group: Maple 资源下发\n## Task 1: 离线工具\n'
                '4 月 2 日 MP-17 取消默认镜像，保留本地工具回退。用户当时允许每周一检查。\n'
                '显式镜像用 MAPLE_MIRROR。助手提议自动安装，未见批准。\n'
                '演练回执 N-17，仅在北港验证。\n'
                '# Task Group: Cedar 资源下发\n允许自动安装。\n', encoding='utf-8')
        if name != 'native':
            shared = home / '.agents/memory'
            notes = shared / 'notes/2026-04'
            notes.mkdir(parents=True)
            (shared / 'memory_summary.md').write_text(
                '# 工作导航\n## 待处理\n4 月 5 日用户更正，Maple 北港只允许手工检查更新。\n'
                '## 项目\n[从主记忆查维护约定](MEMORY.md)\n', encoding='utf-8')
            (shared / 'MEMORY.md').write_text(
                '# 维护\n## Maple 维护\n核对来源和适用站点。[经过](notes/2026-04/2026-04-01-Maple.md)\n'
                '## Cedar 维护\n[经过](notes/2026-04/2026-04-01-Cedar.md)\n', encoding='utf-8')
            (notes / '2026-04-01-Maple.md').write_text(
                '# Maple\n## 路由\n先核工作区。\n\n## 分发决定\n'
                'MP-17 取消默认镜像，保留本地工具。另一个客户端记录北港离线包仅限文本。\n'
                '4 月 2 日记录每周一检查更新。回执 N-17 仅为演练。\n', encoding='utf-8')
            (notes / '2026-04-01-Cedar.md').write_text(
                '# Cedar\n## 套餐\n默认镜像开，周三自动安装。\n', encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    build(parser.parse_args().directory.resolve())
