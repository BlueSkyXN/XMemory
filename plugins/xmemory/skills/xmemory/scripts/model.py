"""模型执行端。直接请求兼容接口，或调用客户端的非交互模式。只收发文本，不挂工具，不自动重发。"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from sources import Failure
import standalone

APIS = ('responses', 'chat', 'messages')
# 每次加工请求都带这个标记。客户端可能保存非交互会话，采集时据此跳过，避免把加工过程又当成素材。
MARK = '[xmemory-pipeline]'
AGENTS = {
    # 提示词走标准输入或参数，工具全部关闭。工作目录是临时空目录，不加载项目指令。
    'claude': ['claude', '-p', '--output-format', 'text', '--tools', '', '--no-session-persistence',
               '--disable-slash-commands', '--strict-mcp-config'],
    'agy': ['agy', '--output-format', 'text', '--sandbox', '--disable-slash-commands', '--mode', 'plan'],
}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def settings(path, **override):
    """命令行优先，其次配置文件的 [model]，没有时沿用已有的 [p1]。"""
    if path is None:
        default = Path.home() / '.config/xmemory/config.toml'
        path = default if default.is_file() else None
    data = standalone.read_config(path) if path else {}
    sections = [data.get(name, {}) for name in ('p1', 'model')]
    if not all(isinstance(s, dict) for s in sections):
        raise Failure('invalid_config', '请检查 [model] 的格式')
    result = {k: v for section in sections for k, v in section.items()}
    if override.get('agent') or override.get('provider'):
        # 显式选择一种执行端时，不沿用配置里的另一种。
        for key in ('agent', 'provider'):
            result.pop(key, None)
    result.update({k: v for k, v in override.items() if v is not None})
    if not result.get('agent') and result.get('provider') not in (None, 'codex', 'openai-compatible'):
        raise Failure('invalid_config', '请核对模型渠道，provider 可选 codex 或 openai-compatible')
    if result.get('agent') and not isinstance(result['agent'], str):
        raise Failure('invalid_config', '请将 agent 设为客户端命令名')
    return result


def _positive(options, key, default):
    value = options.get(key, default)
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,9}', value.strip()):
        value = int(value)
    if type(value) is not int or value <= 0:
        raise Failure('invalid_config', '请将模型配置中的 %s 设为正整数' % key)
    return value


def _codex_route(options):
    root = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').expanduser()
    config = standalone.read_config(root / 'config.toml')
    providers = config.get('model_providers')
    entry = providers.get(config.get('model_provider')) if isinstance(providers, dict) else None
    if config.get('profile') or not isinstance(entry, dict):
        raise Failure('provider_options', '请确认 Codex 配置里选中了顶层自定义渠道')
    if any(entry.get(k) for k in ('http_headers', 'env_http_headers', 'query_params', 'auth')):
        raise Failure('provider_options', '该渠道需要额外请求头或登录方式，请改用 --agent')
    name = entry.get('env_key')
    key = os.environ.get(name) if name else entry.get('experimental_bearer_token')
    options.setdefault('model', config.get('model'))
    options.setdefault('effort', config.get('model_reasoning_effort'))
    options.setdefault('api', entry.get('wire_api'))
    return entry.get('base_url'), key


def _events(reply):
    """逐条读取服务端事件。长时间推理时靠持续到达的事件确认连接仍然有效。"""
    for raw in reply:
        line = raw.decode('utf-8', 'replace').strip()
        if line.startswith('data:') and line != 'data: [DONE]':
            yield json.loads(line[5:])


def _collect(api, reply):
    """返回正文和用量。没有收到正常结束标记的回答不当作完整结果。"""
    text, usage, done = [], {}, False
    for event in _events(reply):
        if not isinstance(event, dict):
            continue
        kind = event.get('type')
        if event.get('error') or kind in ('error', 'response.failed'):
            raise Failure('model_failed', '渠道中途返回错误')
        if api == 'responses':
            if kind == 'response.output_text.delta':
                text.append(event['delta'])
            elif kind in ('response.completed', 'response.incomplete'):
                usage = event['response'].get('usage') or {}
                done = kind == 'response.completed'
        elif api == 'chat':
            usage = event.get('usage') or usage
            for choice in event.get('choices') or []:
                text.append((choice.get('delta') or {}).get('content') or '')
                done = done or choice.get('finish_reason') == 'stop'
        else:
            if kind == 'message_start':
                usage = dict(event['message'].get('usage') or {})
            elif kind == 'content_block_delta' and event['delta'].get('type') == 'text_delta':
                text.append(event['delta']['text'])
            elif kind == 'message_delta':
                usage.update({k: v for k, v in (event.get('usage') or {}).items() if v})
                done = event['delta'].get('stop_reason') == 'end_turn'
    if not done:
        raise Failure('model_incomplete', '模型未完成输出，请提高 output_tokens 或缩小输入')
    pairs = dict(input_tokens=('input_tokens', 'prompt_tokens'), output_tokens=('output_tokens', 'completion_tokens'))
    return ''.join(text), {name: next((usage[k] for k in keys if type(usage.get(k)) is int), 0) for name, keys in pairs.items()}


class Api:
    def __init__(self, options):
        if options.get('provider') == 'codex':
            url, key = _codex_route(options)
        else:
            url, key = os.environ.get('XMEMORY_BASE_URL'), os.environ.get('XMEMORY_API_KEY')
        route = urlsplit(url or '')
        local = route.hostname in ('localhost', '127.0.0.1', '::1')
        if not route.hostname or route.username or route.query or not (
                route.scheme == 'https' or (local and route.scheme == 'http')):
            raise Failure('provider_options', '渠道地址需要 HTTPS 或本机回环 HTTP')
        if not isinstance(key, str) or not key.strip():
            raise Failure('provider_options', '没有找到该渠道的认证信息')
        self.api = options.get('api') or 'responses'
        self.model, self.effort = options.get('model'), options.get('effort')
        if self.api not in APIS or not isinstance(self.model, str) or not self.model.strip():
            raise Failure('provider_options', '请核对协议和模型，协议可选 responses、chat、messages')
        # 高强度推理也计入输出，上限过小会在写出正文前用完。
        self.limit = _positive(options, 'output_tokens', 65536)
        # 两次数据之间的最长间隔，不限制整个回答的时长。
        self.timeout = _positive(options, 'timeout', 120)
        self.url, self.key = url.rstrip('/'), key
        self.label = f'{self.model}/{self.effort or "default"}/{self.api}'

    def _body(self, system, user):
        if self.api == 'responses':
            body = dict(model=self.model, instructions=system, input=user, max_output_tokens=self.limit, store=False,
                        stream=True)
            if self.effort:
                body['reasoning'] = {'effort': self.effort}
            return '/responses', body
        if self.api == 'chat':
            body = dict(model=self.model, max_completion_tokens=self.limit, stream=True, stream_options=dict(include_usage=True),
                        messages=[dict(role='system', content=system), dict(role='user', content=user)])
            if self.effort:
                body['reasoning_effort'] = self.effort
            return '/chat/completions', body
        body = dict(model=self.model, system=system, max_tokens=self.limit, stream=True,
                    messages=[dict(role='user', content=user)])
        if self.effort:
            body['output_config'] = {'effort': self.effort}
        return '/messages', body

    def __call__(self, system, user):
        path, body = self._body(system, user)
        headers = {'Content-Type': 'application/json', 'User-Agent': 'xmemory', 'Authorization': 'Bearer ' + self.key}
        if self.api == 'messages':
            headers.update({'x-api-key': self.key, 'anthropic-version': '2023-06-01'})
        request = Request(self.url + path, json.dumps(body, ensure_ascii=False).encode('utf-8'), headers)
        try:
            with build_opener(_NoRedirect).open(request, timeout=self.timeout) as reply:
                return _collect(self.api, reply)
        except HTTPError as exc:
            # 错误正文可能带请求片段或账号信息，只保留状态码。
            raise Failure('model_failed', '渠道拒绝请求，请核对模型、协议和额度', http_status=exc.code) from None
        except (URLError, TimeoutError, ConnectionError, OSError):
            raise Failure('model_unreachable', '连接渠道失败或长时间没有数据，未自动重发') from None
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise Failure('model_response', '渠道返回的格式不符合所选协议') from None


class Agent:
    """调用客户端的非交互模式，使用该客户端自己的模型和登录状态。"""

    def __init__(self, options):
        name = options['agent']
        if name not in AGENTS:
            raise Failure('agent_options', '可用的执行端为 ' + '、'.join(sorted(AGENTS)))
        self.name, self.command = name, list(AGENTS[name])
        if shutil.which(self.command[0]) is None:
            raise Failure('agent_unavailable', '没有找到命令 ' + self.command[0])
        # [p1] 里的模型属于 API 渠道。客户端只在显式给出 agent_model 时改模型。
        if options.get('agent_model'):
            self.command += ['--model', options['agent_model']]
        self.timeout = _positive(options, 'timeout', 600)
        self.label = name + ' -p'

    def __call__(self, system, user):
        prompt = system + '\n\n' + user
        command = list(self.command)
        if self.name == 'agy':
            # agy 的 -p 从参数取提示词。过长时操作系统会拒绝，先给出明确提示。
            if len(prompt.encode('utf-8')) > 200_000:
                raise Failure('agent_input', '材料超过 agy 参数上限，请把 budget 调到 150000 以下')
            command += ['-p', prompt]
        with tempfile.TemporaryDirectory(prefix='xmem-agent-') as empty:
            try:
                proc = subprocess.run(command, cwd=empty, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      timeout=self.timeout,
                                      **({'stdin': subprocess.DEVNULL} if self.name == 'agy'
                                         else {'input': prompt.encode('utf-8')}))
            except subprocess.TimeoutExpired:
                raise Failure('agent_timeout', '客户端超时，未自动重发') from None
            except OSError:
                raise Failure('agent_unavailable', '无法启动客户端命令') from None
        if proc.returncode:
            raise Failure('agent_failed', '客户端执行失败', returncode=proc.returncode)
        return proc.stdout.decode('utf-8', 'replace'), {}


def connect(options):
    return Agent(options) if options.get('agent') else Api(options)


def answer(text):
    """取出唯一的 JSON 对象。允许外层代码块和前后说明，内容仍由调用方逐项校验。"""
    text = text.strip()
    fenced = re.fullmatch(r'```(?:json)?[ \t]*\n(.*)\n```', text, re.S)
    text = fenced.group(1) if fenced else text
    start = text.find('{')
    if start < 0:
        raise Failure('invalid_answer', '模型没有返回 JSON 对象')
    try:
        value, _ = json.JSONDecoder(strict=False).raw_decode(text[start:])
    except (ValueError, RecursionError):
        raise Failure('invalid_answer', '模型返回的 JSON 不完整') from None
    return value
