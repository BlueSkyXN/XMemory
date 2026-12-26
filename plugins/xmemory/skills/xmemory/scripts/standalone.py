"""独立入口共享的配置。读取器、模型程序和正式库相互独立。"""
import json
import os
from pathlib import Path
import re
import sys
import tempfile

import extraction
from sources import CLIENTS, Failure


def read_config(path):
    try:
        raw = path.expanduser().read_text(encoding='utf-8')
        if path.suffix.lower() == '.json':
            result = json.loads(raw, object_pairs_hook=extraction.unique_fields)
        else:
            try:
                import tomllib
            except ImportError:
                raise Failure('toml_unavailable', 'TOML 配置需要 Python 3.11+。旧版 Python 可用 JSON 或显式参数') from None
            result = tomllib.loads(raw)
        if not isinstance(result, dict):
            raise ValueError
        return result
    except (OSError, ValueError, TypeError, RecursionError, RuntimeError):
        raise Failure('invalid_config', '请核对配置文件路径、编码和格式') from None


def configure(args):
    collect = args.command == 'collect'
    path = args.config
    if not path and collect:
        default = Path.home() / '.config/xmemory/config.toml'
        if default.exists():
            path = default
    data = read_config(path) if path else {}
    allowed = {'p1': {'provider', 'api', 'model', 'effort', 'prompt_file', 'provider_python'},
               # 供 build 使用，单会话命令不读取。
               'model': {'provider', 'api', 'model', 'effort', 'agent', 'agent_model', 'output_tokens', 'timeout'},
               'limits': {'budget', 'output_tokens', 'context_tokens', 'max_calls', 'timeout'},
               'collection': {'clients', 'timezone', 'state_dir', 'run', 'overview', 'session_clients'}}
    bad = Failure('invalid_config', '请检查配置的字段、类型及客户端范围。凭据使用环境变量')
    for section, options in data.items():
        if section not in allowed or not isinstance(options, dict) or set(options) - allowed[section]:
            raise bad
    p1, limits, opts = (data.get(n, {}) for n in ('p1', 'limits', 'collection'))
    if (any(not isinstance(v, str) or not v.strip() for v in p1.values())
            or any(type(v) is not int for v in limits.values())):
        raise bad

    def relative(value):
        # venv 的 python 常为符号链接。跟到系统解释器会丢失虚拟环境中的 SDK。
        try:
            return path.expanduser().absolute().parent / Path(value).expanduser()
        except (RuntimeError, ValueError, OSError):
            raise bad from None

    for key, default in [('budget', 48000), ('output_tokens', 12288), ('max_calls', 1),
                         ('timeout', 120), ('context_tokens', None)]:
        if getattr(args, key) is None:
            setattr(args, key, limits.get(key, default))
    if not args.runner:
        for key in ('provider', 'api', 'model', 'effort'):
            if getattr(args, key) is None:
                setattr(args, key, os.environ.get('XMEMORY_' + key.upper()) or p1.get(key))
        if args.provider not in (None, 'codex', 'openai-compatible'):
            raise bad
        if not args.provider_python and 'provider_python' in p1:
            args.provider_python = relative(p1['provider_python'])
    if not args.prompt_file and 'prompt_file' in p1:
        args.prompt_file = relative(p1['prompt_file'])
    if not collect:
        return
    if any(type(opts[k]) is not bool for k in ('run', 'overview') if k in opts):
        raise bad
    for k in ('clients', 'session_clients'):
        if k in opts and (not isinstance(opts[k], list) or any(c not in CLIENTS for c in opts[k])):
            raise bad
    for k in ('state_dir', 'timezone'):
        if k in opts and (not isinstance(opts[k], str) or not opts[k].strip()):
            raise bad
    if not args.state_dir:
        args.state_dir = (relative(opts['state_dir']) if 'state_dir' in opts else
                          Path.home() / '.local/share/xmemory/collection')
    args.timezone = args.timezone or opts.get('timezone')
    args.dry_run = args.dry_run or not (args.run or (opts.get('run') and args.configured_run))
    args.clients = args.client or opts.get('clients', [])
    args.session_clients = [] if args.client or args.kind else opts.get('session_clients', [])
    args.overview = opts.get('overview', False) and not args.client and not args.kind
    if not args.clients and not args.session_clients:
        raise Failure('clients_required', '请用 --client 或配置文件选择采集来源')


