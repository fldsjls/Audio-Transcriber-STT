import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from core.course import ai_runner


SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}


def json_lines(*events):
    return "\n".join(json.dumps(event, ensure_ascii=False) for event in events)


def model_entry(model="visual", modalities=("text", "image"), **overrides):
    return {"providerID": "demo", "id": model, "name": f"示例 {model}",
            "capabilities": {"input": list(modalities)}, **overrides}


class CourseAIRunnerTests(unittest.TestCase):
    def setUp(self):
        self.real_popen = subprocess.Popen
        self.processes = []

    def tearDown(self):
        self.assertTrue(all(process.poll() is not None for process in self.processes))

    def fake_cli(self, handler, callback):
        def start(argv, **kwargs):
            if argv[0] != sys.executable:
                return self.real_popen(argv, **kwargs)
            source = kwargs["stdin"]
            request = source.read().decode("utf-8")
            source.seek(0)
            status, stdout, stderr, delay = handler(argv[1:], request, Path(kwargs["cwd"]))
            script = (
                "import json, sys, time; sys.stdin.buffer.read(); "
                "status, stdout, stderr, delay = json.loads(sys.argv[1]); "
                "time.sleep(delay); sys.stdout.buffer.write(stdout.encode('utf-8')); "
                "sys.stderr.buffer.write(stderr.encode('utf-8')); sys.exit(status)"
            )
            result = json.dumps([status, stdout, stderr, delay])
            process = self.real_popen([sys.executable, "-c", script, result], **kwargs)
            self.processes.append(process)
            return process

        with patch.object(ai_runner, "_resolve", return_value=sys.executable), \
                patch.object(ai_runner.subprocess, "Popen", side_effect=start):
            return callback()

    def test_claude_sends_schema_images_and_style_on_structured_stdin(self):
        def handler(args, request, cwd):
            self.assertEqual(args[args.index("--input-format") + 1], "stream-json")
            self.assertEqual(args[args.index("--model") + 1], "sonnet")
            self.assertEqual(args[args.index("--tools") + 1], "")
            self.assertEqual(json.loads(args[args.index("--json-schema") + 1]), SCHEMA)
            mcp = cwd / args[args.index("--mcp-config") + 1]
            self.assertEqual(json.loads(mcp.read_text(encoding="utf-8")), {"mcpServers": {}})
            message = json.loads(request)["message"]
            self.assertEqual(message["role"], "user")
            sections = message["content"]
            self.assertIn("保持标题简短", sections[0]["text"])
            self.assertIn("截图中的操作", sections[0]["text"])
            self.assertEqual(sections[1]["source"]["media_type"], "image/png")
            self.assertEqual(base64.b64decode(sections[1]["source"]["data"]), b"image-bytes")
            return 0, json_lines(
                {"type": "assistant", "message": {"model": "claude-sonnet-observed"}},
                {"type": "result", "subtype": "success", "is_error": False,
                 "structured_output": {"text": "完成"}, "usage": {"input_tokens": 31, "output_tokens": 6}},
            ), "", 0

        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "中文 截图.png"
            image.write_bytes(b"image-bytes")
            result, usage = self.fake_cli(handler, lambda: ai_runner.run_course_ai(
                "截图中的操作", SCHEMA, [image], engine="claude", model="sonnet",
                skill={"instructions": "保持标题简短"},
            ))
        self.assertEqual(result, {"text": "完成"})
        self.assertEqual(usage, {"input_tokens": 31, "output_tokens": 6, "model": "claude-sonnet-observed"})

    def test_claude_rejects_unstructured_text_even_on_success(self):
        stdout = json_lines({"type": "result", "subtype": "success", "result": '{"text":"完成"}'})
        with self.assertRaisesRegex(RuntimeError, "结构化"):
            self.fake_cli(lambda *_: (0, stdout, "", 0), lambda: ai_runner.run_course_ai(
                "课件", SCHEMA, [], engine="claude",
            ))

    def test_claude_failure_keeps_cli_login_detail(self):
        stdout = json_lines({"type": "result", "is_error": True, "errors": ["Please run /login"]})
        with self.assertRaisesRegex(RuntimeError, "Please run /login"):
            self.fake_cli(lambda *_: (1, stdout, "", 0), lambda: ai_runner.run_course_ai(
                "课件", SCHEMA, [], engine="claude",
            ))

    def test_opencode_confirms_cli_default_then_sends_attachments_in_order(self):
        operations = []
        locations = []

        def handler(args, request, cwd):
            operations.append(args[1])
            locations.append(cwd)
            self.assertEqual(args[0], "--standalone")
            if args[1] == "api":
                self.assertEqual(args[2:], ["model.default"])
                return 0, json.dumps({"location": {}, "data": model_entry()}), "", 0
            self.assertEqual(args[args.index("--model") + 1], "demo/visual")
            self.assertEqual(args[args.index("--format") + 1], "json")
            self.assertEqual(args[args.index("--file") + 1], "image-1.png")
            self.assertEqual((cwd / "image-1.png").read_bytes(), b"first")
            self.assertEqual((cwd / "image-2.jpg").read_bytes(), b"second")
            agent = args[args.index("--agent") + 1]
            self.assertIn("effect: deny", (cwd / ".opencode" / "agents" / f"{agent}.md").read_text(encoding="utf-8"))
            self.assertEqual(json.loads((cwd / "opencode.json").read_text(encoding="utf-8")), {"share": "disabled"})
            self.assertIn("只返回一个", request)
            self.assertIn("附图依次为 F1 和 F2", request)
            prefix = {"type": "text", "timestamp": 1, "part": {"id": "p", "messageID": "m", "text": '{"text":"'}}
            final = {"type": "step_finish", "timestamp": 3, "part": {
                "id": "last", "tokens": {"input": 23, "output": 5, "reasoning": 1, "cache": {"read": 7}},
            }}
            return 0, json_lines(
                prefix, prefix,
                {"type": "text", "timestamp": 2, "part": {"id": "p", "messageID": "m", "text": '图文\u2028完成"}'}},
                final, final,
            ), "", 0

        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / "一.png", Path(directory) / "二.jpg"]
            for path, data in zip(paths, (b"first", b"second")):
                path.write_bytes(data)
            result, usage = self.fake_cli(handler, lambda: ai_runner.run_course_ai(
                "附图依次为 F1 和 F2", SCHEMA, paths, engine="opencode",
            ))
        self.assertEqual(operations, ["api", "run"])
        self.assertEqual(locations[0], locations[1])
        self.assertEqual(result, {"text": "图文\u2028完成"})
        self.assertEqual(usage, {"input_tokens": 23, "output_tokens": 5, "cached_input_tokens": 7,
                                 "reasoning_output_tokens": 1, "model": "demo/visual"})

    def test_opencode_rejects_unknown_and_text_only_models_before_sending_images(self):
        for data in (None, model_entry(modalities=("text",))):
            with self.subTest(data=data):
                def handler(args, request, _cwd):
                    self.assertEqual(args, ["--standalone", "api", "model.default"])
                    self.assertEqual(request, "")
                    return 0, json.dumps({"location": {}, "data": data}), "", 0

                with self.assertRaisesRegex(RuntimeError, "无法确认 OpenCode 模型支持图片"):
                    self.fake_cli(handler, lambda: ai_runner.run_course_ai(
                        "课件", SCHEMA, [Path("unsent.png")], engine="opencode",
                    ))

    def test_opencode_catalogue_filters_disabled_and_image_only_models(self):
        items = [model_entry(modalities=("text", "image/png")), model_entry("text", ("text",)),
                 model_entry("disabled", enabled=False), model_entry("image-only", ("image",))]

        def handler(args, _, _cwd):
            self.assertEqual(args, ["--standalone", "api", "model.list"])
            return 0, json.dumps({"location": {}, "data": items}), "", 0

        models = self.fake_cli(handler, ai_runner.list_opencode_models)
        self.assertEqual([(model.id, model.input_modalities) for model in models], [
            ("demo/visual", ("text", "image")), ("demo/text", ("text",)),
        ])

    def test_opencode_does_not_start_generation_for_an_oversize_attachment(self):
        def handler(args, _, _cwd):
            self.assertEqual(args, ["--standalone", "api", "model.list"])
            return 0, json.dumps({"location": {}, "data": [model_entry()]}), "", 0

        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "frame-99.png"
            with image.open("wb") as stream:
                stream.truncate(ai_runner.OPENCODE_IMAGE_LIMIT + 1)
            with self.assertRaisesRegex(ValueError, "frame-99.png.*10 MiB"):
                self.fake_cli(handler, lambda: ai_runner.run_course_ai(
                    "课件", SCHEMA, [image], engine="opencode", model="demo/visual#fast",
                ))

    def test_opencode_text_can_use_an_explicit_model_variant_without_catalogue(self):
        def handler(args, _, _cwd):
            self.assertEqual(args[1], "run")
            self.assertEqual(args[args.index("--model") + 1], "demo/text#fast")
            self.assertNotIn("--file", args)
            return 0, json_lines({"type": "text", "part": {"text": '```json\n{"text":"已完成"}\n```'}}), "", 0

        result, usage = self.fake_cli(handler, lambda: ai_runner.run_course_ai(
            "课件", SCHEMA, [], engine="opencode", model="demo/text#fast",
        ))
        self.assertEqual(result, {"text": "已完成"})
        self.assertEqual(usage, {"model": "demo/text#fast"})

    def test_opencode_event_error_cannot_be_mistaken_for_success(self):
        stdout = json_lines({"type": "text", "part": {"text": '{"text":"完成"}'}},
                            {"type": "error", "error": {"message": "Provider denied the request"}})
        with self.assertRaisesRegex(RuntimeError, "Provider denied"):
            self.fake_cli(lambda *_: (0, stdout, "", 0), lambda: ai_runner.run_course_ai(
                "课件", SCHEMA, [], engine="opencode",
            ))

    def test_cancelling_reaps_the_active_cli_process(self):
        for engine in ("claude", "opencode"):
            with self.subTest(engine=engine):
                count = len(self.processes)
                with self.assertRaises(InterruptedError):
                    self.fake_cli(lambda *_: (0, "", "", 10), lambda: ai_runner.run_course_ai(
                        "课件", SCHEMA, [], engine=engine, cancel_check=lambda: len(self.processes) > count,
                    ))
                self.assertIsNotNone(self.processes[-1].poll())

    def test_timeout_names_the_selected_cli(self):
        with self.assertRaisesRegex(TimeoutError, "OpenCode"):
            self.fake_cli(lambda *_: (0, "", "", 10), lambda: ai_runner.run_course_ai(
                "课件", SCHEMA, [], engine="opencode", timeout=0.1,
            ))

    def test_missing_cli_is_an_actionable_error(self):
        with patch.object(ai_runner, "_resolve", return_value=None), self.assertRaisesRegex(RuntimeError, "找不到 Claude CLI"):
            ai_runner.run_course_ai("课件", SCHEMA, [], engine="claude")

    def test_codex_selection_keeps_existing_transport(self):
        with patch.object(ai_runner, "run_codex", return_value=({"text": "完成"}, {})) as codex:
            result = ai_runner.run_course_ai("课件", SCHEMA, [Path("frame.png")], model="fixture-model", timeout=12)
        codex.assert_called_once_with("课件", SCHEMA, [Path("frame.png")], model="fixture-model",
                                      cancel_check=None, timeout=12, skill=None)
        self.assertEqual(result, ({"text": "完成"}, {}))


if __name__ == "__main__":
    unittest.main()
