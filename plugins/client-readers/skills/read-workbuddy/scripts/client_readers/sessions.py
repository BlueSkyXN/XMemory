"""定位原生会话，按作者与事件类型读取或检索可见内容。"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys

from .common import (CLIENTS, MAX_LINE, MEDIA_PLACEHOLDER, TEXT_TYPES, PrivacyReport, ReaderError, columns,
                     database, database_request, epoch, fingerprint, iso, json_rows, jsonl_stem, metadata_rows, parse_iso,
                     recent_activity, redact, scrub, tool_text, visible_text, zstd_rows, is_notice)
from . import portable, runtime


TOOL_KINDS = ('tool_call', 'tool_result')
# 用于单会话问答的一致读取。普通交互式分页仍有独立的行数和字符上限。
MAX_DIALOGUE_BYTES = 8 * 1024 * 1024
EVENT_KINDS = ('message', 'commentary', 'user_command', *TOOL_KINDS, 'summary', 'attachment', 'agent_message', 'system_message')
VIEWS = {
    'dialogue': (None, ('message', 'user_command')),
    'evidence': (None, ('message', 'user_command', 'tool_result')),
    'user': ('user', ('message', 'user_command')),
    'assistant': ('assistant', ('message',)),
    'process': (None, ('commentary', 'tool_call', 'tool_result', 'agent_message')),
    'full': (None, EVENT_KINDS),
}


def selected_filter(args):
    view = getattr(args, 'view', None)
    if args.action == 'list':
        if view or args.kind or args.role or args.include_tools:
            raise ReaderError('event_filter_requires_read_or_search: list 只列会话元数据')
        return None, (), 'session_metadata'
    if getattr(args, 'time_basis', 'activity') != 'activity':
        raise ReaderError('time_basis_requires_list: read/search 已按逐条事件时间过滤')
    if view:
        if args.role:
            raise ReaderError('view_conflicts_with_role: --view 已定义作者与事件范围；精确组合请用 --role 与 --kind')
        role, kinds = VIEWS[view]
        return role, kinds, view
    if args.kind:
        return args.role, tuple(dict.fromkeys(args.kind)), 'selected_events'
    if args.include_tools:
        return args.role, EVENT_KINDS, 'selected_events'
    if args.role == 'tool':
        return args.role, ('tool_result',), 'selected_events'
    if args.role == 'context':
        return args.role, ('summary', 'system_message'), 'selected_events'
    return args.role, ('message',), 'selected_events' if args.role else 'messages_only'


def defaults(client):
    home = Path.home()
    return {
        "codex": [home / ".codex/sessions", home / ".codex/archived_sessions"],
        "claude": [home / ".claude/projects"],
        "workbuddy": [home / ".workbuddy/projects"],
        "zcode": [home / ".zcode/cli/db/db.sqlite"],
        "qodercn": [home / ".qoder-cn/projects",
                     home / "Library/Application Support/com.qodercn.app.stable/main.sqlite"],
        "antigravity": [home / ".gemini/antigravity-cli"],
    }[client]


def summary(client, variant, sid, path, **kw):
    return dict(client=client, variant=variant, session_id=str(sid),
                session_ref=f"{client}:{variant}:{sid}", source=str(path), **kw)


def content_supported(content, ignored_types=()):
    if isinstance(content, str):
        return True
    if not isinstance(content, list):
        return False
    for block in content:
        if not isinstance(block, dict):
            return False
        typ = block.get("type")
        if not isinstance(typ, str):
            return False
        if typ in TEXT_TYPES:
            if not isinstance(block.get("text"), str):
                return False
        elif typ not in {"tool_use", "tool_result", "image", "input_image", "file", "document",
                         "thinking", "reasoning", "redacted_thinking", "encrypted_content",
                         "reasoning_content", "encrypted_reasoning"} and typ not in ignored_types:
            return False
    return True


def json_record_kind(client, row):
    """先判断正文形状，再应用查询条件；未知正文不能伪装为元数据。"""
    typ = row.get("type")
    if not isinstance(typ, str):
        return "unsupported"
    if client == "codex":
        # token_usage_record/world_state/inter_agent_communication_metadata 实测为
        # 0.16x 的遥测与状态信封（timestamp/ordinal/type/payload），不含对话正文。
        if typ in {"session_meta", "turn_context", "event_msg", "token_usage_record",
                   "world_state", "inter_agent_communication_metadata"}:
            return "metadata"
        if typ in {"response_item", "compacted"}:
            p = row.get("payload")
            if not isinstance(p, dict):
                return "unsupported"
            if typ == "compacted":
                return "body" if isinstance(p.get("message"), str) else "unsupported"
            kind = p.get("type")
            if not isinstance(kind, str):
                return "unsupported"
            if kind == "reasoning" or p.get("channel") == "analysis" or (
                    kind == "message" and p.get("role") in ("system", "developer")):
                return "metadata"
            # 这些控制项不带可见对话。遇到新增字段仍按未知记录报告。
            if kind == "configuration_update" and set(p) == {"type", "reasoning"} and isinstance(p["reasoning"], dict):
                return "metadata"
            if kind == "compaction_trigger" and set(p) == {"type"}:
                return "metadata"
            if kind == "context_compaction" and set(p) <= {
                    "type", "id", "encrypted_content", "internal_chat_message_metadata_passthrough"}:
                return "metadata"
            if kind == "additional_tools" and p.get("role") == "developer" and isinstance(p.get("tools"), list):
                return "metadata"
            if kind == "message":
                return "body" if p.get("role") in ("user", "assistant") and content_supported(p.get("content")) else "unsupported"
            if kind == "agent_message":
                valid = content_supported(p.get("content"), {"encrypted_content"}) and all(
                    p.get(key) is None or isinstance(p[key], str) for key in ("id", "author", "recipient"))
                return "body" if valid else "unsupported"
            if kind == "web_search_call":
                action = p.get("action")
                valid = (action is None or (isinstance(action, dict) and
                         (action.get("query") is None or isinstance(action["query"], str))))
                valid = valid and all(p.get(key) is None or isinstance(p[key], str) for key in ("id", "status"))
                return "body" if valid else "unsupported"
            if kind in {"function_call", "custom_tool_call", "function_call_output", "custom_tool_call_output"}:
                return "body"
            return "unsupported"
    elif client in {"claude", "qodercn"}:
        if client == 'claude' and typ == 'attachment':
            from .clients.claude import attachment_kind
            return attachment_kind(row)
        if client == 'claude' and typ == 'api-request-blob' and isinstance(row.get('message'), dict):
            return 'metadata'
        if row.get("isMeta") or typ in {"system", "progress", "thinking", "reasoning", "redacted_thinking"}:
            return "metadata"
        if typ in {"user", "assistant"}:
            message = row.get("message")
            return "body" if isinstance(message, dict) and content_supported(message.get("content")) else "unsupported"
    elif client == "workbuddy":
        if typ in {"reasoning", "thinking", "redacted_thinking"}:
            return "metadata"
        if typ == "message":
            if row.get("role") in ("system", "developer"):
                return "metadata"
            return "body" if row.get("role") in ("user", "assistant") and content_supported(row.get("content"), ("image_blob_ref",)) else "unsupported"
        if typ in {"function_call", "function_call_result"}:
            return "body"
    if typ in {"ai-title", "custom-title", "queue-operation", "file-history-snapshot"}:
        return "metadata"
    if typ in {"response_item", "compacted", "user", "assistant", "message", "function_call",
               "custom_tool_call", "function_call_result", "function_call_output"} or any(
            key in row for key in ("message", "content", "text", "output", "arguments", "payload")):
        return "unsupported"
    return "metadata"


def native_session_id(client, row):
    if client == "codex" and row.get("type") == "session_meta":
        payload = row.get("payload")
        return (payload.get("id") or payload.get("session_id")) if isinstance(payload, dict) else None
    return row.get("sessionId")


def json_project(client, row):
    """只取原生 cwd；Codex 的轮次上下文位于 payload。"""
    value = row.get("cwd")
    if client == "codex" and row.get("type") in ("session_meta", "turn_context"):
        payload = row.get("payload")
        if not value and isinstance(payload, dict):
            value = payload.get("cwd")
    return value if isinstance(value, str) and value else None


def assistant_group(client, row):
    """同一原生助手消息或生成步骤的稳定键，只在当前会话原件内使用。"""
    if client == 'claude':
        msg = row.get('message')
        if (row.get('type') != 'assistant' or row.get('isMeta') or row.get('isCompactSummary') or
                not isinstance(msg, dict) or msg.get('role') not in (None, 'assistant') or not valid_id(row, 'uuid', '', [])):
            return None
        key = msg.get('id')
        return key if isinstance(key, str) and key else None
    if client == 'workbuddy':
        provider = row.get('providerData')
        if isinstance(provider, dict):
            request, message, step = (provider.get(k) for k in ('conversationRequestId', 'messageId', 'stepSeq'))
            if all(isinstance(v, str) and v for v in (request, message)) and isinstance(step, (str, int, type(None))):
                return ('provider', request, message, step)
        key = row.get('id')
        if isinstance(key, str) and key:
            return ('record', key)
    return None


def tool_group(client, row):
    if client == 'workbuddy' and row.get('type') == 'function_call' and isinstance(row.get('callId'), str) and row['callId']:
        return assistant_group(client, row)
    if client == 'claude' and row.get('type') == 'assistant' and isinstance(row.get('message'), dict):
        content = row['message'].get('content')
        if isinstance(content, list) and any(isinstance(b, dict) and b.get('type') == 'tool_use'
                and isinstance(b.get('id'), str) and b['id'] for b in content):
            return assistant_group(client, row)
    return None


def record_dialogue_time(item, stamp):
    """一条无时间的问答也可能是最后一条，不能给已知时间冒充精确上界。"""
    if item['dialogue_time_status'] == 'unknown':
        return
    instant = epoch(stamp, None)
    if instant is None:
        item.update(dialogue_time_status='unknown', last_message_at=None)
    elif item['last_message_at'] is None or instant >= epoch(item['last_message_at']):
        item.update(dialogue_time_status='known', last_message_at=iso(stamp))


def activity_times(client, row):
    """插话的发言时间和投递时间都属于会话活动，问答仍只计发言时间。"""
    if client == 'claude' and row.get('type') == 'attachment':
        from .clients.claude import queued_timestamp
        return row.get('timestamp'), queued_timestamp(row)
    return (row.get('timestamp'),)


def json_summary(client, path, warnings, *, dialogue_times=True):
    if client == "zcode":
        raise ReaderError("unsupported_source: ZCode 使用已核实的 SQLite 对话表")
    sid = filename_id(client, path)
    result = summary(client, "jsonl", sid, path, title=None, title_origin=None,
                     project=None, projects=[], parent_session_id=None,
                     created_at=None, created_basis=None, updated_at=None, last_message_at=None,
                     archived="archived_sessions" in path.parts, id_origin="filename",
                     dialogue_time_status="no_dialogue" if dialogue_times else "not_checked")
    if client == "codex":
        result.update(thread_source=None, agent_path=None)
    if not dialogue_times and client in ('claude', 'workbuddy'):
        result['_tool_groups'] = set()
    recognized, identities = False, set()
    seen_prompts = set()
    parse_warnings = []
    counts = {"body": 0, "metadata": 0, "unsupported": 0}
    for offset, row in json_rows(path, parse_warnings):
        typ = row.get("type")
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        native = native_session_id(client, row)
        if native:
            identities.add(str(native))
        kind = json_record_kind(client, row)
        counts[kind] += 1
        if '_tool_groups' in result and kind == 'body':
            group = tool_group(client, row)
            if group is not None:
                result['_tool_groups'].add(group)
        if kind == "unsupported":
            warnings.append(f"unsupported_body: {path}#byte:{offset}; 不符合 {client} 正文格式")
        if client == "codex" and typ == "session_meta":
            recognized = True
            result["session_id"] = str(payload.get("id") or payload.get("session_id") or sid)
            native_created = iso(payload.get("timestamp") or row.get("timestamp"))
            if epoch(native_created, None) is not None:
                result["created_at"] = native_created
                result["created_basis"] = "native"
            result["id_origin"] = "session_meta"
            for key, source_key in (("thread_source", "thread_source"), ("parent_session_id", "parent_thread_id"),
                                    ("agent_path", "agent_path")):
                value = payload.get(source_key)
                if value is not None and not isinstance(value, str):
                    parse_warnings.append(f"invalid_shape: {path}#byte:{offset}/{source_key}; 预期字符串或 null")
                    value = None
                result[key] = value
        elif client != "codex" and row.get("sessionId"):
            recognized = True
            result["session_id"] = str(row["sessionId"])
            result["id_origin"] = "sessionId"
        project = json_project(client, row)
        if project:
            result["project"] = project
            if project not in result["projects"]:
                result["projects"].append(project)
        if row.get("agentId"):
            result["agent_id"] = row["agentId"]
        if typ in ("ai-title", "custom-title"):
            title = row.get("aiTitle") or row.get("customTitle") or row.get("title")
            if title:
                result.update(title=title, title_origin=typ)
        for stamp in activity_times(client, row):
            instant = epoch(stamp, None)
            if instant is None:
                continue
            if result["created_basis"] != "native" and (
                    result["created_at"] is None or instant < epoch(result["created_at"])):
                result.update(created_at=iso(stamp), created_basis="earliest_visible_record")
            if result["updated_at"] is None or instant >= epoch(result["updated_at"]):
                result["updated_at"] = iso(stamp)
        if dialogue_times and kind == "body":
            # 与 read/search 共享可见事件的身份、来源及阶段判断，复用当前行，不重开文件。
            issues = []
            for e in json_events(result, issues, rows=((offset, row),)):
                if '_prompt_key' in e:
                    if e['_prompt_key'] in seen_prompts:
                        continue
                    seen_prompts.add(e['_prompt_key'])
                if e['kind'] in ('message', 'user_command') and e['role'] in ('user', 'assistant') and e['text']:
                    record_dialogue_time(result, e['timestamp'])
            if issues:
                warnings.extend(issues)
                result.update(dialogue_time_status='unknown', last_message_at=None)
    warnings.extend(parse_warnings)
    if len(identities) > 1:
        raise ReaderError("mixed_session_ids: 文件包含多个原生会话身份；未适配的继承或恢复组合不统一署名")
    if not recognized:
        raise ReaderError("unsupported_or_incomplete_jsonl_metadata")
    if identities:
        result["session_id"] = next(iter(identities))
    result["metadata_complete"] = not parse_warnings
    result["metadata_scan"] = "full_stream"
    if dialogue_times and (parse_warnings or counts["unsupported"]):
        result.update(dialogue_time_status="unknown", last_message_at=None)
    result["body_records"] = counts["body"]
    result["body_format"] = ("partial" if counts["body"] else "unsupported") if counts["unsupported"] else (
        "supported" if counts["body"] else "metadata_only")
    result['updated_basis'] = 'record_time' if result['updated_at'] else 'file_mtime'
    result["updated_at"] = result["updated_at"] or iso(path.stat().st_mtime)
    result["session_ref"] = f'{client}:jsonl:{result["session_id"]}'
    if "subagents" in path.parts:
        result["variant"] = "subagent"
        if client != "codex":
            result["parent_session_id"] = result["session_id"]
        result["session_ref"] = f'{client}:subagent:{result["session_id"]}:{path.stem}'
    return result


def sqlite_summaries(client, path, args, warnings):
    """列表及按 ID 定位只投影会话表。问答核验复用正文读取器的角色和类型判断。"""
    if client == 'zcode':
        table, sid, cwd, created, updated = 'session', 'id', 'directory', 'time_created', 'time_updated'
        deleted, parent, archive, variant = 'time_deleted', 'parent_id', 'time_archived', 'sqlite'
    elif client == 'qodercn':
        table, sid, cwd, created, updated = 'chat_sessions', 'session_id', 'cwd', 'created_at', 'updated_at'
        deleted, parent, archive, variant = 'deleted_at', 'owner_session_id', 'archived', 'desktop'
    else:
        raise ReaderError('unsupported_source')
    with database(path) as con:
        required = [sid, 'title', cwd, created, updated]
        names = columns(con, table, required)
        fields = required + [k for k in (parent, archive, 'origin_session_id') if k in names]
        where = [deleted + ' IS NULL'] if deleted in names else []
        params = []
        if args.session:
            where.append(sid + '=?')
            params.append(args.session.split(':')[-1])
        if args.project:
            # 原生 cwd 是绝对目录。instr 按字面、区分大小写比较，通配符也是普通路径字符。
            wanted = str(Path(args.project).expanduser()).rstrip("/\\")
            field = f"replace({cwd}, '/', char(92))" if os.name == 'nt' else cwd
            where.append(f'({field} = ? COLLATE BINARY OR instr({field}, ?) = 1)')
            params.extend((wanted, wanted + os.sep))
        # 混合秒、毫秒和带时区文本时，须在 LIMIT 之前统一为同一时间轴。
        con.create_function('reader_epoch', 1, lambda value: epoch(value, None))
        order = f'reader_epoch({updated}) DESC, {sid} DESC'
        if args.action == 'list' and args.query:
            # SQLite 的内建 lower 只折叠 ASCII。与 JSONL 的标题和 ID 查找使用同一 Unicode 语义。
            con.create_function('reader_casefold', 1, lambda value: '' if value is None else str(value).casefold())
            where.append(f'(instr(reader_casefold(title), ?) > 0 OR instr(reader_casefold({sid}), ?) > 0)')
            params.extend([args.query.casefold()] * 2)
        if args.action != 'read' and (args.since is not None or args.until is not None):
            overlap, known = [], []
            for column, op, bound in ((updated, '>=', args.since), (created, '<=', args.until)):
                if bound is not None:
                    overlap.append(f'reader_epoch({column}) {op} ?')
                    params.append(bound)
                    known.append(f'reader_epoch({column}) IS NOT NULL')
            possible = f'coalesce(({" AND ".join(overlap)}), 1)'
            order = f'({" AND ".join(known)}) DESC, {order}'
            if args.action == 'list' and args.time_basis == 'activity':
                where.append(possible)
            else:
                # 继承的消息可能早于会话创建，活动索引也可能滞后。优先核对相交和未知
                # 的会话，其余仍参与扫描并计入限额，实际命中由正文时间决定。
                order = f'{possible} DESC, {order}'
        condition = ' WHERE ' + ' AND '.join(where) if where else ''
        rows = con.execute(f'SELECT {", ".join(fields)} FROM {table}{condition} '
                           f'ORDER BY {order} LIMIT ?', (*params, args.max_sessions + 1))
        result = []
        for row in rows:
            if len(result) == args.max_sessions:
                warnings.append('session_scan_limit: SQLite 仍有未检查的会话；缩小来源或增大 --max-sessions')
                break
            item = summary(client, variant, row[sid], path, title=row['title'] or None,
                           title_origin='native' if row['title'] else None,
                           project=row[cwd], projects=[row[cwd]] if row[cwd] else [],
                           created_at=iso(row[created]), created_basis='native' if row[created] is not None else None,
                           updated_at=iso(row[updated]), updated_basis='native' if row[updated] is not None else None,
                           last_message_at=None, dialogue_time_status='not_checked', metadata_scan='session_table',
                           parent_session_id=row[parent] if parent in names else None,
                           archived=bool(row[archive]) if archive in names else None)
            if client == 'qodercn':
                item['origin_session_id'] = row['origin_session_id'] if 'origin_session_id' in names else None
            if args.action == 'list' and (args.time_basis == 'dialogue' or args.catalog_metadata):
                local = []
                item['dialogue_time_status'] = 'no_dialogue'
                try:
                    for e in sqlite_events(item, local):
                        if e['kind'] in ('message', 'user_command') and e['role'] in ('assistant', 'user') and e['text']:
                            record_dialogue_time(item, e['timestamp'])
                except (ReaderError, sqlite3.Error) as exc:
                    local.append(f'source_error: {path}#{row[sid]}; {exc}')
                if local:
                    warnings.extend(local)
                    item.update(last_message_at=None, dialogue_time_status='unknown')
            result.append(item)
    return result


def project_matches(project, query):
    if not query:
        return True
    wanted = str(Path(query).expanduser()).rstrip("/\\")
    if not project:
        return False
    actual = str(Path(str(project)).expanduser()).rstrip("/\\")
    return actual == wanted or actual.startswith(wanted + os.sep)


def match_start(text, folded_query):
    """casefold 可能扩展字符（如 ß→ss），把命中位置映射回原文。"""
    folded = text.casefold()
    pos = folded.find(folded_query)
    if pos < 0 or len(folded) == len(text):
        return pos
    offset = 0
    for i, char in enumerate(text):
        offset += len(char.casefold())
        if offset > pos:
            return i
    return -1


def fast_activity_list(args):
    return args.action == 'list' and args.time_basis == 'activity' and not args.catalog_metadata


def matches_title_or_id(query, title, sid):
    """query 已做 casefold。无标题时仍能按原生 ID 命中。"""
    return not query or query in str(title or '').casefold() or query in sid.casefold()


UUID_TEXT = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
ROLLOUT_IDS = re.compile(rf"(?:^|-)(?P<thread>{UUID_TEXT})(?:_(?P<segment>{UUID_TEXT}))?$", re.I)


def rollout_ids(path):
    stem = jsonl_stem(path)
    return ROLLOUT_IDS.search(stem[len('rollout-'):]) if stem.startswith('rollout-') else None


def filename_id(client, path):
    stem = jsonl_stem(path)
    if client == 'codex' and stem.startswith('rollout-'):
        ids = rollout_ids(path)
        return ids['thread'] if ids else stem[len('rollout-'):]
    return stem


def rollout_families(paths):
    """只将携带不同原生段标识的同线程文件视为分段；同段的迁移副本仍需选择。"""
    by_thread = {}
    for p in paths:
        ids = rollout_ids(p)
        if ids:
            by_thread.setdefault(ids['thread'], {})[p] = ids['segment']
    return {sid: parts for sid, parts in by_thread.items()
            if len(parts) > 1 and len(set(parts.values())) == len(parts)}


def ambiguous_sources(paths, warnings):
    return ReaderError('ambiguous_session: 该 ID 对应多个来源；用 list --session 查看，用 --root FILE 读取选定原件',
                       warnings, candidates=sorted(str(p) for p in paths))


def same_rollout(indexed, source):
    """线程索引可能保存压缩前的路径，或同一原件的系统目录别名。"""
    if not isinstance(indexed, str) or not Path(indexed).is_absolute():
        return False
    stored = Path(indexed.removesuffix('.zst'))
    current = Path(str(source).removesuffix('.zst'))
    if stored == current:
        return True
    try:
        return stored.resolve() == current.resolve() or Path(indexed).samefile(source)
    except (OSError, RuntimeError):
        return False


def file_metadata(client, path, index, *, thread_metadata=False):
    sid = filename_id(client, path)
    meta = index.get(sid, {})
    indexed_path = meta.get('rollout_path')
    if indexed_path and not thread_metadata and not same_rollout(indexed_path, path):
        # 迁移副本可共享原生 ID 与标题，工作区与时间仍须核对该副本。
        meta = {k: v for k, v in meta.items() if k in ('title', 'title_origin')}
    project = meta.get('project')
    updated = meta.get('updated_at')
    basis = 'native'
    if updated is None:
        updated = iso(path.stat().st_mtime)
        basis = 'file_mtime'
    if meta.get('title_updated_at') is not None and epoch(meta['title_updated_at']) > epoch(updated):
        updated, basis = meta['title_updated_at'], 'title_index'
    item = summary(client, 'jsonl', sid, path, title=meta.get('title'), title_origin=meta.get('title_origin'),
                   project=project, projects=[project] if project else [], parent_session_id=None,
                   created_at=meta.get('created_at'), created_basis='native' if meta.get('created_at') else None,
                   updated_at=updated, updated_basis=basis,
                   last_message_at=None, dialogue_time_status='not_checked', metadata_scan=meta.get('metadata_scan', 'filename'),
                   metadata_complete=False, body_format='not_checked', id_origin='index' if meta else 'filename',
                   archived='archived_sessions' in path.parts)
    if client == 'codex':
        item.update(thread_source=None, agent_path=None)
        if 'memory_mode' in meta:
            item['memory_mode'] = meta['memory_mode']
    return item


def read_metadata_header(item, warnings, *, lookup_project=False, until=None):
    """在有界文件头内组合原生身份、工作区和时间，允许元数据分多行保存。"""
    client, path = item['client'], Path(item['source'])
    item['metadata_scan'] = 'file_header'
    found_id = None
    use_tail = lookup_project and client in ('claude', 'qodercn', 'workbuddy')
    check_cutoff = client == 'claude' and until is not None
    with closing(metadata_rows(path, warnings, project_tail=use_tail)) as rows:
        for region, row in rows:
            sid = native_session_id(client, row)
            if region == 'tail':
                project = json_project(client, row)
                if not item['project'] and found_id and sid == found_id and project:
                    item.update(project=project, projects=[project], metadata_scan='file_header_and_tail')
                    break
                continue
            if isinstance(sid, str) and sid:
                if found_id and sid != found_id:
                    warnings.append(f'mixed_session_ids: {path}; 文件头包含不同会话身份')
                    return
                found_id = sid
                item.update(session_id=sid, session_ref=f'{client}:jsonl:{sid}',
                            id_origin='session_meta' if client == 'codex' else 'sessionId')
                if 'subagents' in path.parts:
                    item.update(variant='subagent', parent_session_id=sid if client != 'codex' else None,
                                session_ref=f'{client}:subagent:{sid}:{path.stem}')
            project = json_project(client, row)
            if project:
                item.update(project=project, projects=[project])
            stamps = activity_times(client, row)
            basis = 'first_visible_record'
            if client == 'codex' and row.get('type') == 'session_meta' and isinstance(row.get('payload'), dict):
                payload = row['payload']
                stamps = (payload.get('timestamp') or row.get('timestamp'),)
                basis = 'native'
                for key, field in (('thread_source', 'thread_source'), ('parent_session_id', 'parent_thread_id'),
                                   ('agent_path', 'agent_path')):
                    if isinstance(payload.get(field), str):
                        item[key] = payload[field]
            for stamp in stamps:
                instant = epoch(stamp, None)
                if instant is not None and (item['created_at'] is None or basis == 'native'
                        or (client == 'claude' and instant < epoch(item['created_at']))):
                    item.update(created_at=iso(stamp), created_basis=basis)
            if row.get('type') in ('ai-title', 'custom-title'):
                title = row.get('aiTitle') or row.get('customTitle') or row.get('title')
                if isinstance(title, str) and title:
                    item.update(title=title, title_origin=row['type'])
            if found_id and item['project'] and item['created_at'] is not None:
                # 较早提交的插话可能排在较晚的投递记录之后。仅在即将排除时继续查有界文件头。
                if not check_cutoff or epoch(item['created_at']) <= until:
                    break
    if check_cutoff and warnings and item['created_at'] and epoch(item['created_at']) > until:
        item.update(created_at=None, created_basis=None)
    if not found_id:
        warnings.append(f'session_identity_unverified: {path}; 文件头未提供会话身份，可用 --catalog-metadata 核对')


def activity_files(client, paths, index, args, warnings, source_warnings, families):
    """先按索引收窄候选，限额内再核对必要的文件头或时间冲突的文件尾。"""
    candidates = []
    stale = set()
    query = (args.query or '').casefold()
    active = {}
    for sid, parts in families.items():
        indexed = index.get(sid, {}).get('rollout_path')
        matches = [p for p in parts if same_rollout(indexed, p)]
        if len(matches) == 1:
            active[sid] = matches[0]
    for path in paths:
        sid = filename_id(client, path)
        group = families.get(sid)
        if group and sid in active and not args.session and path != active[sid]:
            continue
        try:
            item = file_metadata(client, path, index, thread_metadata=bool(group and sid in active))
            if group:
                item['segment_id'] = group[path]
                item['segment_sources'] = sorted(str(p) for p in group)
                item['indexed_current'] = path == active[sid] if sid in active else None
                if args.session and item['metadata_scan'] == 'filename' and not (args.project or args.until is not None):
                    item['metadata_scan'] = 'segment_filename'
        except OSError as exc:
            warnings.append(f'source_error: {path}; {type(exc).__name__}')
            continue
        if item['id_origin'] == 'index':
            if args.session and args.session not in (item['session_id'], item['session_ref']):
                continue
            if not matches_title_or_id(query, item['title'], item['session_id']):
                continue
            if args.project and item['project'] and not project_matches(item['project'], args.project):
                continue
        if args.until is not None and item['created_at'] and epoch(item['created_at']) > args.until:
            continue
        if args.since is not None and epoch(item['updated_at']) < args.since:
            if client != 'codex' or item['updated_basis'] == 'file_mtime':
                continue
            try:
                if path.stat().st_mtime < args.since:
                    continue
            except OSError as exc:
                warnings.append(f'source_error: {path}; {type(exc).__name__}')
                continue
            stale.add(path)
        candidates.append(item)
    ordered = sorted(candidates, key=lambda s: (args.session in (s['session_id'], s['session_ref']),
                     matches_title_or_id(query, s['title'], s['session_id']),
                     epoch(s['updated_at']), s['session_ref'], s['source']), reverse=True)
    # 已定位的分段直接从线程索引或文件名列出，分页不消耗额外的正文扫描预算。
    indexed_parts = args.session and not stale and all(
        item.get('segment_sources') and item['metadata_scan'] in ('thread_index', 'segment_filename') and
        (not args.project or item['projects']) and (args.until is None or item['created_at'] is not None)
        for item in ordered)
    limit = len(ordered) if indexed_parts else args.max_sessions
    if len(ordered) > limit:
        warnings.append('session_scan_limit: JSONL 仍有未检查的会话；缩小来源或增大 --max-sessions')
    result = []
    missing_backend = 0
    for item in ordered[:limit]:
        path = Path(item['source'])
        if path in stale:
            stamp = recent_activity(path, args.since, 'timestamp')
            item.update(updated_at=stamp, updated_basis='record_time' if stamp else None)
        filename_only = item['metadata_scan'] == 'filename'
        native_name = bool(UUID_PLAIN.fullmatch(item['session_id'])) and 'subagents' not in path.parts
        needs_header = ((args.project and not item['projects']) or
                        (args.until is not None and item['created_at'] is None) or
                        (filename_only and (args.session or query)))
        if filename_only and path.suffix == '.zst' and not runtime.backend():
            missing_backend += 1
            continue
        if needs_header:
            local = []
            read_metadata_header(item, local, lookup_project=bool(args.project), until=args.until)
            if args.project and not item['projects']:
                warnings.append(f'project_unknown: {path}; 未能核实工作区，可用 --catalog-metadata')
            if filename_only and not native_name and item['id_origin'] == 'filename':
                warnings.extend(local)
                warnings.append(f'source_error: {path}; 未确认会话身份，请用 --catalog-metadata')
                continue
            source_warnings[item['source']] = local
        result.append(item)
    if missing_backend:
        warnings.append(f'zstd_missing: {missing_backend} 个未索引的 .jsonl.zst 会话未读；' + runtime.REGISTRY['zstd']['missing'])
    return result


def catalogue(client, args, warnings, source_warnings=None, compressed_twins=None):
    if client == "antigravity":
        # 索引库与 brain 目录分开保存元数据和正文，由适配器组合后走同一筛选。
        from .clients import antigravity
        return select(antigravity.catalogue(args, warnings, source_warnings), args)
    roots = [Path(p).expanduser().resolve() for p in args.root] if args.root else defaults(client)
    targeted = (args.session and (args.action != 'list' or (client == 'codex' and args.time_basis == 'dialogue'))
                and not args.catalog_metadata and not args.project and len(args.root or ()) <= 1)
    if targeted and not args.root and client == 'qodercn':
        if args.session.startswith('qodercn:desktop:'):
            roots = [roots[1]]
        elif args.session.startswith('qodercn:jsonl:'):
            roots = [roots[0]]
    files, dbs, compressed = set(), set(), set()
    codex_root = Path.home() / '.codex' if client == 'codex' and not args.root else None
    if client == 'codex' and len(roots) == 1 and roots[0].is_dir() and (roots[0] / 'session_index.jsonl').is_file():
        codex_root = roots[0]
        native_dirs = [codex_root / name for name in ('sessions', 'archived_sessions')]
        if any(path.is_dir() for path in native_dirs):
            roots = native_dirs
    missing = []
    for root in roots:
        if not root.exists():
            missing.append(f"source_unavailable: {root}")
            continue
        if root.is_file():
            name = root.name.lower()
            if client != "zcode" and name.endswith(".jsonl"):
                files.add(root)
            elif client != "zcode" and name.endswith(".jsonl.zst"):
                compressed.add(root)
            elif root.suffix in {".sqlite", ".db"} and client in {"zcode", "qodercn"}:
                dbs.add(root)
            else:
                warnings.append(f"unsupported_source: {root}")
        else:
            known_db = {"zcode": "db.sqlite", "qodercn": "main.sqlite"}.get(client)
            if known_db and not getattr(args, 'files_only', False) and (root / known_db).is_file():
                dbs.add(root / known_db)
            if client == 'zcode':
                if not (root / known_db).is_file():
                    warnings.append(f'unsupported_source: {root}; 需指定 ZCode 会话库 db.sqlite')
                continue
            scan_roots = [root]
            if (client == 'claude' and args.project and fast_activity_list(args)
                    and root.name == 'projects' and root.parent.name == '.claude'):
                from .clients.claude import project_directory_candidate
                scan_roots = [p for p in root.iterdir() if p.is_dir() and not p.is_symlink()
                              and project_directory_candidate(p.name, [args.project])]
                warnings.append('file_metadata_partial: 已按编码目录和文件头核对工作区；'
                                '跨其他目录的历史切换可用 --catalog-metadata 核对')
            for directory in scan_roots:
                for p in directory.rglob("*.jsonl"):
                    if client == 'codex' and p.name == 'session_index.jsonl':
                        continue
                    if p.is_file() and not p.is_symlink() and (args.include_subagents or "subagents" not in p.parts):
                        files.add(p)
                for p in directory.rglob("*.jsonl.zst"):
                    if p.is_file() and not p.is_symlink() and (args.include_subagents or "subagents" not in p.parts):
                        compressed.add(p)
    if client == "codex":
        for packed in sorted(compressed):
            plain = packed.with_suffix("")
            if plain in files:
                compressed.remove(packed)
                if compressed_twins is not None:
                    compressed_twins[str(plain)] = str(packed)
    result = []
    sid = args.session.split(':')[-1] if args.session else None
    paths = files | compressed
    named = {p for p in paths if sid and
             (filename_id(client, p) == sid or jsonl_stem(p) == sid or jsonl_stem(p).endswith('-' + sid))}
    families = rollout_families(paths) if client == 'codex' else {}
    if client == 'codex' and sid and len(named) > 1 and any(rollout_ids(p) for p in named):
        if args.action in ('read', 'search'):
            raise ambiguous_sources(named, warnings)
        # 点名某线程时，先列所有同名来源。显式编目仍可检查改名副本。
        if fast_activity_list(args):
            paths = named

    quick = fast_activity_list(args)
    native_index = {}
    # 完整编目仍须核对改名来源。预算不足时只调整检查顺序，保留未读范围。
    title_query = (args.query or '').casefold() if args.action == 'list' else ''
    prioritize_titles = bool(codex_root and not quick and title_query and len(paths) > args.max_sessions)
    if codex_root and (quick or prioritize_titles):
        from .clients import codex
        title_only = quick and args.query and not args.project and args.since is None and args.until is None
        native_index = codex.session_index(codex_root, {filename_id(client, p) for p in paths}, warnings,
                                           file_only=getattr(args, 'source', None) == 'file',
                                           include_metadata=not title_only, report_unmapped=not args.session,
                                           segmented=families)
    if quick and paths and (args.project or any(filename_id(client, p) not in native_index for p in paths)) and not any(
            w.startswith('file_metadata_partial:') for w in warnings):
        warnings.append('file_metadata_partial: 文件清单和有界文件头仅覆盖已定位的身份、标题与工作区；'
                        '用 --catalog-metadata 核对改名、跨工作区和正文内的元数据')

    def scan_files(candidates, limit):
        packed = candidates & compressed
        if packed and not runtime.backend():
            warnings.append(f'zstd_missing: {len(packed)} 个 .jsonl.zst 会话未读；' + runtime.REGISTRY['zstd']['missing'])
            candidates = candidates - packed
        def priority(path):
            match = False
            if prioritize_titles:
                key = filename_id(client, path)
                match = matches_title_or_id(title_query, native_index.get(key, {}).get('title'), key)
            return path in named, match, path.stat().st_mtime_ns, str(path)
        ordered = sorted(candidates, key=priority, reverse=True)
        if len(ordered) > limit:
            warnings.append('session_scan_limit: JSONL 仍有未检查的会话；缩小来源或增大 --max-sessions')
        for path in ordered[:limit]:
            local = []
            try:
                item = json_summary(client, path, local, dialogue_times=args.action == 'list')
                parts = families.get(item['session_id'])
                if parts and path in parts:
                    item.update(segment_id=parts[path], segment_sources=sorted(str(p) for p in parts))
                result.append(item)
            except (OSError, ValueError, ReaderError) as exc:
                warnings.extend(local)
                warnings.append(f'source_error: {path}: {exc}')
            else:
                if source_warnings is None:
                    warnings.extend(local)
                else:
                    source_warnings[str(path)] = local
        return min(limit, len(ordered))

    if quick:
        file_warnings = {} if source_warnings is None else source_warnings
        result.extend(activity_files(client, paths, native_index, args, warnings, file_warnings, families))
        if source_warnings is None:
            warnings.extend(w for group in file_warnings.values() for w in group)
    elif targeted and named:
        checked = scan_files(named, args.max_sessions)
        if not any(args.session in (s['session_id'], s['session_ref']) for s in result):
            scan_files(paths - named, args.max_sessions - checked)
    else:
        scan_files(paths, args.max_sessions)
    found_file = any(args.session in (s['session_id'], s['session_ref']) for s in result)
    if targeted and not args.root and found_file:
        dbs.clear()
    else:
        warnings.extend(missing)
    for p in sorted(dbs):
        try:
            result.extend(sqlite_summaries(client, p, args, warnings))
        except (sqlite3.Error, ReaderError) as exc:
            warnings.append(f"source_error: {p}: {exc}")
    if codex_root and not quick and (args.action == 'list' or args.catalog_metadata):
        from .clients import codex
        index = native_index
        if not prioritize_titles or any(s['session_id'] != filename_id(client, Path(s['source'])) for s in result):
            index = codex.session_index(codex_root, {s['session_id'] for s in result}, warnings,
                                        file_only=getattr(args, 'source', None) == 'file',
                                        include_metadata=args.action == 'list')
        for item in result:
            meta = index.get(item['session_id'], {})
            if 'memory_mode' in meta:
                item['memory_mode'] = meta['memory_mode']
            if meta.get('title'):
                item.update(title=meta['title'], title_origin=meta['title_origin'])
            source = meta.get('rollout_path')
            same_source = same_rollout(source, item['source'])
            if same_source and item.get('created_basis') != 'native' and meta.get('created_at'):
                item.update(created_at=meta['created_at'], created_basis='native')
            for stamp, basis in ((meta.get('updated_at') if same_source else None, 'native'),
                                 (meta.get('title_updated_at'), 'title_index')):
                if stamp and epoch(stamp) >= epoch(item['updated_at']):
                    item.update(updated_at=stamp, updated_basis=basis)
    return select(result, args)


def select(result, args):
    dialogue = args.action == "list" and getattr(args, "time_basis", "activity") == "dialogue"
    selected = []
    for s in result:
        if not any(project_matches(project, args.project)
                   for project in (s.get("projects") or [s.get("project")])):
            continue
        if args.action == 'list' and (args.since is not None or args.until is not None):
            if dialogue:
                last = epoch(s.get('last_message_at'), None)
                if s.get('dialogue_time_status') == 'no_dialogue':
                    continue
                first = last
            else:
                first = epoch(s.get('created_at'), None)
                last = epoch(s.get('updated_at'), None)
                if not fast_activity_list(args) and not s.get('metadata_complete', True):
                    first = last = None
            if args.since is not None and last is not None and last < args.since:
                continue
            if args.until is not None and first is not None and first > args.until:
                continue
            unknown = (args.since is not None and last is None) or (args.until is not None and first is None)
            s['time_filter_status'] = 'unknown' if unknown else 'match'
        selected.append(s)

    def order(s):
        stamp = epoch(s.get('updated_at'))
        return (s.get('time_filter_status') != 'unknown', epoch(s.get('last_message_at')) if dialogue else stamp,
                stamp, s['session_ref'], s['source'])

    return sorted(selected, key=order, reverse=True)


def event(s, locator, role, text, *, kind="message", native_id=None, parent_id=None,
          record_id=None, call_id=None, name=None, stamp=None, turn_id=None, native_session_id=None,
          project=None, phase=None, with_tool_call=False):
    # 原始正文只在内部传递，事件类型及角色选定后再脱敏、序列化与分页。
    result = scrub(dict(session_ref=s["session_ref"], session_id=s["session_id"],
                native_session_id=native_session_id, project=project,
                message_id=native_id, record_id=record_id, parent_id=parent_id, turn_id=turn_id,
                role=role, kind=kind, timestamp=iso(stamp), call_id=call_id, tool_name=name,
                source_ref=f'{s["source"]}#{locator}',
                record_ref=f'{s["session_ref"]}@{locator}'))
    if s["client"] == "codex":
        result.update(scrub({key: s.get(key) for key in ("thread_source", "parent_session_id", "agent_path")}))
    if s.get('backend'):
        result.update(scrub({k: s[k] for k in ('backend', 'representation', 'rollout_id', 'memory_mode',
                                               'same_session_as') if k in s}))
    if phase is not None and kind in ("message", "commentary"):
        result["phase"] = scrub(phase)
    if with_tool_call and role == "assistant" and kind == "message":
        result["with_tool_call"] = True
    result["text"] = text
    return result


def blocks(s, content, locator, base, warnings, *, text_kind='message', origins=(), native_group=None):
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return
    has_tool = (base.get("role") == "assistant" and text_kind == "message" and
                (native_group in s.get('_tool_groups', ()) or
                 any(isinstance(x, dict) and x.get("type") == "tool_use" and valid_id(x, "id", "", []) for x in content)))
    for i, b in enumerate(content):
        if not isinstance(b, dict):
            continue
        typ = b.get("type")
        loc = f"{locator}/block:{i}"
        if not isinstance(typ, str):
            continue
        if typ in TEXT_TYPES:
            text = b.get('text')
            if not isinstance(text, str) or not text:
                continue
            if s['client'] == 'codex' and base['role'] == 'user':
                from .clients.codex import user_text_parts
                for suffix, role, kind, value in user_text_parts(text, origins[i] if origins else None):
                    yield event(s, loc + suffix, text=value, kind=kind, **dict(base, role=role))
            else:
                yield event(s, loc, text=text, kind=text_kind, with_tool_call=has_tool, **base)
        elif typ in ('image', 'input_image', 'file', 'document') or (s['client'] == 'workbuddy' and typ == 'image_blob_ref'):
            values = dict(base, role='context') if origins and origins[i] == 'system_message' else base
            yield event(s, loc, text="[附件：本读取器未展开二进制内容]", kind="attachment", **values)
        elif typ == "tool_use":
            if not valid_id(b, "id", f'{s["source"]}#{loc}', warnings):
                continue
            yield event(s, loc, text=b.get("input", {}), kind="tool_call",
                        call_id=b.get("id"), name=b.get("name"), **dict(base, role="assistant"))
        elif typ == "tool_result":
            if not valid_id(b, "tool_use_id", f'{s["source"]}#{loc}', warnings):
                continue
            values = dict(base, role="tool")
            yield event(s, loc, text=b.get("content", ""), kind="tool_result",
                        call_id=b.get("tool_use_id"), **values)


def json_events(s, warnings, rows=None):
    context_project = None
    if rows is None:
        rows = json_rows(Path(s["source"]), warnings)
    for offset, o in rows:
        typ = o.get("type")
        p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        loc = f"byte:{offset}"
        if not isinstance(typ, str):
            continue
        native = native_session_id(s["client"], o)
        if native and str(native) != s["session_id"]:
            warnings.append(f"session_identity_changed: {s['source']}#{loc}; 停止读取该来源")
            return
        project = json_project(s["client"], o)
        if s["client"] == "codex":
            if project:
                context_project = project
            # event_msg 是重复投影；只读 response_item，避免一条回复显示两次。
            if typ == "compacted":
                text = p.get("message")
                if isinstance(text, str):
                    yield event(s, loc, "context", text, kind="summary", stamp=o.get("timestamp"), native_session_id=native, project=context_project)
            if typ != "response_item":
                continue
            kind, role = p.get("type"), p.get("role")
            if not isinstance(kind, str) or p.get('channel') == 'analysis':
                continue
            base = dict(role=role, native_id=p.get("id"), stamp=o.get("timestamp"), native_session_id=native, project=context_project)
            if kind == "message" and role in ("user", "assistant"):
                origins = ()
                phase = p.get('phase') if role == 'assistant' else None
                if role == 'user':
                    from .clients.codex import user_block_kinds
                    try:
                        origins = user_block_kinds(p)
                    except ValueError as exc:
                        warnings.append(f'invalid_shape: {s["source"]}#{loc}/{exc}; 无法对齐内容块来源')
                        continue
                elif phase not in (None, 'commentary', 'final_answer'):
                    warnings.append(f'unsupported_body: {s["source"]}#{loc}/phase; 未知助手消息阶段')
                    continue
                base['phase'] = phase
                text_kind = 'commentary' if phase == 'commentary' or p.get('channel') == 'commentary' else 'message'
                yield from blocks(s, p.get("content"), loc, base, warnings, text_kind=text_kind, origins=origins)
            elif kind in {"agent_message", "web_search_call"}:
                if json_record_kind("codex", o) != "body":
                    warnings.append(f"unsupported_body: {s['source']}#{loc}; 不符合 codex 正文格式")
                    continue
                if kind == "agent_message":
                    # 实际信封可同时保存 input_text 与 encrypted_content；只取可见文本。
                    text = visible_text(p["content"])
                    if not text:
                        continue
                    item = event(s, loc, "assistant", text, kind="agent_message",
                                 native_id=p.get("id"), record_id=p.get("id"), stamp=o.get("timestamp"),
                                 native_session_id=native, project=context_project)
                    item.update(scrub({key: p.get(key) for key in ("author", "recipient")}))
                else:
                    item = event(s, loc, "assistant", (p.get("action") or {}).get("query") or "",
                                 kind="tool_call", name="web_search", native_id=p.get("id"),
                                 record_id=p.get("id"), stamp=o.get("timestamp"),
                                 native_session_id=native, project=context_project)
                    item["status"] = scrub(p.get("status"))
                yield item
            elif kind in {"function_call", "custom_tool_call"}:
                if not valid_id(p, "call_id", f'{s["source"]}#{loc}', warnings):
                    continue
                yield event(s, loc, "assistant", p.get("arguments", p.get("input", "")),
                            kind="tool_call", native_id=p.get("id"), call_id=p.get("call_id"),
                            name=p.get("name"), stamp=o.get("timestamp"), native_session_id=native, project=context_project)
            elif kind in {"function_call_output", "custom_tool_call_output"}:
                if not valid_id(p, "call_id", f'{s["source"]}#{loc}', warnings):
                    continue
                yield event(s, loc, "tool", p.get("output", ""), kind="tool_result",
                            native_id=p.get("id"), call_id=p.get("call_id"), stamp=o.get("timestamp"), native_session_id=native, project=context_project)
        elif s["client"] in {"claude", "qodercn"}:
            if s['client'] == 'claude' and typ == 'attachment':
                from .clients.claude import attachment_kind, queued_message
                if attachment_kind(o) != 'body':
                    continue
                o = queued_message(o)
                typ = o['type']
                loc += '/attachment:queued_command/prompt'
            if typ not in {"user", "assistant"} or o.get("isMeta"):
                continue
            m = o.get("message", {})
            if not isinstance(m, dict):
                warnings.append(f"unsupported_message_shape: {loc}")
                continue
            # uuid 进入公共去重键的 record_id；异常时跳过整条记录，与 SQLite 消息级 ID 的处理一致。
            if not valid_id(o, "uuid", f'{s["source"]}#{loc}', warnings):
                continue
            if m.get('role') is not None and m['role'] != typ:
                warnings.append(f'unsupported_body: {s["source"]}#{loc}; 消息内外角色冲突')
                continue
            from .clients.claude import message_content
            role, text_kind, content = message_content(o, typ, m.get("content"))
            if s['client'] == 'claude' and typ == 'user' and 'origin' in o and text_kind != 'summary':
                origin = o['origin']
                kind = origin.get('kind') if isinstance(origin, dict) else None
                if not isinstance(kind, str) or not kind.strip():
                    warnings.append(f'unsupported_body: {s["source"]}#{loc}/origin; 无法确认消息来源')
                    role, text_kind, content = 'context', 'system_message', m.get('content')
            prompt_id = None
            if s['client'] == 'claude' and role == 'user' and text_kind == 'message':
                if not valid_id(o, 'source_uuid', f'{s["source"]}#{loc}', warnings):
                    continue
                prompt_id = o.get('source_uuid') or o.get('uuid')
            base = dict(role=role, native_id=m.get("id") or o.get("uuid"), record_id=o.get("uuid"),
                        parent_id=o.get("parentUuid"), stamp=o.get("timestamp"), native_session_id=native, project=project)
            for item in blocks(s, content, loc, base, warnings, text_kind=text_kind,
                               native_group=assistant_group(s["client"], o)):
                # 同一条输入可能同时出现在普通消息和插话中。保留不同来源、不同块和正文更新。
                if prompt_id and item['kind'] == 'message':
                    item['_prompt_key'] = (prompt_id, item['record_ref'].partition('/block:')[2], _content_key(item['text']))
                yield item
        elif s["client"] == "workbuddy":
            base = dict(native_id=o.get("id"), parent_id=o.get("parentId"), stamp=o.get("timestamp"), native_session_id=native, project=project)
            if typ == "message" and o.get("role") in ("user", "assistant"):
                yield from blocks(s, o.get("content"), loc, dict(base, role=o["role"]), warnings,
                                  native_group=assistant_group("workbuddy", o))
            elif typ in {"function_call", "function_call_result"}:
                if not valid_id(o, "callId", f'{s["source"]}#{loc}', warnings):
                    continue
                call = typ == "function_call"
                yield event(s, loc, "assistant" if call else "tool",
                            o.get("arguments" if call else "output", ""),
                            kind="tool_call" if call else "tool_result", call_id=o.get("callId"),
                            name=o.get("name"), **base)


def json_object(raw, locator, warnings):
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        warnings.append(f"invalid_json: {locator}")
        return None
    if not isinstance(value, dict):
        warnings.append(f"invalid_object: {locator}; 预期 JSON 对象")
        return None
    return value


def nested_value(value, key, expected, default, locator, warnings, required=False):
    item = value.get(key)
    if item is None:
        if required:
            warnings.append(f"invalid_shape: {locator}/{key}; 缺少 {expected.__name__}")
        return default
    if not isinstance(item, expected):
        warnings.append(f"invalid_shape: {locator}/{key}; 预期 {expected.__name__}")
        return default
    return item


def valid_id(value, key, locator, warnings):
    # 沿用缺失 ID 为 null 的契约；类型错误不能转成字符串冒充原生 ID。
    item = value.get(key)
    if item is None or isinstance(item, str):
        return True
    warnings.append(f"invalid_id: {locator}/{key}; 预期字符串或 null，跳过对应记录或内容块")
    return False


def qoder_tool_events(s, tool, locator, index, base, warnings):
    if not valid_id(tool, "id", f"{s['source']}#{locator}/tool:{index}", warnings):
        return
    locator += f"/tool:{tool.get('id') or index}"
    yield event(s, locator + "/call", "assistant", tool.get("input", {}),
                kind="tool_call", call_id=tool.get("id"), name=tool.get("name"), **base)
    if "response" in tool:
        yield event(s, locator + "/result", "tool", tool["response"],
                    kind="tool_result", call_id=tool.get("id"), name=tool.get("name"), **base)


def sqlite_events(s, warnings):
    with database(Path(s["source"])) as con:
        sid = s["session_id"]
        if s["client"] == "zcode":
            from .clients.zcode import content_kind
            mc = columns(con, "message", ["id", "session_id", "data", "time_created"])
            pc = columns(con, "part", ["id", "message_id", "session_id", "data", "time_created"])
            order = 'COALESCE(sequence, time_created), time_created, id' if "sequence" in mc else 'time_created, id'
            po = 'COALESCE(sequence, time_created), time_created, id' if "sequence" in pc else 'time_created, id'
            for row in con.execute(f'SELECT id, data, time_created FROM message WHERE session_id=? ORDER BY {order}', (sid,)):
                message_loc = f'message:{row["id"]}'
                source_loc = f'{s["source"]}#{message_loc}'
                m = json_object(row["data"], source_loc, warnings)
                if m is None:
                    continue
                role = m.get("role")
                if not isinstance(role, str):
                    warnings.append(f"invalid_shape: {source_loc}/role; 预期字符串")
                    continue
                semantics = nested_value(m, "semantics", dict, None, source_loc, warnings)
                if m.get("semantics") is not None and semantics is None:
                    continue
                semantics = semantics or {}
                if (role not in {"user", "assistant"} or semantics.get("uiVisibility") in ("hidden", "debug")
                        or semantics.get("transcriptVisibility") == "hidden" or m.get("visibility") == "model-only"):
                    continue
                text_kind = content_kind(m, semantics)
                text_role = 'context' if text_kind in ('summary', 'system_message') else role
                if not valid_id(m, "parentID", source_loc, warnings):
                    continue
                part_rows = con.execute(f'SELECT id, data FROM part WHERE session_id=? AND message_id=? ORDER BY {po}',
                                        (sid, row["id"]))
                pending_text = []
                has_tool = False
                for part in part_rows:
                    loc = f'{message_loc}/part:{part["id"]}'
                    source_part = f'{s["source"]}#{loc}'
                    b = json_object(part["data"], source_part, warnings)
                    if b is None:
                        continue
                    base = dict(native_id=row["id"], record_id=part["id"], parent_id=m.get("parentID"),
                                stamp=row["time_created"], native_session_id=sid)
                    if b.get("type") == "text" and not b.get("synthetic") and not b.get("ignored"):
                        text = nested_value(b, "text", str, None, source_part, warnings, required=True)
                        if text is not None:
                            item = event(s, loc, text_role, text, kind=text_kind, with_tool_call=has_tool, **base)
                            if text_role == 'assistant' and text_kind == 'message' and not has_tool:
                                pending_text.append(item)
                            else:
                                yield item
                    elif b.get("type") == "tool":
                        if not valid_id(b, "callID", source_part, warnings):
                            continue
                        state = nested_value(b, "state", dict, None, source_part, warnings, required=True)
                        if state is None:
                            continue
                        has_tool = True
                        for item in pending_text:
                            item['with_tool_call'] = True
                            yield item
                        pending_text.clear()
                        yield event(s, loc + "/call", "assistant", state.get("input", {}),
                                    kind="tool_call", call_id=b.get("callID"), name=b.get("tool"), **base)
                        if "output" in state:
                            yield event(s, loc + "/result", "tool", state["output"],
                                        kind="tool_result", call_id=b.get("callID"), name=b.get("tool"), **base)
                    # step-start/step-finish/timeline/compaction 是 ZCode 的生命周期与
                    # 遥测事件（token 计数、模型切换分隔、压缩操作记录）；压缩摘要本体
                    # 存于独立 message（summaryMessageId 所指），不由 compaction part 携带。
                    elif b.get("type") not in ("text", "tool", "reasoning", "thinking", "redacted_thinking",
                                               "image", "file", "document", "step-start", "step-finish",
                                               "timeline", "compaction"):
                        warnings.append(f"unsupported_body: {source_part}; 未适配的内容块")
                yield from pending_text
        elif s["client"] == "qodercn":
            columns(con, "chat_session_messages", ["session_id", "message_id", "sequence", "payload_json", "created_at"])
            for row in con.execute('SELECT message_id, payload_json, created_at FROM chat_session_messages WHERE session_id=? ORDER BY sequence, message_id', (sid,)):
                loc = f'message:{row["message_id"]}'
                source_loc = f'{s["source"]}#{loc}'
                m = json_object(row["payload_json"], source_loc, warnings)
                if m is None:
                    continue
                role = m.get("role")
                if not isinstance(role, str):
                    warnings.append(f"invalid_shape: {source_loc}/role; 预期字符串")
                    continue
                if role not in {"user", "assistant"}:
                    continue
                if not valid_id(m, "turnId", source_loc, warnings):
                    continue
                base = dict(native_id=row["message_id"], turn_id=m.get("turnId"),
                            stamp=m.get("timestamp") or row["created_at"], native_session_id=sid)
                # parts 与 text/tools 是双份投影，优先读取 parts，避免重复。
                parts = nested_value(m, "parts", list, [], source_loc, warnings)
                has_text = any(isinstance(b, dict) and b.get("type") == "text" for b in parts)
                has_tools = any(isinstance(b, dict) and b.get("type") == "tool" for b in parts)
                fallback_tools = [] if has_tools else nested_value(m, "tools", list, [], source_loc, [])
                with_tool = role == "assistant" and (
                    any(isinstance(b, dict) and valid_id(b, "id", "", []) and b.get("type") == "tool"
                        and isinstance(b.get("tool"), dict) and valid_id(b["tool"], "id", "", []) for b in parts)
                    or any(isinstance(t, dict) and valid_id(t, "id", "", []) for t in fallback_tools))
                if not has_text:
                    text = nested_value(m, "text", str, None, source_loc, warnings)
                    if text:
                        yield event(s, loc, role, text, with_tool_call=with_tool, **base)
                for i, b in enumerate(parts):
                    if not isinstance(b, dict):
                        warnings.append(f"invalid_shape: {source_loc}/part:{i}; 预期对象")
                        continue
                    if not valid_id(b, "id", f"{source_loc}/part:{i}", warnings):
                        continue
                    part_loc = loc + f"/part:{b.get('id') or i}"
                    source_part = f'{s["source"]}#{part_loc}'
                    if b.get("type") == "text":
                        text = nested_value(b, "text", str, None, source_part, warnings, required=True)
                        if text is not None:
                            yield event(s, part_loc, role, text, with_tool_call=with_tool, **base)
                    elif b.get("type") == "tool":
                        tool = nested_value(b, "tool", dict, None, source_part, warnings, required=True)
                        if tool is not None:
                            yield from qoder_tool_events(s, tool, part_loc, i, base, warnings)
                    elif b.get("type") not in ("reasoning", "thinking", "redacted_thinking", "image", "file", "document"):
                        warnings.append(f"unsupported_body: {source_part}; 未适配的内容块")
                if not has_tools:
                    tools = nested_value(m, "tools", list, [], source_loc, warnings)
                    for i, tool in enumerate(tools):
                        if not isinstance(tool, dict):
                            warnings.append(f"invalid_shape: {source_loc}/tool:{i}; 预期对象")
                        else:
                            yield from qoder_tool_events(s, tool, loc, i, base, warnings)


def read_events(s, warnings):
    if s.get('representation'):
        from . import projections
        return projections.events(s, warnings)
    if s['client'] == 'antigravity':
        from .clients import antigravity
        return antigravity.events(s, warnings)
    if s['variant'] in ('sqlite', 'desktop'):
        return sqlite_events(s, warnings)
    return json_events(s, warnings)


def _content_key(value):
    """媒体占位后仍按原始内容区分事件。只留本次读取的键，不序列化或输出载荷。"""
    if isinstance(value, dict):
        return tuple((k, _content_key(v)) for k, v in value.items())
    if isinstance(value, list):
        return tuple(map(_content_key, value))
    if isinstance(value, str):
        return hashlib.sha256(value.encode('utf-8', 'surrogatepass')).digest()
    return value


_PRIVATE_TAG = re.compile(r'<(/?)(think|thinking|analysis|reasoning|encrypted_content|redacted_thinking)(?:\s[^<>]*)?>',
                          re.I)


def visible_answer(text):
    """去掉兼容渠道用标签单独包裹的思考内容。标签不完整时隔离该消息。"""
    stack = []
    parts = []
    start = 0
    for tag in _PRIVATE_TAG.finditer(text):
        name = tag[2].lower()
        if tag[1]:
            if not stack or stack.pop() != name:
                return None
            if not stack:
                start = tag.end()
        else:
            if not stack:
                parts.append(text[start:tag.start()])
            stack.append(name)
    if stack:
        return None
    parts.append(text[start:])
    return '\n'.join(s for s in parts if s)


def render_event(item, seen, privacy, location):
    """只处理已选中的事件。原生记录可能重复，保留不同作者、不同内容块。"""
    raw = item['text']
    if (item['role'] == 'assistant' and item['kind'] in ('message', 'commentary')
            and isinstance(raw, str) and '<' in raw):
        raw = visible_answer(raw)
        if raw is None:
            privacy.warnings.append('private_block_incomplete: ' + location)
            return False
        if not raw.strip():
            return False
    item['text'] = privacy.check(raw, location, tool_text if item['kind'] in TOOL_KINDS else redact)
    if item['text'] is None:
        return False
    key = item.pop('_prompt_key', None)
    if key is None and item['record_id'] is None:
        return True
    if key is None:
        block = item['record_ref'].partition('/block:')[2]
        key = (item['record_id'], item['role'], item['kind'], item['call_id'], block,
               hashlib.sha256(item['text'].encode()).digest())
        if MEDIA_PLACEHOLDER in item['text']:
            key += (_content_key(raw),)
    if key in seen:
        return False
    seen.add(key)
    return True


UI_REFERENCE = re.compile(r"(?i)^[\w.-]+\.(?:zcode|claude|codex|qodercn|workbuddy)-session$")
UUID_PLAIN = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")


def normalize_session(client, value):
    """客户端界面复制的会话引用是 <工作区>/<ID>.<客户端>-session 虚拟路径，磁盘上不存在；
    按文件名确定性剥壳（客户端必须匹配），不做模糊匹配。ZCode 原生 ID 带 sess_ 前缀，
    裸 UUID 同样确定性补全。"""
    if client == "antigravity" and value and value.startswith("conversation://"):
        # Antigravity 界面与回答中的会话链接为 conversation://<ID>。
        value = value[len("conversation://"):].rstrip("/")
    if not value or (":" in value and not re.match(r"^[A-Za-z]:[\\/]", value)):
        return value
    name = str(value).replace("\\", "/").rsplit("/", 1)[-1]
    if UI_REFERENCE.fullmatch(name):
        stem, _, suffix = name.rpartition(".")
        client_name = suffix[:-len("-session")].lower()
        if client_name == client:
            value = stem
    if client == "zcode" and UUID_PLAIN.fullmatch(value):
        return "sess_" + value
    return value


def run(client, args):
    warnings = []
    needs_events = args.input and (args.action != 'list' or not fast_activity_list(args))
    with database_request(warnings), portable.event_request(needs_events):
        return _run(client, args, warnings)


def _run(client, args, warnings):
    role, kinds, view_name = selected_filter(args)
    complete = getattr(args, 'complete', False)
    window = None
    if getattr(args, 'window', None) is not None:
        if not complete:
            raise ReaderError('window_scope: --window 需要 --complete 和单个会话')
        from .windows import DialogueWindow
        window = DialogueWindow(args.window, MAX_DIALOGUE_BYTES)
    if view_name == 'evidence' and not complete:
        raise ReaderError('evidence_scope: 选取回执请指定 --complete 和单个会话')
    if complete and (args.action != 'read' or view_name not in ('dialogue', 'evidence') or not args.session
                     or args.query or args.record or args.offset or args.text_offset
                     or args.limit != 40 or args.max_chars != 6000 or args.format != 'json'):
        raise ReaderError('complete_scope: --complete 仅用于单会话 read 的 dialogue 或 evidence 视图')
    if getattr(args, 'with_state', False) and (
            not complete or client != 'codex' or args.source == 'file' or args.root or args.input):
        raise ReaderError('state_scope: --with-state 只用于本机 Codex --complete，不能与限定文件或独立来源合用')
    if not args.input:
        args.session = normalize_session(client, args.session)
    if args.session and args.session.startswith(client + ':') and not (args.input or args.root):
        variant = args.session.split(':')[1]
        if variant in ('history', 'fts', 'steps', 'workbuddy-index', 'state') and args.source in (None, 'both'):
            args.source = 'sqlite'
        elif (variant in ('jsonl', 'file', 'subagent') and args.source == 'both'
              and (client != 'antigravity' or variant == 'file')):
            args.source = 'file'
    single_file = (len(args.root or ()) == 1 and Path(args.root[0]).expanduser().is_file() and
                   str(args.root[0]).lower().endswith(('.jsonl', '.jsonl.zst')))
    if (args.action == 'read' and len(args.root or ()) == 1 and Path(args.root[0]).expanduser().is_file()
            and str(args.root[0]).lower().endswith(('.md', '.bak'))):
        raise ReaderError('unsupported_source: sessions 需要原生会话。记忆用 memory read --path，导出的 Markdown 可直接读文件')
    if args.action == 'read' and not args.session and not single_file:
        raise ReaderError('read_requires_session: 提供 --session 或用 --root 指定一个会话正文文件')
    source_warnings = {} if args.action == "list" else None
    compressed_twins = {}
    explicit_db = client in ('codex', 'antigravity', 'workbuddy') and any(
        Path(p).suffix in ('.sqlite', '.db') for p in (args.root or []))
    if args.source or args.input or explicit_db:
        from . import projections
        sessions = projections.catalogue(client, args, warnings, source_warnings, compressed_twins)
    else:
        sessions = catalogue(client, args, warnings, source_warnings, compressed_twins)
    if args.session:
        sessions = [s for s in sessions if args.session in {s["session_id"], s["session_ref"]}]
        if not sessions and args.action != "list":
            raise ReaderError("session_not_found_in_checked_sources: 未找到可读取的单会话来源；用 --root 指定原件并检查 warnings", warnings)
        if len(sessions) != 1 and args.action != 'list':
            raise ambiguous_sources((s['source'] for s in sessions), warnings)
    if args.action == 'read' and not args.session and len(sessions) != 1:
        raise ReaderError('session_not_found_in_checked_sources: 无法从指定文件确认唯一会话', warnings)
    if complete:
        target_session = sessions[0]
        if args.with_state:
            from .native_memory import state_rows
            sid = target_session['session_id']
            index = state_rows(Path.home() / '.codex', warnings, sid)
            if sid not in index:
                warnings.append('thread_metadata_missing: 当前线程无法核对记忆资格')
            target_session['memory_mode'] = index.get(sid, {}).get('memory_mode') or 'unknown'
        dialogue_bytes = 0
        receipts_seen = receipts_kept = receipt_fragments = 0
    if args.action == "search" and not args.query:
        raise ReaderError("search_requires_query")
    query = (args.query or "").casefold()
    data = []
    has_more = False
    matched = 0
    snapshots = {}
    examined = eligible = completed_sessions = 0
    if args.action == "list":
        candidates = [s for s in sessions if matches_title_or_id(query, s.get('title'), s['session_id'])]
        unknown_times = sum(s.get('dialogue_time_status') == 'unknown' for s in candidates)
        unknown_creation = 0
        if args.time_basis == 'activity' and args.until is not None:
            unknown_creation = sum(epoch(s.get('created_at'), None) is None for s in candidates)
            if unknown_creation:
                warnings.append(f'creation_time_unknown: {unknown_creation} 个候选无法核实创建时间上界，已保留')
        if args.time_basis == 'activity' and args.since is not None:
            missing_activity = sum(epoch(s.get('updated_at'), None) is None for s in candidates)
            if missing_activity:
                warnings.append(f'activity_time_unknown: {missing_activity} 个候选缺少最近活动时间，已保留')
        if unknown_times and args.time_basis == 'dialogue':
            warnings.append(f'dialogue_time_unknown: {unknown_times} 个候选会话缺少完整问答时间；保留在结果中')
        cursor = min(args.offset, len(candidates))
        # JSONL 从同一次枚举中按页输出，避免每页重查活跃目录、重复或跳过会话。
        stream_list = getattr(args, 'format', None) == 'jsonl'
        while cursor < len(candidates) and (stream_list or len(data) < args.limit):
            item = candidates[cursor]
            cursor += 1
            if item.get('metadata_scan') == 'filename':
                local = source_warnings.setdefault(item['source'], [])
                read_metadata_header(item, local)
                if item['id_origin'] == 'filename' and not UUID_PLAIN.fullmatch(item['session_id']):
                    warnings.extend(local)
                    warnings.append(f'source_error: {item["source"]}; 未确认会话身份，请用 --catalog-metadata')
                    continue
            if stream_list and item.get('backend') == 'file' and not args.input:
                try:
                    info = Path(item['source']).stat()
                    item.update(file_size=info.st_size, file_mtime_ns=info.st_mtime_ns)
                except OSError:
                    warnings.append('file_metadata_unavailable: 读取会话属性失败')
            data.append(item)
        has_more = cursor < len(candidates)
        returned_sources = {s["source"] for s in data}
        warnings_outside_filter = sum(sum(not is_notice(w) for w in items) for source, items in source_warnings.items()
                                      if source not in returned_sources)
        for source in sorted(returned_sources):
            warnings.extend(source_warnings.get(source, []))
            if source in compressed_twins:
                warnings.append(f"compressed_twin: {compressed_twins[source]}; 优先读取 {source}")
    else:
        privacy = PrivacyReport()
        references = Counter(s['session_ref'] for s in sessions)
        for source_number, s in enumerate(sessions, 1):
            path = Path(s["source"])
            if s['source'] in compressed_twins:
                warnings.append(f"compressed_twin: {compressed_twins[s['source']]}; 优先读取 {s['source']}")
            fp = fingerprint(path)
            # 同一线程的不同段可能连字节偏移都相同。只在引用冲突时改用原件路径，
            # 使按 --root FILE 续读能直接使用返回的来源定位符。
            shared = references[s['session_ref']] > 1
            if shared:
                s = dict(s, source=str(path.resolve()))
            snapshot_key = redact(s['source']) if shared else s['session_ref']
            snapshots[snapshot_key] = fp
            if args.snapshot and (s.get("backend") == "sqlite" or s["variant"] in {"sqlite", "desktop"} or args.snapshot != fp):
                raise ReaderError("snapshot_changed_or_unsupported: JSONL 已变化，或 SQLite 不支持跨请求冻结；重新定位后读取")
            # 先解析形状，再按工具、角色、时间、查询条件筛选，不能隐藏解析缺口。
            seen = set()
            for number, e in enumerate(read_events(s, warnings), 1):
                examined += 1
                if e['kind'] not in kinds or (role and e['role'] != role):
                    continue
                # 一个会话可能中途切换工作区。供提取使用的问答只保留可确认属于范围内的消息。
                if complete and args.project:
                    locations = [e['project']] if e.get('project') else s.get('projects', [])
                    if not locations or not all(project_matches(p, args.project) for p in locations):
                        if not e.get('project'):
                            warnings.append('event_project_unknown: 问答的工作区无法核实，已排除')
                        continue
                target = not args.record or args.record in {e["record_ref"], e["source_ref"]}
                # 精确展开已命中的记录时仍核对来源形状，但不再渲染后续无关正文。
                # 命中前的预检和去重照常进行，不能用偏移或指定记录绕过先前风险。
                if matched and not target:
                    continue
                if not render_event(e, seen, privacy, f'source:{source_number}/event:{number}'):
                    continue
                if args.since is not None or args.until is not None:
                    instant = epoch(e['timestamp'], None)
                    if instant is None:
                        if complete:
                            warnings.append('event_time_unknown: 问答的时间无法核实，已排除')
                            continue
                        warnings.append(f'event_time_unknown: {e["source_ref"]}；保留时间未定的候选')
                    elif ((args.since is not None and instant < args.since) or
                          (args.until is not None and instant > args.until)):
                        continue
                eligible += 1
                if query and query not in e["text"].casefold():
                    continue
                if not target:
                    continue
                if matched >= args.offset:
                    if not complete and len(data) == args.limit:
                        has_more = True; break
                    text = e["text"]
                    if args.action == "search":
                        pos = match_start(text, query)
                        begin = max(0, pos - args.max_chars // 3)
                    else:
                        begin = args.text_offset
                    e["text"] = text if complete else text[begin:begin + args.max_chars]
                    e["text_offset"] = begin
                    e["text_chars"] = len(text)
                    e["truncated"] = not complete and (begin > 0 or len(text) > args.max_chars)
                    e["next_text_offset"] = begin + len(e["text"]) if begin + len(e["text"]) < len(text) else None
                    if shared:
                        e['snapshot_key'] = snapshot_key
                        e['record_ref'] = e['source_ref']
                    selected = [e]
                    if view_name == 'evidence' and e['kind'] == 'tool_result':
                        from .receipts import select as select_receipts
                        receipts_seen += 1
                        spans = select_receipts(text) if e['role'] == 'tool' else []
                        if not spans:
                            continue
                        selected = [dict(e, text=text[start:end], text_offset=start, receipt=label, excerpt=True)
                                    for label, start, end in spans]
                        receipts_kept += 1
                        receipt_fragments += len(selected)
                    for row in selected:
                        if window is not None:
                            window.add(row)
                            continue
                        if complete:
                            dialogue_bytes += len(json.dumps(row, ensure_ascii=False).encode('utf-8'))
                            if dialogue_bytes > MAX_DIALOGUE_BYTES:
                                raise ReaderError('dialogue_too_large: 问答超过 8 MiB，请用 --window 1 或缩小时间范围')
                        data.append(row)
                matched += 1
            if fingerprint(path) != fp:
                if complete:
                    raise ReaderError('source_changed_during_read: 问答原件发生变化，请重新读取')
                warnings.append("source_changed_during_read")
            if has_more:
                break
            completed_sessions += 1
        warnings.extend(privacy.warnings)
    if window is not None:
        window_info = window.finish()
        data = window.rows
        dialogue_bytes = window.returned
    gaps = [warning for warning in warnings if not is_notice(warning)]
    metadata_complete = all(s.get("metadata_complete", True) for s in (data if args.action == "list" else sessions)) and not any(
        not warning.startswith(("unsupported_body:", "privacy_isolated:", "privacy_skipped:")) for warning in gaps)
    body_formats = {s.get("body_format") for s in sessions}
    if args.action == "list":
        content_status = "not_requested"
    elif not examined and "unsupported" in body_formats and "supported" not in body_formats:
        content_status = "unsupported"
    elif not sessions and any("unsupported" in w or "mixed_session_ids" in w for w in warnings):
        content_status = "unsupported"
    elif gaps or not metadata_complete:
        content_status = "partial"
    elif data:
        content_status = "matches"
    elif not sessions:
        content_status = "no_match" if args.query else "filtered_out"
    elif not examined and not any(s.get("body_records", 0) for s in sessions):
        content_status = "metadata_only"
    elif eligible and args.query and not matched:
        content_status = "no_match"
    else:
        content_status = "filtered_out"
    scans = {s['metadata_scan'] for s in (data if args.action == 'list' else sessions)
             if s.get('metadata_scan') and s['metadata_scan'] != 'session_table'}
    jsonl_scan = next(iter(scans)) if len(scans) == 1 else ('mixed' if scans else 'not_applicable')
    next_offset = (cursor if args.action == "list" else args.offset + len(data)) if has_more else None
    result = scrub(dict(schema="conversation-readers/v1", object_type="session", client=client, action=args.action,
                next_offset=next_offset,
                has_more=has_more, snapshot=snapshots,
                coverage=dict(checked_sessions=len(sessions),
                              scan_complete=not gaps and metadata_complete and not has_more
                              and (args.action == "list" or completed_sessions == len(sessions)),
                              metadata_complete=metadata_complete,
                              jsonl_metadata_scan=jsonl_scan,
                              content_status=content_status, examined_events=examined,
                              completed_body_sessions=completed_sessions,
                              tools_included=any(kind in kinds for kind in TOOL_KINDS),
                              event_kinds=list(kinds), role=role,
                              view=view_name,
                              time_basis=getattr(args, "time_basis", "activity") if args.action == "list" else "event_timestamp",
                              sqlite_consistency="per_query_read_transaction; pagination_is_live"),
                warnings=list(dict.fromkeys(warnings))))
    # 正文已在切片前完整遮蔽，直接使用切片以保持偏移。
    result["items"] = scrub(data) if args.action == "list" else data
    if args.action == "list":
        result["warnings_outside_filter"] = warnings_outside_filter
        result["coverage"]["unknown_dialogue_times"] = unknown_times
        result["coverage"]["unknown_creation_times"] = unknown_creation
    else:
        result['coverage']['privacy'] = privacy.counts
    if single_file:
        result['coverage']['source_scope'] = 'specified_file'
    elif (args.session and args.action in ('read', 'search') and not args.catalog_metadata
          and not args.project and len(args.root or ()) <= 1):
        result['coverage']['source_scope'] = 'targeted_session'
    if args.source or args.input or explicit_db:
        representations = sorted({s['representation'] for s in sessions if s.get('representation')})
        result['coverage']['representations'] = representations
        result['coverage']['sources'] = dict(Counter(s['backend'] for s in sessions))
        if args.action != 'list' and set(representations).intersection(
                {'paginated_items', 'indexed_dialogue', 'step_dialogue'}):
            result['coverage']['original_history_complete'] = False
            if ('indexed_dialogue' in representations or view_name in ('full', 'process') or
                    ('step_dialogue' in representations and set(kinds) - {'message', 'user_command'})):
                result['coverage'].update(scan_complete=False, content_status='partial')
                result['warnings'].append('projection_only: 数据库只保留部分可见事件，完整过程请查原文件')
    if complete:
        result['session'] = scrub({k: target_session.get(k) for k in (
            'session_ref', 'session_id', 'project', 'projects', 'memory_mode', 'representation',
            'backend', 'rollout_id', 'parent_session_id', 'thread_source')})
        if args.project:
            selected = [p for p in target_session.get('projects', []) if project_matches(p, args.project)]
            result['session'].update(projects=scrub(selected), project=scrub(selected[0]) if len(selected) == 1 else None)
        result['coverage'].update(single_pass=True, dialogue_bytes=dialogue_bytes)
        if window is not None:
            result['coverage']['window'] = window_info
        if view_name == 'evidence':
            result['coverage']['receipts'] = dict(examined=receipts_seen, included=receipts_kept,
                                                  omitted=receipts_seen - receipts_kept, fragments=receipt_fragments)
    result["runtime"] = runtime.describe()
    return result


def parser(client):
    p = argparse.ArgumentParser(description=f"{client} Skill 内部只读脚本；不会写原始记录或记忆库。")
    p.add_argument("action", choices=["list", "search", "read"])
    p.add_argument('--source', choices=['file', 'sqlite', 'both'], help='只读文件、只读库或并列列出两种来源')
    p.add_argument('--input', help='只读取明确提供的统一会话材料 .jsonl 或 .sqlite')
    p.add_argument("--root", action="append", help="明确来源目录、JSONL 或已支持的 SQLite；可重复")
    p.add_argument("--catalog-metadata", action="store_true", help="核对完整记录中的改名、工作区、问答时间和同 ID 来源")
    p.add_argument("--session", help="原生 ID 或 list 返回的 session_ref")
    p.add_argument('--complete', action='store_true', help='单会话 dialogue 或 evidence，预检后每次至多 8 MiB')
    p.add_argument('--window', type=positive, help='与 --complete 合用，读取指定窗口，首个窗口为 1')
    p.add_argument('--with-state', action='store_true', help='本机 Codex --complete 额外读取线程索引以核对记忆资格')
    p.add_argument("--project", help="项目目录，按路径边界匹配")
    p.add_argument("--query", help="正文关键词；list 时仅匹配标题或 ID")
    p.add_argument("--since", type=date_arg, help="ISO 日期/时间；无时区按 UTC")
    p.add_argument("--until", type=date_arg, help="ISO 日期/时间，上界含给定时刻")
    p.add_argument("--time-basis", choices=["activity", "dialogue"], default="activity",
                   help="list 的时间筛选与排序依据：activity(最近活动 updated_at) 或 dialogue(最近问答 last_message_at)")
    p.add_argument("--offset", type=nonnegative, default=0)
    p.add_argument("--limit", type=positive, default=40)
    p.add_argument("--max-sessions", type=positive, default=200)
    p.add_argument("--max-chars", type=positive, default=6000)
    p.add_argument("--role", choices=["user", "assistant", "tool", "context"], help="按事件角色过滤")
    content = p.add_mutually_exclusive_group()
    content.add_argument("--view", choices=tuple(VIEWS),
                         help="按统一语义视图抽取：dialogue(问答正文)、user(人类发言)、assistant(AI回复)、process(AI过程)、full(完整记录)")
    content.add_argument("--kind", nargs="+", action="extend", choices=EVENT_KINDS,
                         help="read/search 选取的事件类型，默认只读 message。可指定多种")
    content.add_argument("--include-tools", action="store_true", help="兼容旧调用，纳入所有已支持的可见事件")
    p.add_argument("--include-subagents", action="store_true")
    p.add_argument("--snapshot", help="read 首次返回的 JSONL 指纹；变化时报错，不假装稳定分页")
    p.add_argument("--record", help="read 精确展开返回的 record_ref 或 source_ref")
    p.add_argument("--text-offset", type=nonnegative, default=0, help="与 --record 配合读取长正文后续字符")
    p.add_argument("--format", choices=["json", "markdown", "jsonl"], default="json")
    return p


def nonnegative(value):
    n = int(value)
    if n < 0:
        raise argparse.ArgumentTypeError("必须 >= 0")
    return n


def positive(value):
    n = nonnegative(value)
    if n == 0:
        raise argparse.ArgumentTypeError("必须 > 0")
    return n


def date_arg(value):
    try:
        d = parse_iso(value)
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    except ValueError as exc:
        raise argparse.ArgumentTypeError("需要 ISO 日期或时间") from exc


def execute(client, args):
    """普通命令与单轮批量读取共用参数检查、预检和错误回执。"""
    try:
        if args.limit > 200 or args.max_chars > 100000:
            raise ReaderError("limit_exceeded: --limit <= 200，--max-chars <= 100000；用分页展开")
        if args.since is not None and args.until is not None and args.since > args.until:
            raise ReaderError("invalid_time_range")
        if (args.record or args.text_offset) and args.action != "read":
            raise ReaderError("record_expansion_requires_read")
        if args.text_offset and not args.record:
            raise ReaderError("text_offset_requires_record")
        if args.format == 'jsonl' and (args.action != 'list' or args.offset):
            raise ReaderError('jsonl_requires_full_list: 对话 JSONL 仅用于从头列出清单')
        return 0, run(client, args)
    except (ReaderError, OSError, sqlite3.Error, ValueError) as exc:
        error = dict(error=redact(str(exc)), object_type="session", client=client,
                     warnings=scrub(getattr(exc, "warnings", [])))
        if getattr(exc, 'candidates', None):
            error['candidates'] = scrub(exc.candidates)
        return 2, error


def pages(output, limit):
    rows = output.pop('items')
    for offset in range(0, max(1, len(rows)), limit):
        end = offset + limit
        more = end < len(rows)
        coverage = dict(output['coverage'], total_items=len(rows),
                        scan_complete=output['coverage']['scan_complete'] and not more)
        yield dict(output, coverage=coverage, items=rows[offset:end],
                   has_more=more, next_offset=end if more else None)


def main(client, argv=None):
    if client not in CLIENTS:
        raise ReaderError("unknown_client")
    args = parser(client).parse_args(argv)
    code, output = execute(client, args)
    if code:
        print(json.dumps(output, ensure_ascii=False))
        return code
    if args.format == 'jsonl':
        for page in pages(output, args.limit):
            print(json.dumps(page, ensure_ascii=False))
    elif args.format == "json":
        print(json.dumps(output, ensure_ascii=False, indent=2))
    else:
        print(f"# {client} 对话读取\n")
        for item in output["items"]:
            if args.action == "list":
                print(f'- {item["session_ref"]} — {item.get("title") or "无原生标题"}')
            else:
                print(f'## {item["role"]} · {item["kind"]} · {item["timestamp"] or "时间未知"}\n')
                details = {k: item[k] for k in ("tool_name", "call_id", "status", "phase", "with_tool_call")
                           if item.get(k) is not None}
                if details:
                    print(json.dumps(details, ensure_ascii=False) + '\n')
                print(item["text"] + '\n')
                print(f'来源：`{item["record_ref"]}`；原件：`{item["source_ref"]}`；截断：{item["truncated"]}\n')
        print("\n读取边界：" + json.dumps({k: output[k] for k in ["next_offset", "has_more", "coverage", "warnings"]}, ensure_ascii=False))
    return 0
