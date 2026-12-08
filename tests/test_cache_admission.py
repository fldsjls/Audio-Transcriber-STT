from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from app import TAB_SUMMARY, TAB_TRANSCRIPT, TranscriberApp
from core.course.input import source_identity
from core.local_cache import LocalCache, LocalCachePreview


class CacheAdmissionTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        with patch("ui.course_models.AIModelChooser.refresh"), patch.object(TranscriberApp, "_autopaste_url"):
            try:
                app = TranscriberApp()
            except tk.TclError as error:
                if "display" not in str(error).lower():
                    raise
                self.skipTest(f"Tk display unavailable: {error}")

        def close_window():
            for callback in app.tk.splitlist(app.tk.call("after", "info")):
                app.tk.call("after", "cancel", callback)
            app.destroy()

        self.addCleanup(close_window)
        self.app = app
        app.withdraw()
        app.out_dir = str(self.directory / "output")
        app._set_mode("Local")

    def _file(self, name):
        path = self.directory / name
        path.touch()
        return str(path)

    def _browse(self, *paths):
        with patch("app.filedialog.askopenfilenames", return_value=paths), patch.object(self.app, "_probe_source"):
            self.app._browse_file()

    def _wait_for(self, predicate, failure):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            self.app.update()
            if predicate():
                return
            time.sleep(0.01)
        self.fail(failure)

    def _source(self, path):
        return self.app._local_files[self.app._path_key(path)]

    def _detail(self, path):
        return self.app._source_rows[self.app._path_key(path)][1]._meta_text._full

    def _click(self, path):
        self.app._activate_source_row("Local", self.app._path_key(path))

    def _assert_video_source(self, path):
        kind, source = self.app._result_source_ref
        self.assertEqual(kind, "video")
        self.assertEqual(self.app._path_key(source), self.app._path_key(path))

    def test_multi_file_scan_marks_only_and_click_loads_history(self):
        first = self._file("first.mp4")
        second = self._file("second.mp4")
        first_cache = LocalCache(source_stamp=source_identity(first), history_id="saved-job",
                                 has_evidence=True, has_subtitles=False, has_text=True)
        second_cache = LocalCache(source_stamp=source_identity(second), history_id=None,
                                  has_evidence=False, has_subtitles=False, has_text=False)
        saved = {
            "meta": {"title": "first", "source_ref": ("video", first), "duration": 5},
            "segments": [{"start": 1.0, "end": 2.0, "text": "历史转录"}],
            "text": "历史转录",
            "summary_md": "历史摘要",
        }
        started, release = Event(), Event()

        def scan(paths, output_dir, *, cancel_check=None):
            started.set()
            release.wait(timeout=5)
            return {first: first_cache, second: second_cache}

        with patch("app.inspect_local_caches", side_effect=scan) as inspect, \
                patch("app.load_local_cache_preview",
                      return_value=LocalCachePreview(cache=first_cache, history_job=saved)) as preview:
            try:
                self._browse(first, second)
                self.assertTrue(started.wait(timeout=3))
                self.assertIn("正在检查缓存", self._detail(first))
            finally:
                release.set()
            self._wait_for(lambda: self._source(first).cache == first_cache and
                           self._source(second).cache == second_cache, "The file cards did not show cache availability.")
            inspect.assert_called_once()
            self.assertCountEqual([str(path) for path in inspect.call_args.args[0]], [first, second])
            preview.assert_not_called()
            self.assertIsNone(self.app.result)
            self.assertIn("有转录记录", self._detail(first))
            self.assertIn("有笔记证据", self._detail(first))
            self.assertIn("暂无可用缓存", self._detail(second))

            self._click(first)
            self._wait_for(lambda: self.app.result is not None, "Selecting the file did not load its saved transcript.")
            preview.assert_called_once()
            self._assert_video_source(first)
            self.assertEqual(self.app.result["segments"], saved["segments"])
            self.assertEqual(self.app.summary_md, saved["summary_md"])
            self.assertEqual(self.app.tabs.get(), TAB_SUMMARY)
            displayed = self.app.result
            self._click(first)
            preview.assert_called_once()
            self.assertIs(self.app.result, displayed)

    def test_click_loads_cached_subtitles_but_visual_only_evidence_has_no_text(self):
        subtitle = self._file("subtitle.mp4")
        visual = self._file("visual.mp4")
        subtitle_cache = LocalCache(source_stamp=source_identity(subtitle), history_id=None,
                                    has_evidence=False, has_subtitles=True, has_text=True)
        visual_cache = LocalCache(source_stamp=source_identity(visual), history_id=None,
                                  has_evidence=True, has_subtitles=False, has_text=False)
        segments = [{"start": 1.0, "end": 2.0, "text": "缓存字幕"}]
        previews = {
            subtitle: LocalCachePreview(cache=subtitle_cache, note_segments=segments),
            visual: LocalCachePreview(cache=visual_cache),
        }
        with patch("app.inspect_local_caches", return_value={subtitle: subtitle_cache, visual: visual_cache}), \
                patch("app.load_local_cache_preview",
                      side_effect=lambda path, *_args, **_kwargs: previews[str(path)]):
            self._browse(subtitle, visual)
            self._wait_for(lambda: self._source(subtitle).cache == subtitle_cache and
                           self._source(visual).cache == visual_cache, "The file cards did not show cache availability.")
            self.assertIn("有缓存字幕", self._detail(subtitle))
            self.assertIn("有笔记证据", self._detail(visual))

            self._click(subtitle)
            self._wait_for(lambda: self.app.result is not None, "Selecting the file did not open its cached subtitles.")
            self._assert_video_source(subtitle)
            self.assertEqual(self.app.result["segments"], segments)
            self.assertEqual(self.app.tabs.get(), TAB_TRANSCRIPT)

            self._click(visual)
            self._wait_for(lambda: self._source(visual).cache_request is None, "The visual-only cache request did not finish.")
            self.assertIsNone(self.app.result)
            self.assertIsNone(self.app._result_source_ref)

    def test_click_during_cache_check_opens_result_when_ready(self):
        path = self._file("pending.mp4")
        cached = LocalCache(source_stamp=source_identity(path), has_subtitles=True, has_text=True)
        segments = [{"start": 0.0, "end": 1.0, "text": "检查后打开的字幕"}]
        started, release = Event(), Event()

        def scan(_paths, _output_dir, *, cancel_check=None):
            started.set()
            release.wait(timeout=5)
            return {path: cached}

        with patch("app.inspect_local_caches", side_effect=scan), \
                patch("app.load_local_cache_preview",
                      return_value=LocalCachePreview(cache=cached, note_segments=segments)) as preview:
            try:
                self._browse(path)
                self.assertTrue(started.wait(timeout=3))
                self._click(path)
                self.assertIsNone(self.app.result)
                preview.assert_not_called()
            finally:
                release.set()
            self._wait_for(lambda: self.app.result is not None, "The clicked source did not open after cache check.")
            preview.assert_called_once()
            self._assert_video_source(path)
            self.assertEqual(self.app.result["segments"], segments)

    def test_browsing_an_existing_file_refreshes_its_cache_and_keeps_focus(self):
        path = self._file("refresh.mp4")
        initial = LocalCache(source_stamp=source_identity(path))
        updated = LocalCache(source_stamp=initial.source_stamp, has_evidence=True)
        with patch("app.inspect_local_caches", side_effect=({path: initial}, {path: updated})) as scan:
            self._browse(path)
            self._wait_for(lambda: self._source(path).cache == initial, "The first scan did not finish.")
            self._click(path)
            self._browse(path, path)
            self._wait_for(lambda: self._source(path).cache == updated, "The second scan did not finish.")
            self.assertEqual(list(self.app._local_files.values()), [self._source(path)])
            self.assertIs(self.app._sources["Local"], self._source(path))
            self.assertEqual(scan.call_args.args[0], [path])
            self.assertIsNone(self.app.result)

    def test_delayed_cache_preview_does_not_open_after_switching_to_url(self):
        path = self._file("cached.mp4")
        cached = LocalCache(source_stamp=source_identity(path), history_id=None,
                            has_evidence=False, has_subtitles=True, has_text=True)
        started, release = Event(), Event()

        def load_preview(path, output_dir, *, cancel_check=None):
            started.set()
            release.wait(timeout=5)
            return LocalCachePreview(cache=cached, note_kind="video", note_duration=5,
                                     note_segments=[{"start": 0.0, "end": 1.0, "text": "延迟字幕"}])

        with patch("app.inspect_local_caches", return_value={path: cached}), \
                patch("app.load_local_cache_preview", side_effect=load_preview):
            self._browse(path)
            self._wait_for(lambda: self._source(path).cache == cached, "The cached file was not identified.")
            try:
                self._click(path)
                self.assertTrue(started.wait(timeout=3))
                self.app._set_mode("URL")
            finally:
                release.set()
            self._wait_for(lambda: self._source(path).cache_request is None, "The delayed preview did not finish.")
            self.assertEqual(self.app.mode, "URL")
            self.assertIsNone(self.app.result)
            self.assertIsNone(self.app._result_source_ref)


if __name__ == "__main__":
    unittest.main()
