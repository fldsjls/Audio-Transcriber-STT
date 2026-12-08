from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from core import transcription_jobs as jobs


class ProcessSourcesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.sources = []
        for name in ("第一节.mp4", "第二节.mp4", "第三节.mp4"):
            path = self.directory / name
            path.touch()
            self.sources.append(jobs.TranscriptionSource("Video", str(path)))
        self.settings = {
            "model": "large-v3", "device": "auto", "language": "zh", "out_lang": None,
            "engine": "codex", "detail": "detallado", "do_summary": False,
        }
        self.transcriber = Mock()
        self.transcriber.load.return_value = "cpu"
        self.transcriber.transcribe.side_effect = self._transcribe
        self.read_source = Mock()
        self.started = []
        self.outcomes = []
        self.segments = []
        self.devices = []
        self.progress = []
        self.cancelled = False

    def _transcribe(self, path, *, segment_cb, progress_cb, **_):
        text = Path(path).stem
        segment_cb(0, 1, text)
        progress_cb(1.0, "已转录")
        return {"text": text, "segments": [{"start": 0, "end": 1, "text": text}],
                "language": "zh", "duration": 1.0}

    def _run(self, sources=None, *, on_started=None):
        jobs.process_sources(
            self.sources if sources is None else sources, self.settings,
            transcriber=self.transcriber, out_dir=self.directory, read_source=self.read_source,
            progress_cb=lambda fraction, status: self.progress.append((fraction, status)),
            log_cb=Mock(), cancel_check=lambda: self.cancelled,
            on_started=on_started or self.started.append,
            on_outcome=lambda index, outcome: self.outcomes.append((index, outcome)),
            on_segment=lambda index, text: self.segments.append((index, text)),
            on_device=self.devices.append,
        )

    @staticmethod
    def _embedded(text="内嵌字幕", *, language="zh", has_audio=False):
        return {"text": text, "segments": [{"start": 0.5, "end": 1.75, "text": text}],
                "language": language, "duration": 2.0, "has_audio": has_audio}

    def test_subtitle_only_video_summarizes_without_loading_whisper(self):
        self.settings["do_summary"] = True
        embedded = self._embedded()
        with (patch.object(jobs, "read_embedded_transcript", return_value=embedded) as read,
              patch.object(jobs.summarizer, "summarize", return_value="课程摘要") as summarize):
            self._run(self.sources[:1])

        read.assert_called_once()
        self.assertEqual(read.call_args.args[0], self.sources[0].value)
        self.assertEqual(read.call_args.kwargs["language"], "zh")
        self.transcriber.load.assert_not_called()
        self.transcriber.transcribe.assert_not_called()
        self.assertEqual(summarize.call_args.args[0], embedded["segments"])
        outcome = self.outcomes[0][1]
        self.assertIsNone(outcome.error)
        self.assertEqual(outcome.result["segments"], embedded["segments"])
        self.assertEqual(outcome.original_segments, embedded["segments"])
        self.assertEqual(outcome.summary, "课程摘要")

    def test_mixed_queue_only_loads_whisper_when_first_needed(self):
        def start_next(index):
            if index <= 1:
                self.transcriber.load.assert_not_called()
            self.started.append(index)

        embedded = self._embedded()
        with patch.object(jobs, "read_embedded_transcript", side_effect=[embedded, None, None]):
            self._run(on_started=start_next)

        self.assertEqual(self.started, [0, 1, 2])
        self.transcriber.load.assert_called_once()
        self.assertEqual([entry.args[0] for entry in self.transcriber.transcribe.call_args_list],
                         [source.value for source in self.sources[1:]])
        self.assertEqual([outcome.result["text"] for _, outcome in self.outcomes],
                         ["内嵌字幕", "第二节", "第三节"])

    def test_existing_english_captions_need_neither_translation_backend(self):
        self.settings.update(language=None, out_lang="en")
        embedded = self._embedded("Existing captions", language="en")
        with (patch.object(jobs, "read_embedded_transcript", return_value=embedded),
              patch.object(jobs.summarizer, "engine_available", return_value=False),
              patch.object(jobs.translator, "translate_segments") as translate):
            self._run(self.sources[:1])

        self.transcriber.load.assert_not_called()
        self.transcriber.transcribe.assert_not_called()
        translate.assert_not_called()
        outcome = self.outcomes[0][1]
        self.assertIsNone(outcome.error)
        self.assertEqual(outcome.result["segments"], embedded["segments"])

    def test_translating_captions_keeps_their_times_and_course_original(self):
        self.settings["out_lang"] = "en"
        embedded = self._embedded()
        translated = [{**embedded["segments"][0], "text": "Embedded captions"}]
        with (patch.object(jobs, "read_embedded_transcript", return_value=embedded),
              patch.object(jobs.summarizer, "engine_available", return_value=True),
              patch.object(jobs.translator, "translate_segments", return_value=translated) as translate):
            self._run(self.sources[:1])

        self.transcriber.transcribe.assert_not_called()
        self.assertEqual(translate.call_args.args[:2], (embedded["segments"], "en"))
        outcome = self.outcomes[0][1]
        self.assertIsNone(outcome.error)
        self.assertEqual(outcome.result["segments"], translated)
        self.assertEqual(outcome.result["translated_to"], "en")
        self.assertEqual(outcome.original_segments, embedded["segments"])

    def test_english_translation_can_still_use_whisper_when_audio_exists(self):
        self.settings.update(model="large-v3-turbo", out_lang="en")
        embedded = self._embedded(has_audio=True)
        with (patch.object(jobs, "read_embedded_transcript", return_value=embedded),
              patch.object(jobs.summarizer, "engine_available", return_value=False),
              patch.object(jobs.translator, "translate_segments") as translate):
            self._run(self.sources[:1])

        self.transcriber.load.assert_called_once()
        self.assertEqual(self.transcriber.load.call_args.args[0], "large-v3")
        self.assertTrue(self.transcriber.transcribe.call_args.kwargs["translate"])
        translate.assert_not_called()
        outcome = self.outcomes[0][1]
        self.assertIsNone(outcome.error)
        self.assertEqual(outcome.result["translated_to"], "en")
        self.assertEqual(outcome.original_segments, embedded["segments"])

    def test_silent_video_keeps_original_subtitles_if_translation_is_unavailable(self):
        self.settings["out_lang"] = "en"
        embedded = self._embedded()
        with (patch.object(jobs, "read_embedded_transcript", return_value=embedded),
              patch.object(jobs.summarizer, "engine_available", return_value=False),
              patch.object(jobs.translator, "translate_segments", side_effect=RuntimeError("翻译工具不可用"))):
            self._run(self.sources[:1])

        self.transcriber.load.assert_not_called()
        self.transcriber.transcribe.assert_not_called()
        outcome = self.outcomes[0][1]
        self.assertIn("翻译", outcome.error)
        self.assertEqual(outcome.result["segments"], embedded["segments"])
        self.assertEqual(outcome.original_segments, embedded["segments"])

    def test_order_source_association_and_shared_model_and_settings(self):
        def start_next(index):
            self.started.append(index)
            self.settings["language"] = "es"

        self._run(on_started=start_next)
        self.assertEqual(self.started, [0, 1, 2])
        self.transcriber.load.assert_called_once()
        self.assertEqual([call.kwargs["language"] for call in self.transcriber.transcribe.call_args_list],
                         ["zh", "zh", "zh"])
        self.assertEqual([outcome.source_ref for _, outcome in self.outcomes],
                         [("video", source.value) for source in self.sources])
        self.assertEqual(self.segments, [(0, "第一节"), (1, "第二节"), (2, "第三节")])
        self.assertEqual(self.devices, ["cpu"])
        self.assertTrue(all(outcome.error is None for _, outcome in self.outcomes))
        self.assertEqual(self.progress[-1][0], 1.0)

    def test_file_failure_and_summary_failure_continue_separately(self):
        self.settings["do_summary"] = True

        def transcribe(path, **kwargs):
            if path == self.sources[0].value:
                raise OSError("音轨损坏")
            return self._transcribe(path, **kwargs)

        self.transcriber.transcribe.side_effect = transcribe
        with patch.object(jobs.summarizer, "summarize",
                          side_effect=[RuntimeError("摘要接口不可用"), "第三节摘要"]) as summarize:
            self._run()
        self.assertEqual(self.started, [0, 1, 2])
        self.assertEqual(summarize.call_count, 2)
        _, failed = self.outcomes[0]
        _, partial = self.outcomes[1]
        _, finished = self.outcomes[2]
        self.assertIsNone(failed.result)
        self.assertIn("音轨损坏", failed.error)
        self.assertEqual(partial.result["text"], "第二节")
        self.assertIn("摘要接口不可用", partial.error)
        self.assertEqual(finished.summary, "第三节摘要")

    def test_mixed_local_queue_uses_detected_track_types(self):
        sources = [jobs.TranscriptionSource("Local", source.value) for source in self.sources]
        caption = {"start": 0.0, "end": 1.0, "text": "内嵌原文"}

        def identify(path, **_):
            video = path == sources[1].value
            return {"kind": "Video" if video else "Audio", "has_video": video,
                    "has_audio": not video, "has_subtitle_tracks": video}

        embedded = {"segments": [caption], "text": caption["text"], "language": "zh",
                    "duration": 1.0, "has_audio": False}
        with patch.object(jobs.media_probe, "probe_media", side_effect=identify), \
                patch.object(jobs, "read_embedded_transcript", return_value=embedded) as read:
            self._run(sources)
        self.transcriber.load.assert_called_once()
        self.assertEqual(self.transcriber.transcribe.call_count, 2)
        self.assertEqual(read.call_args.args[0], sources[1].value)
        self.assertEqual([outcome.source_ref[0] for _, outcome in self.outcomes], ["audio", "video", "audio"])
        self.assertEqual(self.outcomes[1][1].original_segments, [caption])

    def test_cancel_during_summary_preserves_completed_transcripts(self):
        self.settings["do_summary"] = True

        def summarize(segments, **_):
            if segments[0]["text"] == "第一节":
                return "第一节摘要"
            self.cancelled = True
            raise RuntimeError("已取消")

        with patch.object(jobs.summarizer, "summarize", side_effect=summarize):
            self._run()
        self.assertEqual(self.started, [0, 1])
        _, earlier = self.outcomes[0]
        _, stopped = self.outcomes[1]
        self.assertEqual(earlier.summary, "第一节摘要")
        self.assertTrue(stopped.cancelled)
        self.assertIsNone(stopped.error)
        self.assertEqual(stopped.result["text"], "第二节")

    def test_cancel_during_transcription_does_not_publish_partial_result(self):
        def cancel(*args, **kwargs):
            result = self._transcribe(*args, **kwargs)
            self.cancelled = True
            return result

        self.transcriber.transcribe.side_effect = cancel
        self._run()
        self.assertEqual(self.started, [0])
        self.assertIsNone(self.outcomes[0][1].result)
        self.assertTrue(self.outcomes[0][1].cancelled)

    def test_translation_preserves_original_video_segments_for_course(self):
        self.settings["out_lang"] = "es"

        def translate(segments, _language, **_):
            return [{**segment, "text": "primera"} for segment in segments]

        with patch.object(jobs.translator, "translate_segments", side_effect=translate):
            self._run(self.sources[:1])
        outcome = self.outcomes[0][1]
        self.assertEqual(outcome.original_segments[0]["text"], "第一节")
        self.assertEqual(outcome.result["text"], "primera")
        self.assertEqual(outcome.result["translated_to"], "es")

    def test_url_source_resolves_metadata_and_native_english_translation(self):
        self.settings["out_lang"] = "en"
        url = "https://example.org/example"
        canonical = "https://example.org/canonical"
        cover = object()
        self.read_source.return_value = ({"title": "课程", "webpage_url": canonical}, cover, None)
        audio = self.sources[0].value
        with patch.object(jobs.downloader, "download_audio", return_value=audio) as download:
            self._run([jobs.TranscriptionSource("URL", url)])
        self.read_source.assert_called_once_with("URL", url)
        self.assertEqual(download.call_args.args[0], url)
        self.assertTrue(self.transcriber.transcribe.call_args.kwargs["translate"])
        outcome = self.outcomes[0][1]
        self.assertEqual(outcome.source_ref, ("url", canonical))
        self.assertIs(outcome.cover, cover)
        self.assertEqual(outcome.result["translated_to"], "en")
        self.assertIsNone(outcome.original_segments)

    def test_shared_model_failure_stops_without_attempting_remaining_files(self):
        self.transcriber.load.side_effect = RuntimeError("无法下载模型")
        self._run()
        self.assertEqual(self.started, [0])
        self.transcriber.transcribe.assert_not_called()
        self.assertIn("无法下载模型", self.outcomes[0][1].error)


if __name__ == "__main__":
    unittest.main()
