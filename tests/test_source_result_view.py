from pathlib import Path
from tempfile import TemporaryDirectory
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from app import SOURCE_LABELS, TAB_CHAT, TranscriberApp
from core.transcription_jobs import TranscriptionOutcome
from ui.preferences import load_fold_state


class SourceResultViewTests(unittest.TestCase):
    def setUp(self):
        self.preferences = Path(self.enterContext(TemporaryDirectory())) / "ui-state.json"
        self.enterContext(patch("ui.preferences._state_path", return_value=self.preferences))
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

    def _wait_for_queue(self):
        deadline = time.monotonic() + 3
        while self.app.busy and time.monotonic() < deadline:
            self.app.update()
            time.sleep(0.01)
        self.assertFalse(self.app.busy, "The simulated transcription queue did not finish")

    def test_clicking_a_source_card_preserves_its_displayed_history_result(self):
        app = self.app
        with TemporaryDirectory() as directory:
            first, second = (Path(directory) / name for name in ("first.mp4", "second.mp4"))
            first.touch()
            second.touch()
            app._set_mode("Local")
            with patch("app.filedialog.askopenfilenames", return_value=(str(first), str(second))), \
                    patch.object(app, "_probe_source"):
                app._browse_file()

            first_key, second_key = app._path_key(first), app._path_key(second)
            first_ref = ("video", str(first))
            segments = [{"start": 1.0, "end": 2.0, "text": "历史转录"}]
            saved = {"meta": {"title": "first", "source_ref": first_ref, "duration": 3},
                     "text": "历史转录", "segments": segments, "summary_md": "历史摘要"}
            with patch("app.history.load_job", return_value=saved):
                app._open_history("saved-job")
            app._chat = [("q", "当前问题"), ("a", "当前回答")]
            app._render_chat()
            app._select_result_tab(TAB_CHAT)
            visible = app.result

            self.assertIsNone(app._local_files[first_key].outcome)
            app._activate_source_row("Local", first_key)
            self.assertIs(app.result, visible)
            self.assertEqual(app.summary_md, "历史摘要")
            self.assertEqual(app._course_history_ref, first_ref)
            self.assertEqual(app.tabs.get(), TAB_CHAT)
            self.assertIn("当前回答", app.txt_chat.get("1.0", "end"))

            app._activate_source_row("Local", second_key)
            self.assertIsNone(app.result)
            self.assertIsNone(app._result_source_ref)
            self.assertIsNone(app._course_history_ref)

            second_result = {"segments": segments, "text": "另一个文件的转录"}
            second_ref = ("video", str(second))
            app._local_files[second_key].outcome = TranscriptionOutcome(
                second_result, None, {"title": "second"}, None, second_ref, segments,
            )
            app._activate_source_row("Local", second_key)
            self.assertIs(app.result, second_result)
            self.assertEqual(app._result_source_ref, second_ref)

    def test_clicking_source_preserves_contents_loaded_by_note_generator(self):
        app = self.app
        with TemporaryDirectory() as directory:
            video = Path(directory) / "lesson.mp4"
            video.touch()
            app._set_mode("Local")
            with patch("app.filedialog.askopenfilenames", return_value=(str(video),)), \
                    patch.object(app, "_probe_source"):
                app._browse_file()

            key = app._path_key(video)
            ref = ("video", str(video))
            timeline = {"source": str(video), "course_id": "lesson", "cache_key": "fixture", "duration": 3}
            segments = [{"start": 1.0, "end": 2.0, "text": "笔记证据转录"}]
            window = Mock()
            app._course_window, app._course_ref = window, ref
            app._show_prepared_course(window, timeline, segments, (), Path(directory), {})
            visible = app.result

            app._activate_source_row("Local", key)
            self.assertIs(app.result, visible)
            self.assertIs(app._course_window, window)
            window.destroy.assert_not_called()
            self.assertEqual(app._result_source_ref, ref)
            self.assertIn(segments[0]["text"], app.txt_transcript.get("1.0", "end"))

            app._close_course()
            app._activate_source_row("Local", key)
            self.assertIs(app.result, visible)

    def test_queue_includes_unselected_files_without_opening_their_results(self):
        app = self.app
        with TemporaryDirectory() as directory:
            paths = [str(Path(directory, filename)) for filename in ("first.mp4", "second.mp4")]
            for path in paths:
                Path(path).touch()
            keys = [app._path_key(path) for path in paths]
            app._set_mode("Local")

            def process(sources, _settings, *, on_started, on_outcome, **_kwargs):
                for index, source in enumerate(sources):
                    on_started(index)
                    text = f"结果 {Path(source.value).stem}"
                    segments = [{"start": 1.0, "end": 2.0, "text": text}]
                    outcome = TranscriptionOutcome(
                        {"segments": segments, "text": text}, None, source.meta, None,
                        ("video", source.value), None,
                    )
                    on_outcome(index, outcome)

            with patch("app.filedialog.askopenfilenames", return_value=tuple(paths)), \
                    patch.object(app, "_probe_source", side_effect=lambda _, source: setattr(
                        source, "meta", {"kind": "Video"})), patch.object(app, "_check_local_caches"), \
                    patch("app.process_sources", side_effect=process) as run, \
                    patch.object(app, "_save_to_history") as save:
                app._browse_file()
                self.assertEqual([app._source_rows[key][1].cget("border_width") for key in keys], [1, 1])
                self.assertEqual(app.btn_transcribe.cget("state"), "normal")
                self.assertEqual(app.btn_course.cget("state"), "disabled")

                app._start(do_summary=False)
                self._wait_for_queue()
                self.assertEqual([source.value for source in run.call_args.args[0]], paths)
                self.assertEqual(save.call_count, 2)
                self.assertIsNone(app.result)

                app._activate_source_row("Local", keys[0])
                self.assertEqual(app._local_entry.get(), paths[0])
                self.assertEqual([app._source_rows[key][1].cget("border_width") for key in keys], [2, 1])
                self.assertEqual(app.btn_course.cget("state"), "normal")
                self.assertEqual(app._result_source_ref, ("video", paths[0]))

                app._start(do_summary=True)
                self._wait_for_queue()
                self.assertEqual([source.value for source in run.call_args.args[0]], paths)
                self.assertEqual(save.call_count, 4)
                self.assertTrue(run.call_args.args[1]["do_summary"])
                self.assertIs(app.result, app._local_files[keys[0]].outcome.result)

                app._remove_source("Local", keys[0])
                self.assertEqual(app.btn_course.cget("state"), "disabled")
                self.assertEqual(app.btn_full.cget("state"), "normal")
                self.assertEqual(app._source_rows[keys[1]][1].cget("border_width"), 1)
                self.assertIsNone(app.result)
                app._activate_source_row("Local", keys[1])
                self.assertEqual(app._result_source_ref, ("video", paths[1]))

    def test_only_user_mode_changes_write_preferences(self):
        app = self.app
        self.assertEqual(app.mode, "URL")
        self.assertFalse(self.preferences.exists())
        app._url_entry.set("https://example.com/lesson")
        app.mode_seg.set(SOURCE_LABELS["Local"], from_button_callback=True)
        self.assertEqual(app.mode, "Local")
        self.assertEqual(load_fold_state().source_mode, "Local")
        app._set_mode("URL")
        self.assertEqual(app.input_entry.get(), "https://example.com/lesson")
        self.assertEqual(load_fold_state().source_mode, "Local")
        app._set_busy(True)
        self.assertEqual(app.input_entry.cget("state"), "readonly")
        self.assertEqual(app.input_entry.get(), "https://example.com/lesson")
        app._set_busy(False)
        self.assertEqual(app.input_entry.cget("state"), "normal")
