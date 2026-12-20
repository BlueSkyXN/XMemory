"""可选的供应商适配器。模拟 SDK，不使用开发机的配置和网络。"""
from __future__ import annotations

from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

TOOL = Path(__file__).resolve().parents[1] / 'tools/xmemory_openai.py'
spec = importlib.util.spec_from_file_location('xmemory_openai', TOOL)
provider = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provider)
TASK = dict(instruction='只选择编号', allowed_kinds={'user': ['intent']},
            answer_template={'basis': '1234', 'items': []}, messages=[dict(role='user', ref='m1', text='准备切换。')])


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(provider.logging, 'disable'))
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'CODEX_HOME': str(home)}, clear=True))
        self.config = home / 'config.toml'
        self.write()
        self.args = SimpleNamespace(api='responses', effort='high', model='exam-model', output_tokens=8192)
        self.client = MagicMock()
        self.answer = json.dumps(TASK['answer_template'])

    def write(self, keys='experimental_bearer_token="test-value"', url='https://example.invalid/v1'):
        self.config.write_text(f'model_provider="demo"\n[model_providers.demo]\nbase_url="{url}"\n{keys}\n',
                               encoding='utf-8')

    def test_only_the_configured_route_and_direct_or_environment_credentials(self):
        self.assertEqual(provider.provider(), ('https://example.invalid/v1', 'test-value'))
        self.write('env_key="FIXTURE_BEARER"', 'http://127.0.0.1:8000/v1')
        with self.assertRaises(ValueError):
            provider.provider()
        with patch.dict(os.environ, {'FIXTURE_BEARER': 'from-env'}):
            self.assertEqual(provider.provider(), ('http://127.0.0.1:8000/v1', 'from-env'))

    def test_no_credential_fallback_or_unsafe_custom_url(self):
        for url in ('http://example.invalid/v1', 'https://example.invalid/v1?u=test',
                    'https://user@example.invalid', 'example.invalid'):
            self.write(url=url)
            with self.assertRaises(ValueError):
                provider.provider()
        self.write('experimental_bearer_token="test-value"\nhttp_headers={Demo="a"}')
        with self.assertRaises(ValueError):
            provider.provider()
        self.write()
        self.config.write_text('profile="other"\n' + self.config.read_text(encoding='utf-8'), encoding='utf-8')
        with self.assertRaises(ValueError):
            provider.provider()
        self.config.write_text('model_provider="other"', encoding='utf-8')
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'unrelated'}), self.assertRaises(ValueError):
            provider.provider()

    def test_responses_one_request_no_store_no_tools(self):
        response = SimpleNamespace(status='completed', output_text=self.answer, model='exam-model',
                                   usage=SimpleNamespace(input_tokens=123, output_tokens=21))
        self.client.responses.create.return_value = response
        result = provider.invoke(self.client, TASK, self.args)
        self.assertEqual(result['answer'], self.answer)
        self.assertEqual(result['usage']['input_tokens'], 123)
        kwargs = self.client.responses.create.call_args.kwargs
        self.assertEqual(kwargs['max_output_tokens'], 8192)
        self.assertEqual(kwargs['reasoning'], {'effort': 'high'})
        self.assertEqual(kwargs['instructions'], TASK['instruction'])
        self.assertNotIn('text', kwargs)
        self.assertNotIn('tools', kwargs)
        self.assertFalse(kwargs['store'])
        self.assertEqual(json.loads(kwargs['input'])['messages'], TASK['messages'])
        self.client.responses.create.assert_called_once()
        self.client.chat.completions.create.assert_not_called()

    def test_optional_effort_and_independent_provider(self):
        self.args.effort = None
        self.client.responses.create.return_value = SimpleNamespace(status='completed', output_text=self.answer)
        provider.invoke(self.client, TASK, self.args)
        self.assertNotIn('reasoning', self.client.responses.create.call_args.kwargs)
        argv = ['adapter', '--check', '--model', 'example', '--provider', 'openai-compatible', '--api', 'chat']
        with patch.object(sys, 'argv', argv), patch.object(provider, 'provider', side_effect=AssertionError):
            self.assertEqual(provider.main(), 11)
            with patch.dict(os.environ, XMEMORY_API_KEY='fixture', XMEMORY_BASE_URL='https://example.invalid/v1'), \
                    patch.dict(sys.modules, {'openai': MagicMock()}), redirect_stdout(io.StringIO()) as result:
                self.assertEqual(provider.main(), 0)
                self.assertEqual(json.loads(result.getvalue())['requests'], 0)

    def test_chat_one_request_no_store_no_tools(self):
        self.args.api = 'chat'
        msg = SimpleNamespace(content=self.answer)
        response = SimpleNamespace(choices=[SimpleNamespace(finish_reason='stop', message=msg)], model='example',
                                   usage=SimpleNamespace(prompt_tokens=130, completion_tokens=26))
        self.client.chat.completions.create.return_value = response
        result = provider.invoke(self.client, TASK, self.args)
        self.assertEqual(result['usage']['output_tokens'], 26)
        self.assertFalse(result['usage']['model_matched'])
        kwargs = self.client.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs['max_completion_tokens'], 8192)
        self.assertEqual(kwargs['reasoning_effort'], 'high')
        self.assertEqual([m['role'] for m in kwargs['messages']], ['system', 'user'])
        self.assertNotIn('tools', kwargs)
        self.assertFalse(kwargs['store'])
        self.assertEqual(json.loads(kwargs['messages'][1]['content'])['messages'], TASK['messages'])
        self.client.responses.create.assert_not_called()
        self.client.chat.completions.create.assert_called_once()

    def test_incomplete_or_empty_replies_are_not_accepted(self):
        for status, text, error in [('incomplete', self.answer, provider.IncompleteResponse),
                                    ('completed', ' ', provider.EmptyResponse)]:
            self.client.responses.create.return_value = SimpleNamespace(status=status, output_text=text)
            with self.assertRaises(error):
                provider.invoke(self.client, TASK, self.args)
        self.args.api = 'chat'
        self.client.chat.completions.create.return_value = SimpleNamespace(choices=[SimpleNamespace(finish_reason='length')])
        with self.assertRaises(provider.IncompleteResponse):
            provider.invoke(self.client, TASK, self.args)

    def test_unfinished_response_exit_codes_do_not_expose_partial_text(self):
        argv = [str(TOOL), '--api', 'responses', '--model', 'exam-model', '--effort', 'high']
        for status, content, code in [('incomplete', 'test-value', 16), ('completed', '', 17)]:
            sdk = MagicMock()
            client = sdk.OpenAI.return_value.__enter__.return_value
            client.responses.create.return_value = SimpleNamespace(status=status, output_text=content)
            with patch.dict(sys.modules, {'openai': sdk}), patch.object(sys, 'argv', argv), patch.object(
                    sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(TASK).encode()))):
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(provider.main(), code)
                self.assertEqual(out.getvalue(), '')
                client.responses.create.assert_called_once()

    def test_output_budget_failure_reports_only_known_reason_and_counters(self):
        response = SimpleNamespace(status='incomplete', output_text='test-value',
                                   incomplete_details=SimpleNamespace(reason='max_output_tokens'),
                                   usage=SimpleNamespace(input_tokens=82, output_tokens=512,
                                         output_tokens_details=SimpleNamespace(reasoning_tokens=471)))
        self.client.responses.create.return_value = response
        with self.assertRaises(provider.IncompleteResponse) as caught:
            provider.invoke(self.client, TASK, self.args)
        self.assertEqual(caught.exception.reason, 'max_output_tokens')
        self.assertEqual(caught.exception.counts, dict(input_tokens=82, output_tokens=512, reasoning_tokens=471))
        self.assertNotIn('test-value', str(caught.exception))
        self.args.api = 'chat'
        response = SimpleNamespace(choices=[SimpleNamespace(finish_reason='test-value')],
                                   usage=SimpleNamespace(prompt_tokens=12, completion_tokens=37))
        self.client.chat.completions.create.return_value = response
        with self.assertRaises(provider.IncompleteResponse) as caught:
            provider.invoke(self.client, TASK, self.args)
        self.assertEqual(caught.exception.reason, 'unknown')
        self.assertEqual(caught.exception.counts, dict(input_tokens=12, output_tokens=37))

    def test_inconsistent_accounting_is_flagged_without_guessing_text_length(self):
        usage = SimpleNamespace(input_tokens=42, output_tokens=99,
                                output_tokens_details=SimpleNamespace(reasoning_tokens=100))
        counts = provider.token_counts(SimpleNamespace(usage=usage), 'responses')
        self.assertEqual(counts, dict(input_tokens=42, output_tokens=99, reasoning_tokens=100,
                                      counter_warning='reasoning_exceeds_output'))

    def test_adapter_never_prints_errors_or_configuration_values(self):
        sdk = MagicMock()
        argv = [str(TOOL), '--api', 'responses', '--model', 'exam-model', '--effort', 'high']
        with patch.dict(sys.modules, {'openai': sdk}), patch.object(sys, 'argv', argv + ['--check']):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(provider.main(), 0)
            self.assertNotIn('test-value', out.getvalue())
            self.assertEqual(json.loads(out.getvalue())['requests'], 0)
            sdk.OpenAI.assert_not_called()
        failure = RuntimeError('test-value')
        failure.status_code = 400
        sdk.OpenAI.side_effect = failure
        with patch.dict(sys.modules, {'openai': sdk}), patch.object(sys, 'argv', argv), patch.object(
                sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(TASK).encode()))):
            out = io.StringIO()
            with redirect_stdout(out), patch.object(provider.logging, 'disable'):
                self.assertEqual(provider.main(), 13)
            self.assertEqual(json.loads(out.getvalue()), {'http_status': 400})
            self.assertEqual(sdk.OpenAI.call_args.kwargs['max_retries'], 0)
            sdk.DefaultHttpxClient.assert_called_once_with(follow_redirects=False)
