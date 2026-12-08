import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from core import history, local_cache
from core.course.input import course_directory, save_subtitles, source_identity
from core.course.timeline import TIMELINE_VERSION


_CUES = [{"start": 0.0, "end": 1.0, "text": "可用字幕"}]


class LocalCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / "output"
        history_root = self.root / "history"
        self.history_index = history_root / "index.json"
        history_paths = patch.multiple(history, _BASE=str(history_root), _INDEX=str(self.history_index))
        history_paths.start()
        self.addCleanup(history_paths.stop)

    def _media(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"original media")
        return path

    @staticmethod
    def _save_history(path, *, summary="已有摘要", stamp=True):
        meta = {"source": str(path), "source_ref": ["video", str(path)], "duration": 3.0}
        if stamp:
            meta["source_stamp"] = source_identity(path)
        return history.save_job(meta, _CUES, "可用字幕", summary)

    def _save_timeline(self, path, segments=()):
        directory = course_directory(self.output, path)
        directory.mkdir(parents=True, exist_ok=True)
        image = directory / "frame.jpg"
        Image.new("RGB", (8, 8), "white").save(image)
        timeline = {
            "version": TIMELINE_VERSION,
            "cache_key": "valid-cache",
            "source": str(path.resolve()),
            "source_stamp": source_identity(path),
            "source_ref": ["video", str(path)],
            "media_kind": "video",
            "duration": 3.0,
            "ocr_status": "unavailable",
            "segments": [{**segment, "id": f"S{index:05d}"} for index, segment in enumerate(segments, 1)],
            "frames": [{"path": image.name, "ocr_context": ""}],
            "chapters": [],
            "recommended_frame_ids": [],
        }
        (directory / "timeline.json").write_text(json.dumps(timeline), encoding="utf-8")
        return image

    def test_batch_reads_index_once_and_matches_full_fingerprint(self):
        first = self._media("first/car.mp4")
        second = self._media("second/car.mp4")
        missing = self.root / "missing.mp4"
        latest = self._save_history(first)
        self._save_history(second, stamp=False)

        with patch.object(history, "list_jobs", wraps=history.list_jobs) as read_index:
            found = local_cache.inspect_local_caches([first, second, first, missing], self.output)

        read_index.assert_called_once()
        self.assertEqual(found[str(first)].history_id, latest)
        self.assertEqual(found[str(second)], local_cache.LocalCache(source_identity(second)))
        self.assertNotIn(str(missing), found)

        first.write_bytes(b"replaced with a different size")
        updated = local_cache.load_local_cache_preview(first, self.output)
        self.assertEqual(updated.cache, local_cache.LocalCache(source_identity(first)))
        self.assertIsNone(updated.history_job)

        original = found[str(first)].source_stamp
        first.write_bytes(b"original media")
        os.utime(first, ns=(first.stat().st_atime_ns, original["mtime_ns"] + 2_000_000_000))
        self.assertEqual(first.stat().st_size, original["size"])
        self.assertIsNone(local_cache.load_local_cache_preview(first, self.output).cache.history_id)

    def test_reopens_latest_usable_history_after_corruption_and_deletion(self):
        source = self._media("lesson.mp4")
        other = self._media("other.mp4")
        self._save_timeline(source, _CUES)
        usable = self._save_history(source)
        conflicting = self._save_history(source)
        meta_path = Path(history.job_dir(conflicting)) / "meta.json"
        changed_metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        changed_metadata["source_ref"] = ["video", str(other)]
        meta_path.write_text(json.dumps(changed_metadata), encoding="utf-8")
        malformed = self._save_history(source)
        (Path(history.job_dir(malformed)) / "segments.json").write_text("{", encoding="utf-8")
        invalid_title = self._save_history(source)
        meta_path = Path(history.job_dir(invalid_title)) / "meta.json"
        changed_metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        changed_metadata["title"] = 42
        meta_path.write_text(json.dumps(changed_metadata), encoding="utf-8")
        (Path(history.job_dir(usable)) / "summary.md").write_bytes(b"\xff")
        index = json.loads(self.history_index.read_text(encoding="utf-8"))
        self.history_index.write_text(json.dumps([None, {"id": "../mismatch"}, *index]), encoding="utf-8")

        result = local_cache.load_local_cache_preview(source, self.output)
        self.assertEqual(result.cache.history_id, usable)
        self.assertTrue(result.cache.has_evidence)
        self.assertEqual(result.history_job["segments"], _CUES)
        self.assertIsNone(result.history_job["summary_md"])
        self.assertIsNone(result.note_segments)

        (Path(history.job_dir(usable)) / "segments.json").unlink()
        rechecked = local_cache.load_local_cache_preview(source, self.output)
        self.assertIsNone(rechecked.cache.history_id)
        self.assertEqual(rechecked.note_segments, _CUES)
        self.assertEqual(rechecked.note_kind, "video")
        self.assertEqual(rechecked.note_duration, 3.0)

    def test_picture_only_evidence_and_cached_subtitles_have_separate_indicators(self):
        source = self._media("lesson.mp4")
        image = self._save_timeline(source)
        pictured = local_cache.load_local_cache_preview(source, self.output)
        self.assertTrue(pictured.cache.has_evidence)
        self.assertFalse(pictured.cache.has_text)
        self.assertIsNone(pictured.note_segments)

        save_subtitles(image.parent, source_identity(source), _CUES)
        image.unlink()
        subtitle_only = local_cache.load_local_cache_preview(source, self.output)
        self.assertFalse(subtitle_only.cache.has_evidence)
        self.assertTrue(subtitle_only.cache.has_subtitles)
        self.assertTrue(subtitle_only.cache.has_text)
        self.assertEqual(subtitle_only.note_segments, _CUES)
        self.assertIsNone(subtitle_only.note_kind)

    def test_bad_index_does_not_hide_a_valid_note_timeline(self):
        source = self._media("lesson.mp4")
        self._save_history(source)
        self._save_timeline(source, _CUES)
        self.history_index.write_text("{}", encoding="utf-8")
        preview = local_cache.load_local_cache_preview(source, self.output)
        self.assertIsNone(preview.cache.history_id)
        self.assertEqual(preview.note_segments, _CUES)

    def test_ignores_source_changed_during_check_and_stops_if_cancelled(self):
        source = self._media("lesson.mp4")

        def change_source(*_args):
            source.write_bytes(b"media was changed during a cache probe")
            return None

        with patch.object(local_cache, "load_cached_timeline", side_effect=change_source):
            self.assertEqual(local_cache.inspect_local_caches([source], self.output), {})

        with self.assertRaises(InterruptedError):
            local_cache.inspect_local_caches([source], self.output, cancel_check=lambda: True)


if __name__ == "__main__":
    unittest.main()
