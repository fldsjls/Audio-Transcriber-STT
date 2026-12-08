import queue
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app import TranscriberApp
from core.course import input as course_input
from core.course.timeline import load_cached_timeline, prepare_text_course


class CoursePreparationJobTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(TemporaryDirectory())
        root = Path(temporary)
        self.source = root / "课程.mp3"
        self.source.write_bytes(b"test audio")
        self.directory = course_input.course_directory(root, self.source)
        self.original = [{"start": 0.0, "end": 1.0, "text": "原来的字幕"}]
        self.replacement = [{"start": 0.0, "end": 1.0, "text": "新准备的字幕"}]
        self.timeline = prepare_text_course(self.source, self.original, self.directory)
        course_input.save_subtitles(self.directory, {"prior": "old stamp"}, self.original)
        self.previous = {name: (self.directory / name).read_bytes() for name in
                         ("timeline.json", "course-subtitles.json", "transcript.srt")}
        self.window = Mock()
        self.window.output_dir = self.directory
        self.callbacks = queue.Queue()
        self.app = SimpleNamespace(
            _course_window=self.window, _course_ref=("audio", str(self.source)), _course_metadata={},
            _course_history_ref=None, _course_assets=(), _course_job=None, _course_originals={},
            _course_timeline=self.timeline, _close_after_course=False, _pending_progress=None,
            busy=False, _chat_busy=False, out_dir=root,
            _network_settings=Mock(), model_var=Mock(), device_var=Mock(), lang_var=Mock(),
            btn_cancel=Mock(), btn_full=Mock(), _progress=Mock(), _apply_progress=Mock(),
            _set_stage=Mock(), _log=Mock(), _show_prepared_course=Mock(),
            _set_busy=lambda busy: setattr(self.app, "busy", busy),
            _ui=lambda callback, *args: self.callbacks.put((callback, args)),
            _check_note_assets=TranscriberApp._check_note_assets,
        )
        self.app.device_var.get.return_value = "自动"
        self.app.lang_var.get.return_value = "中文"
        for method in ("_prepare_course", "_start_course_job", "_show_course_progress", "_finish_course_job",
                       "_cancel", "_close_course"):
            setattr(self.app, method, MethodType(getattr(TranscriberApp, method), self.app))
        self.enterContext(patch("app.media_probe.probe_media", return_value={
            "kind": "Audio", "has_audio": True, "has_video": False, "duration": 1.0,
        }))
        self.embedded = self.enterContext(patch.object(course_input, "read_embedded_subtitles",
                                                       return_value=self.replacement))

    def _queued_finish(self):
        while True:
            callback, args = self.callbacks.get(timeout=3)
            if callback == self.app._finish_course_job:
                return lambda: callback(*args)
            callback(*args)

    def _assert_original_cache(self):
        for name, previous in self.previous.items():
            self.assertEqual((self.directory / name).read_bytes(), previous)
        self.assertEqual(list(self.directory.glob(".prepare-*")), [])

    def test_cancelling_after_worker_finishes_discards_queued_evidence_and_can_retry(self):
        self.app._prepare_course()
        finish = self._queued_finish()
        cancelled_job = self.app._course_job
        self.assertTrue(list(self.directory.glob(".prepare-*/timeline.json")))
        for name, previous in self.previous.items():
            self.assertEqual((self.directory / name).read_bytes(), previous)

        self.app._cancel()
        self.app._cancel()
        self.window.set_cancelling.assert_called_once()
        self.app._apply_progress.reset_mock()
        self.app._show_course_progress(cancelled_job, 1, "迟到的进度")
        self.app._apply_progress.assert_not_called()
        finish()
        self.assertFalse(self.app.busy)
        self.app._show_prepared_course.assert_not_called()
        self._assert_original_cache()

        self.app._prepare_course()
        self.assertIsNot(cancelled_job, self.app._course_job)
        self._queued_finish()()
        self.app._show_prepared_course.assert_called_once()
        self.assertEqual(load_cached_timeline(self.source, self.directory)["segments"][0]["text"],
                         self.replacement[0]["text"])
        self.assertEqual(course_input.load_subtitles(self.directory, course_input.source_identity(self.source)),
                         self.replacement)
        self.assertEqual(list(self.directory.glob(".prepare-*")), [])

    def test_closing_while_preparing_ignores_worker_completion(self):
        reading = threading.Event()
        released = threading.Event()

        def wait_for_close(*_args, cancel_check, **_kwargs):
            reading.set()
            if not released.wait(3):
                raise RuntimeError("Worker did not receive release signal")
            self.assertTrue(cancel_check())
            return self.replacement

        self.embedded.side_effect = wait_for_close
        self.app._prepare_course()
        try:
            self.assertTrue(reading.wait(3))
            self.app._close_course()
        finally:
            released.set()
        self._queued_finish()()
        self.window.destroy.assert_called_once()
        self.app._show_prepared_course.assert_not_called()
        self._assert_original_cache()

    def test_modified_media_cannot_publish_evidence(self):
        self.app._prepare_course()
        finish = self._queued_finish()
        self.source.write_bytes(b"replacement audio data")
        finish()
        self.window.set_error.assert_called_once()
        self.app._show_prepared_course.assert_not_called()
        self._assert_original_cache()

    def test_timeline_reuse_keeps_existing_preview_and_result_tabs(self):
        self.app.result = {"segments": self.replacement}
        self.app._result_source_ref = self.app._course_ref
        self.app._show_course_transcript = Mock()
        TranscriberApp._show_prepared_course(self.app, self.window, self.timeline.copy(), self.original,
                                            (), self.directory, {})
        self.window.set_timeline.assert_not_called()
        self.window.set_result.assert_not_called()
        self.app._show_course_transcript.assert_not_called()
