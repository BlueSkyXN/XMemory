"""按会话 cwd 发现工作区；用户级与人设目录只纳入记忆文件。"""
from pathlib import Path
import re

from . import json_sessions
from ..memory import store, path_exists


def sessions(ctx):
    return json_sessions(ctx, ctx.root / 'projects')


def locate(ctx):
    target = getattr(ctx, 'memory_target', None)
    targets = list(getattr(ctx, 'memory_targets', None) or ([target] if target is not None else []))
    actual, supplied = set(), set(ctx.projects)
    from_paths = set()
    if not ctx.file_only or ctx.resolve_project:
        actual = {cwd for row in ctx.sessions for cwd in row['cwds']}
    elif targets and not supplied:
        for item in targets:
            if item.is_relative_to(ctx.root.resolve()):
                continue
            workspace = next((p for p in (item, *item.parents)
                              if p.name == 'memory' and p.parent.name == '.workbuddy'), None)
            if workspace is not None:
                cwd = str(workspace.parent.parent)
                from_paths.add(cwd)
                supplied.add(cwd)
    elif not targets and not supplied:
        ctx.warnings.append('workspace_project_required: 工作区记忆需指定 --project 或已知记忆目录')
    if getattr(ctx, 'command', None) != 'projects':
        ctx.warnings.extend(w for warnings in ctx.session_warnings.values() for w in warnings)
    result = []
    for cwd in sorted(actual | supplied):
        if (Path(cwd) / '.workbuddy').resolve() == ctx.root.resolve():
            continue
        path = Path(cwd) / '.workbuddy/memory'
        if path.is_dir() or path_exists(cwd) == 'unmounted':
            basis = 'session_cwd' if cwd in actual else 'project_arg'
            result.append(store(path, 'workbuddy-workspace', 'project', [cwd],
                                'workspace_path' if cwd in from_paths else basis))
    user = [ctx.root / 'MEMORY.md'] + sorted((ctx.root / 'memory').glob('*'))
    user = [p for p in user if p.is_file()]
    if user:
        result.append(store(ctx.root, 'workbuddy-user', 'user', files=user))
    for path in ctx.store_directories(ctx.root, 'user-*'):
        if path.is_dir():
            files = [p for p in path.iterdir() if p.is_file() and (p.suffix == '.md' or p.name.endswith('.bak'))]
            result.append(store(path, 'workbuddy-persona', 'user', files=files))
    return result


def role(item, path):
    if path.name.endswith('.bak'):
        return 'backup'
    if item['layout'] == 'workbuddy-persona':
        if path.name == 'USER.md':
            return 'profile'
        if path.name in ('IDENTITY.md', 'SOUL.md'):
            return 'persona'
    if path.name == 'MEMORY.md' or re.fullmatch(r'[0-9a-fA-F-]+_memory\.md', path.name):
        return 'consolidated'
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}\.md', path.name):
        return 'daily'
    return 'unknown'
