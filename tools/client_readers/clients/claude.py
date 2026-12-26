"""Claude Code 的有损目录编码；归属必须与该目录全部 cwd 比对。"""
from pathlib import Path
import re

from . import json_sessions
from ..common import epoch
from ..memory import inode, store


# 旧 CLI 把本地命令和输出保存为无 origin 的单个字符串，带完整的协议标签。
_LOCAL_OUTPUT = re.compile(r'<(local-command-stdout|local-command-stderr)>(.*)</\1>', re.DOTALL)
_COMMAND_NAME = r'<command-name>[^<]*</command-name>'
_COMMAND_MESSAGE = r'<command-message>[^<]*</command-message>'
_LOCAL_COMMAND = re.compile(rf'(?:{_COMMAND_NAME}\s*{_COMMAND_MESSAGE}|{_COMMAND_MESSAGE}\s*{_COMMAND_NAME})'
                            r'\s*<command-args>.*</command-args>', re.DOTALL)


def attachment_kind(row):
    """执行中插话的外层 renderedRole 可以是 system，只认内层明确的人类输入。"""
    if row.get('isMeta') or row.get('isCompactSummary'):
        return 'metadata'
    item = row.get('attachment')
    if not isinstance(item, dict) or not isinstance(item.get('type'), str):
        return 'unsupported'
    if item['type'] != 'queued_command':
        return 'unsupported' if 'prompt' in item or item.get('humanTurn') else 'metadata'
    origin = item.get('origin')
    kind = origin.get('kind') if isinstance(origin, dict) else None
    if kind == 'task-notification':
        return 'metadata'
    if (kind != 'human' or item.get('humanTurn') is not True or item.get('commandMode') != 'prompt'
            or not isinstance(item.get('prompt'), str) or not item['prompt'].strip()):
        return 'unsupported'
    return 'body'


def queued_timestamp(row):
    """只用已确认的人类插话时间扩展会话活动范围。"""
    if attachment_kind(row) == 'body':
        stamp = row['attachment'].get('timestamp')
        if isinstance(stamp, str) and epoch(stamp, None) is not None:
            return stamp
    return None


def queued_message(row):
    """已确认的人类插话沿用普通 user 消息的分块、预检与定位流程。"""
    item = row['attachment']
    stamp = queued_timestamp(row) or row.get('timestamp')
    return dict(row, type='user', origin=item['origin'], timestamp=stamp, source_uuid=item.get('source_uuid'),
                message={'id': item.get('source_uuid'), 'content': item['prompt']})


def message_content(row, role, content):
    if row.get('isCompactSummary') is True:
        return 'context', 'summary', content
    if role == 'user':
        origin = row.get('origin')
        if isinstance(origin, dict) and origin.get('kind') is not None:
            if origin['kind'] != 'human':
                return 'context', 'system_message', content
        elif isinstance(content, str):
            output = _LOCAL_OUTPUT.fullmatch(content.strip())
            if output:
                return 'tool', 'tool_result', output[2]
            if _LOCAL_COMMAND.fullmatch(content.strip()):
                return 'user', 'user_command', content
    return role, 'message', content


def encode(path):
    return re.sub(r'[^A-Za-z0-9]', '-', path)


def project_directory_candidate(name, projects):
    """编码有损，仅用于缩小候选；实际归属仍核对原生 cwd。"""
    for project in projects:
        path = Path(project).expanduser()
        for alias in (path, path.resolve()):
            if alias == Path(alias.anchor):
                return True
            key = encode(str(alias)).casefold()
            if name.casefold() == key or name.casefold().startswith(key + '-'):
                return True
    return False


def sessions(ctx):
    return json_sessions(ctx, ctx.root / 'projects')


def owners_by_directory(ctx):
    result = {}
    root = ctx.root / 'projects'
    for row in ctx.sessions:
        try:
            directory = Path(row['source']).relative_to(root).parts[0]
        except (ValueError, IndexError):
            continue
        result.setdefault(directory, set()).update(row['cwds'])
    return result


def project_stores(ctx, layout):
    root = ctx.root / 'projects'
    for_projects = getattr(ctx, 'command', None) == 'projects'
    scoped = ctx.client == 'claude' and not for_projects
    need_owners = not ctx.file_only or ctx.resolve_project
    directories = {} if scoped or not need_owners else owners_by_directory(ctx)
    target = getattr(ctx, 'memory_target', None)
    targets = (getattr(ctx, 'memory_targets', []) or ([target] if target else [])) if scoped else []
    paths = ctx.store_directories(root, '*/memory')
    result = []
    for path in paths:
        name = path.parent.name
        if scoped and ctx.file_only and ctx.projects and not targets and not project_directory_candidate(name, ctx.projects):
            continue
        resolved = path.resolve()
        selected = not targets or any(t.is_relative_to(resolved) for t in targets)
        if not selected:
            key = inode(path)
            selected = key is not None and any(inode(parent) == key for t in targets for parent in (t, *t.parents))
        if ctx.file_only and not selected:
            continue
        if scoped and selected and need_owners:
            directory = str(path.parent)
            if directory not in ctx._directory_sessions:
                ctx._directory_sessions[directory] = json_sessions(ctx, path.parent)
            directories[name] = {cwd for row in ctx._directory_sessions[directory] for cwd in row['cwds']}
        actual = {cwd for cwd in directories.get(name, ()) if encode(cwd) == name} if selected else set()
        supplied = {cwd for cwd in ctx.projects if encode(cwd) == name}
        owners = actual | supplied
        # 仅在有 cwd 而已知编码无法解释目录时报告未知布局；无会话仍为 orphan。
        status = 'unsupported' if not owners and directories.get(name) else None
        warnings = [warning for source, values in ctx.session_warnings.items()
                    if Path(source).is_relative_to(path.parent) for warning in values] if not for_projects else []
        result.append(store(path, layout, 'project', owners,
                            'encoded_cwd' if actual else ('project_arg' if supplied else 'none'), status,
                            _warnings=list(warnings), _session_warnings=warnings, _ownership_skipped=not selected))
    return result


def locate(ctx):
    return project_stores(ctx, 'claude-project')


def role(item, path):
    return 'index' if path.name == 'MEMORY.md' else ('topic' if path.suffix == '.md' else 'unknown')
