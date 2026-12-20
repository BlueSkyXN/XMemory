#!/usr/bin/env python3
"""可选的单次模型适配器。用独立 Python 与官方 OpenAI SDK，核心 Skill 保持标准库运行。"""
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit


class IncompleteResponse(ValueError):
    """供应商未正常完成生成。"""

    def __init__(self, reason, response, api):
        # 不转交响应正文、推理及任意供应商错误，仅保留已知的结束原因和计数。
        self.reason = reason if reason in ('length', 'max_output_tokens', 'content_filter', 'tool_calls',
                                           'function_call', 'failed', 'cancelled', 'in_progress') else 'unknown'
        self.counts = token_counts(response, api)
        super().__init__(self.reason)


class EmptyResponse(IncompleteResponse):
    """供应商返回了成功状态，但没有可用正文。"""


def provider():
    """只使用当前 Codex 自定义渠道。没有凭据时不尝试个人登录、其他渠道或公开默认地址。"""
    import tomllib
    root = Path(os.environ.get('CODEX_HOME') or (Path.home() / '.codex')).expanduser()
    with (root / 'config.toml').open('rb') as stream:
        config = tomllib.load(stream)
    if config.get('profile'):
        raise ValueError('ambiguous_profile')
    provider_id = config.get('model_provider')
    entry = config.get('model_providers', {}).get(provider_id)
    if not isinstance(entry, dict):
        raise ValueError('custom_provider_required')
    url = entry.get('base_url')
    if not isinstance(url, str):
        raise ValueError('missing_url')
    if any(entry.get(k) for k in ('http_headers', 'env_http_headers', 'query_params', 'auth')):
        raise ValueError('unsupported_provider_options')
    name = entry.get('env_key')
    key = os.environ.get(name) if name else entry.get('experimental_bearer_token')
    return credentials(url, key)


def credentials(url, key):
    route = urlsplit(url or '')
    local = route.hostname in ('localhost', '127.0.0.1', '::1')
    if (not route.hostname or route.username or route.password or route.query or route.fragment or
            not (route.scheme == 'https' or (local and route.scheme == 'http'))):
        raise ValueError('invalid_url')
    if not isinstance(key, str) or not key.strip():
        raise ValueError('missing_provider_key')
    return url, key


def token_counts(response, api):
    usage = getattr(response, 'usage', None)
    fields = ('input_tokens', 'output_tokens') if api == 'responses' else ('prompt_tokens', 'completion_tokens')
    result = {}
    for key, dst in zip(fields, ('input_tokens', 'output_tokens')):
        n = getattr(usage, key, None)
        if type(n) is int and n >= 0:
            result[dst] = n
    details = getattr(usage, fields[1] + '_details', None)
    reasoning = getattr(details, 'reasoning_tokens', None)
    if type(reasoning) is int and reasoning >= 0:
        result['reasoning_tokens'] = reasoning
        if 'output_tokens' in result and reasoning > result['output_tokens']:
            result['counter_warning'] = 'reasoning_exceeds_output'
    return result


def invoke(client, task, args):
    """每份输入仅发一次请求。两条协议不相互重试。"""
    system = task['instruction']
    content = json.dumps({k: task[k] for k in ('allowed_kinds', 'answer_template', 'messages', 'continuity') if k in task},
                         ensure_ascii=False, separators=(',', ':'))
    if args.api == 'responses':
        response = client.responses.create(
            model=args.model, instructions=system, input=content,
            # 一些兼容渠道拒绝 Responses 的结构化输出选项。两种协议共用本地候选校验。
            **({'reasoning': {'effort': args.effort}} if args.effort else {}),
            max_output_tokens=args.output_tokens, store=False)
        if response.status != 'completed':
            details = getattr(response, 'incomplete_details', None)
            raise IncompleteResponse(getattr(details, 'reason', None) or response.status, response, args.api)
        text = response.output_text
    else:
        response = client.chat.completions.create(
            model=args.model, messages=[{'role': 'system', 'content': system}, {'role': 'user', 'content': content}],
            **({'reasoning_effort': args.effort} if args.effort else {}), response_format={'type': 'json_object'},
            max_completion_tokens=args.output_tokens, store=False)
        choice = response.choices[0]
        if choice.finish_reason != 'stop':
            raise IncompleteResponse(choice.finish_reason, response, args.api)
        text = choice.message.content
    if not isinstance(text, str) or not text.strip():
        raise EmptyResponse('unknown', response, args.api)
    receipt = dict(api=args.api, requested_model=args.model, requested_effort=args.effort,
                   model_matched=getattr(response, 'model', None) == args.model, **token_counts(response, args.api))
    return dict(answer=text, usage=receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--check', action='store_true', help='仅核对本机环境和渠道，不验证远端可用性')
    parser.add_argument('--model', required=True)
    parser.add_argument('--provider', choices=('codex', 'openai-compatible'), default='codex')
    parser.add_argument('--api', choices=('responses', 'chat'), required=True)
    parser.add_argument('--effort')
    parser.add_argument('--timeout', type=int, default=120)
    parser.add_argument('--output-tokens', type=int, default=12288)
    args = parser.parse_args()
    if not 128 <= args.output_tokens <= 65536 or not 1 <= args.timeout <= 3600:
        return 12
    logging.disable(logging.CRITICAL)
    try:
        if args.provider == 'codex':
            url, key = provider()
        else:
            url, key = credentials(os.environ.get('XMEMORY_BASE_URL'), os.environ.get('XMEMORY_API_KEY'))
        from openai import OpenAI, DefaultHttpxClient
    except ImportError:
        return 10
    except (OSError, ValueError, TypeError, AttributeError):
        return 11
    if args.check:
        print(json.dumps(dict(configured=True, api=args.api, model=args.model, effort=args.effort, requests=0)))
        return 0
    try:
        raw = sys.stdin.buffer.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            return 12
        task = json.loads(raw)
        with OpenAI(api_key=key, base_url=url, max_retries=0, timeout=args.timeout,
                    http_client=DefaultHttpxClient(follow_redirects=False)) as client:
            result = invoke(client, task, args)
        sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode('utf-8'))
        return 0
    except IncompleteResponse as exc:
        if exc.reason != 'unknown' or exc.counts:
            print(json.dumps(dict(finish_reason=exc.reason, **exc.counts)))
        return 17 if isinstance(exc, EmptyResponse) else 16
    except Exception as exc:
        # 供应商异常可能带有 URL、请求片段或凭据。只传递类别和 HTTP 状态码。
        status = getattr(exc, 'status_code', None)
        if type(status) is int and 400 <= status <= 599:
            print(json.dumps({'http_status': status}))
            return 13
        if type(exc).__name__ in ('APITimeoutError', 'APIConnectionError'):
            return 14
        return 15


if __name__ == '__main__':
    raise SystemExit(main())
