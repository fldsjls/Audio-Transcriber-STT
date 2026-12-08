import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import history


class HistoryTests(unittest.TestCase):
    def test_saves_original_transcript_separately_and_loads_legacy_record(self):
        original = [{"start": 0, "end": 1, "text": "测试"}]
        translated = [{"start": 0, "end": 1, "text": "test"}]
        with tempfile.TemporaryDirectory() as tmp:
            index = str(Path(tmp) / "index.json")
            with patch.multiple(history, _BASE=tmp, _INDEX=index):
                legacy = history.save_job({"title": "既有记录"}, original, "测试")
                job = history.save_job({"title": "新记录"}, translated, "test", original_segments=original)
                self.assertIsNone(history.load_job(legacy)["original_segments"])
                saved = history.load_job(job)
                self.assertEqual(saved["segments"], translated)
                self.assertEqual(saved["original_segments"], original)
