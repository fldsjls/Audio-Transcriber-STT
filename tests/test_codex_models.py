import subprocess
import sys
import unittest
from unittest.mock import patch

from core.course import codex_runner, notes


def _server(send):
    return """
import json
import sys
def send(message, result=None, error=None):
    reply = {'id': message['id']}
    reply.update({'result': result} if error is None else {'error': error})
    print(json.dumps(reply, ensure_ascii=False), flush=True)

for line in sys.stdin:
    message = json.loads(line)
    method = message['method']
    if method == 'initialize':
        send(message, {})
    elif method == 'initialized':
        assert 'id' not in message
""" + send


class CodexCatalogueTests(unittest.TestCase):
    def setUp(self):
        self._popen = subprocess.Popen
        self._processes = []

    def query(self, script, **options):
        def start(argv, **kwargs):
            if argv[0] != sys.executable:
                return self._popen(argv, **kwargs)
            self.assertEqual(argv[1:], ["app-server", "--listen", "stdio://"])
            if sys.platform == "win32":
                kwargs["env"] = {**codex_runner.os.environ, "PYTHONUTF8": "1"}
            process = self._popen([sys.executable, "-u", "-c", script], **kwargs)
            self._processes.append(process)
            return process

        with patch.object(codex_runner, "_resolve", return_value=sys.executable), \
                patch.object(codex_runner.subprocess, "Popen", side_effect=start):
            return codex_runner.list_codex_models(**options)

    def tearDown(self):
        self.assertTrue(all(process.poll() is not None for process in self._processes))

    def test_visible_models_include_reported_modalities_and_continue_pagination(self):
        result = self.query(_server("""
    elif method == 'account/read':
        assert message['params']['refreshToken'] is False
        send(message, {'requiresOpenaiAuth': True, 'account': {'type': 'chatgpt'}})
    elif method == 'model/list':
        params = message['params']
        assert params['includeHidden'] is False
        if params['cursor'] is None:
            send(message, {'data': [
                {'model': 'multimodal', 'displayName': '图文模型', 'inputModalities': ['text', 'image']},
                {'model': 'hidden', 'hidden': True},
                {'model': 'image-only', 'inputModalities': ['image']},
            ], 'nextCursor': 'page2'})
        else:
            assert params['cursor'] == 'page2'
            send(message, {'data': [
                {'model': 'multimodal'},
                {'model': 'text-only', 'inputModalities': ['text']},
                {'model': 'older-catalogue'},
            ], 'nextCursor': None})
    else:
        raise AssertionError(method)
"""))
        self.assertEqual(result, [
            codex_runner.CodexModel("multimodal", "图文模型", ("text", "image")),
            codex_runner.CodexModel("text-only", "text-only", ("text",)),
            codex_runner.CodexModel("older-catalogue", "older-catalogue", None),
        ])

    def test_unsigned_in_request_reports_login_before_listing(self):
        with self.assertRaisesRegex(RuntimeError, "尚未登录"):
            self.query(_server("""
    elif method == 'account/read':
        send(message, {'requiresOpenaiAuth': True, 'account': None})
    else:
        raise AssertionError(method)
"""))

    def test_catalogue_error_from_older_cli_can_be_reported(self):
        with self.assertRaisesRegex(RuntimeError, "不支持模型列表查询"):
            self.query(_server("""
    elif method == 'account/read' or method == 'model/list':
        send(message, error={'code': -32601, 'message': 'Method not found'})
    else:
        raise AssertionError(method)
"""))

    def test_timeout_reaps_server(self):
        with self.assertRaisesRegex(TimeoutError, "超时"):
            self.query(_server("""
    else:
        __import__('time').sleep(6)
"""), timeout=0.3)

    def test_cancel_reaps_server(self):
        with self.assertRaises(InterruptedError):
            self.query(_server("""
    else:
        __import__('time').sleep(6)
"""), cancel_check=lambda: bool(self._processes))

    def test_derived_model_distinguishes_using_config_from_inheriting(self):
        stored = {"model_requested": "last-run"}
        self.assertEqual(notes._derived_model(None, stored), "last-run")
        self.assertIsNone(notes._derived_model("", stored))
        self.assertEqual(notes._derived_model(" next-run ", stored), "next-run")


if __name__ == "__main__":
    unittest.main()
