import os
from pathlib import Path
import tempfile
import unittest

from core.course.input import course_directory, load_subtitles, read_srt, save_subtitles, source_identity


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


if __name__ == "__main__":
    unittest.main()
