import os
from fractions import Fraction
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import av
from PIL import Image

from core.course.input import (course_directory, load_subtitles, read_embedded_subtitles, read_srt,
                               save_subtitles, source_identity)
from core.subtitles import read_embedded_transcript


class CourseSubtitleInputTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)
        self.srt = self.root / "中文.srt"

    def test_bom_multiline_and_overlapping_cues_round_trip(self):
        self.srt.write_text("1\n00:00:01,125 --> 00:00:03,000\n课程\n第一段\n\n"
                            "2\n00:00:02,800 --> 00:00:04,000\n第二段\n", encoding="utf-8-sig")
        cues = read_srt(self.srt, duration=4.0)
        self.assertEqual(cues[0], {"start": 1.125, "end": 3.0, "text": "课程\n第一段"})
        source = self.root / "课程.mp4"
        source.write_bytes(b"video identity")
        identity = source_identity(source)
        save_subtitles(self.root / "out", identity, cues)
        self.assertEqual(load_subtitles(self.root / "out", identity, duration=4), cues)
        self.assertEqual(read_srt(self.root / "out" / "transcript.srt"), cues)

    def test_wrong_duration_and_unordered_subtitles_are_rejected(self):
        self.srt.write_text("1\n00:00:07,000 --> 00:00:09,000\n一\n\n"
                            "2\n00:00:01,100 --> 00:00:02,000\n二\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "超出视频时长"):
            read_srt(self.srt, duration=8)
        with self.assertRaisesRegex(ValueError, "早于前一条"):
            read_srt(self.srt, duration=10)

    def test_cache_is_invalidated_when_source_changes(self):
        source = self.root / "课程.mp4"
        source.write_bytes(b"old source")
        identity = source_identity(source)
        cues = [{"start": 0.25, "end": 1.0, "text": "示例"}]
        directory = course_directory(self.root, source)
        save_subtitles(directory, identity, cues)
        stat = source.stat()
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        self.assertIsNone(load_subtitles(directory, source_identity(source)))

    def test_same_title_sources_have_different_output_directories(self):
        first = self.root / "one" / "课程.mp4"
        second = self.root / "two" / "课程.mp4"
        for source in (first, second):
            source.parent.mkdir()
            source.touch()
        self.assertNotEqual(course_directory(self.root, first), course_directory(self.root, second))


class EmbeddedSubtitleInputTests(unittest.TestCase):
    def make_mp4(self, tracks=()):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        path = Path(work.name) / "课程.mp4"
        with av.open(str(path), "w") as container:
            if tracks and not hasattr(container, "add_mux_stream"):
                self.skipTest("This PyAV release cannot mux pre-encoded MP4 subtitles.")
            video = container.add_stream("libx264", rate=2)
            video.width, video.height, video.pix_fmt = 32, 32, "yuv420p"
            streams = []
            for language, is_default, cues in tracks:
                stream = container.add_mux_stream("mov_text")
                stream.time_base = Fraction(1, 1000)
                stream.metadata["language"] = language
                stream.disposition = int(is_default)
                streams.append((stream, cues))

            for _ in range(6):
                container.mux(video.encode(av.VideoFrame.from_image(Image.new("RGB", (32, 32)))))
            container.mux(video.encode())
            for stream, cues in streams:
                for start, duration, text in cues:
                    encoded = text.encode("utf-8")
                    # MP4 timed text uses a 16-bit length followed by UTF-8 text.
                    packet = av.Packet(len(encoded).to_bytes(2, "big") + encoded)
                    packet.pts = packet.dts = start
                    packet.duration = duration
                    packet.time_base = Fraction(1, 1000)
                    packet.stream = stream
                    container.mux(packet)
        return path

    def test_preferred_chinese_track_keeps_time_and_multiline_text(self):
        video = self.make_mp4([
            ("eng", True, [(750, 875, "English")]),
            ("zho", False, [(750, 875, "消防\n联动"), (1800, 600, "第二条")]),
        ])
        self.assertEqual(read_embedded_subtitles(video, duration=3), [
            {"start": 0.75, "end": 1.625, "text": "消防\n联动"},
            {"start": 1.8, "end": 2.4, "text": "第二条"},
        ])

    def test_empty_preferred_track_falls_back_to_default(self):
        video = self.make_mp4([
            ("jpn", False, [(750, 875, "日本語")]),
            ("eng", True, [(750, 875, "English")]),
            ("zho", False, [(750, 875, " ")]),
        ])
        self.assertEqual(read_embedded_subtitles(video), [
            {"start": 0.75, "end": 1.625, "text": "English"},
        ])

    def test_video_without_a_subtitle_track_returns_none(self):
        self.assertIsNone(read_embedded_subtitles(self.make_mp4()))

    def test_ordinary_transcript_uses_default_or_requested_language(self):
        video = self.make_mp4([
            ("fra", False, [(750, 875, "Français")]),
            ("eng", True, [(750, 875, "English")]),
        ])
        self.assertEqual(read_embedded_transcript(video), {
            "segments": [{"start": 0.75, "end": 1.625, "text": "English"}],
            "text": "English", "language": "en", "duration": 3.0, "has_audio": False,
        })
        self.assertEqual(read_embedded_transcript(video, language="fr")["text"], "Français")
        self.assertIsNone(read_embedded_transcript(video, language="zh"))

    def test_ordinary_transcript_allows_an_unlabeled_track(self):
        video = self.make_mp4([
            ("eng", True, [(750, 875, "English")]),
            ("und", False, [(750, 875, "未标注语言")]),
        ])
        result = read_embedded_transcript(video, language="zh")
        self.assertEqual(result["text"], "未标注语言")
        self.assertIsNone(result["language"])

    def test_cancelling_during_subtitle_scan_stops_preparation(self):
        video = self.make_mp4([("zho", True, [(750, 875, "中文")])])
        with self.assertRaises(InterruptedError):
            read_embedded_subtitles(video, cancel_check=Mock(side_effect=[False, True]))


if __name__ == "__main__":
    unittest.main()