def model_defaults(args):
    """地址和密钥只由适配器读取。显式选择 Codex 时才继承其模型参数。"""
    if args.provider == 'codex' and not (args.api and args.model and args.effort):
        path = Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex') / 'config.toml'
        cfg = read_config(path)
        providers = cfg.get('model_providers', {})
        name = cfg.get('model_provider')
        entry = providers.get(name) if isinstance(providers, dict) and isinstance(name, str) else None
        if cfg.get('profile') or not isinstance(entry, dict):
            raise Failure('provider_options', '请确认 Codex 顶层自定义渠道，命名配置请用独立 runner')
        args.model = args.model or cfg.get('model')
        args.effort = args.effort or cfg.get('model_reasoning_effort')
        args.api = args.api or entry.get('wire_api')
    args.api = args.api or 'responses'
    if (args.api not in ('chat', 'responses') or not isinstance(args.model, str) or not args.model.strip()
            or (args.effort is not None and (not isinstance(args.effort, str)
                                             or not re.fullmatch('[A-Za-z0-9_][A-Za-z0-9_-]*', args.effort)))):
        raise Failure('provider_options', '请核对 --model、--api 和 --effort，推理强度按原值传递')


def identify(args):
    if args.input and (not args.client or not args.session) and args.input.lower().endswith('.jsonl'):
        try:
            with Path(args.input).expanduser().open(encoding='utf-8-sig') as f:
                for line in f:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    if (not isinstance(row, dict) or row.get('client') not in CLIENTS
                            or not isinstance(row.get('session_id'), str) or not row['session_id']):
                        raise ValueError
                    if (args.client and args.client != row['client']) or (
                            args.session and args.session != row['session_id']):
                        raise Failure('ambiguous_input', '多个来源或会话请同时指定 --client 和 --session')
                    args.client, args.session = row['client'], row['session_id']
        except (OSError, ValueError, RuntimeError, RecursionError):
            raise Failure('invalid_input', '请提供单会话 Reader JSONL，或明确指定来源和会话') from None
    if not args.client or not args.session:
        raise Failure('session_required', '请指定 --client 和 --session，或用 --input 提供单会话 JSONL')


def p1(args):
    if args.input and args.session_root:
        raise Failure('input_scope_conflict', '独立材料和客户端原件分开读取')
    if args.part is not None and args.part < 1:
        raise Failure('invalid_part', '分段从 1 开始')
    if args.output:
        from progress import private_path
        target = private_path(args.output)
        if target.exists() or not target.parent.is_dir():
            raise Failure('invalid_output', '请在现有目录指定新的输出文件')
    if args.input == '-':
        with tempfile.TemporaryDirectory(prefix='xmem-') as tmp:
            path = Path(tmp)/'input.jsonl'
            with path.open('xb') as stream:
                import shutil
                shutil.copyfileobj(sys.stdin.buffer, stream)
            args.input, args.stream_input = str(path), True
            identify(args)
            result = extraction.run(args)
    else:
        identify(args)
        result = extraction.run(args)
    if args.output and not args.dry_run:
        try:
            with os.fdopen(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w', encoding='utf-8') as f:
                json.dump(result, f, ensure_ascii=False)
        except OSError:
            raise Failure('output_failed', '未能保存候选，请核对输出目录和已发生的调用') from None
        return dict(schema=result['schema'], route=result['route'], output=str(target),
                    source_revision=result['source_revision'], model_calls=result['model_calls'],
                    count=len(result.get('candidates', [])), warnings=result['warnings'],
                    next_part=result['next_part'], next_window=result.get('next_window'))
    return result
