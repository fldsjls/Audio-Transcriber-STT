import subprocess
import unittest
from unittest.mock import patch

from core import summarizer, translator
from core.ai_selection import AISelection, model_arguments


class AISelectionTests(unittest.TestCase):
    def test_default_uses_codex_configuration(self):
        selected = AISelection()
        self.assertEqual(selected.engine, "codex")
        self.assertIn("CLI 配置", selected.label)
        self.assertEqual(model_arguments(selected.engine, selected.model), [])

    def test_text_cli_uses_provider_model_without_adding_default_override(self):
        completed = subprocess.CompletedProcess([], 0, stdout="中文答复", stderr="")
        with patch.object(summarizer, "_resolve", return_value="agent"), \
                patch.object(summarizer.subprocess, "run", return_value=completed) as run:
            for engine, model in (("codex", "gpt-test"), ("claude", "sonnet"),
                                  ("opencode", "example/visual#balanced")):
                with self.subTest(engine=engine):
                    self.assertEqual(summarizer.run_cli(engine, "任务", model=model), "中文答复")
                    argv = run.call_args.args[0]
                    self.assertEqual(argv[argv.index("--model") + 1], model)
                    summarizer.run_cli(engine, "任务")
                    self.assertNotIn("--model", run.call_args.args[0])

    def test_summary_and_cli_translation_keep_the_explicit_model(self):
        segments = [{"start": 0, "end": 1, "text": "外框"}]
        with patch.object(summarizer, "run_cli", return_value="摘要") as run:
            self.assertEqual(summarizer.summarize(segments, "codex", model="gpt-test"), "摘要")
        self.assertEqual(run.call_args.kwargs["model"], "gpt-test")
        with patch.object(translator, "run_cli", return_value="1|Outline") as run:
            translated = translator.translate_segments(segments, "en", "claude", model="sonnet")
        self.assertEqual(translated, [{"start": 0, "end": 1, "text": "Outline"}])
        self.assertEqual(run.call_args.kwargs["model"], "sonnet")

    def test_model_id_rejects_command_arguments_and_opencode_id_without_provider(self):
        for engine, value in (("codex", "x --help"), ("claude", "a&b"), ("opencode", "vision")):
            with self.subTest(engine=engine), self.assertRaisesRegex(ValueError, "模型 ID 格式无效"):
                model_arguments(engine, value)


if __name__ == "__main__":
    unittest.main()
