from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

import av
from PIL import Image

from core.media_probe import hard_subtitle_status, likely_caption_band, probe_media


class CaptionBandTests(unittest.TestCase):
    def test_identifies_changed_captions_in_three_aligned_frames(self):
        self.assertTrue(likely_caption_band([
            [(0.82, "第一条说明")], [(0.84, "第二条说明")], [], [(0.83, "第三条说明")],
        ]))

    def test_rejects_static_watermark_and_incidental_same_band_text(self):
        self.assertFalse(likely_caption_band([
            [(0.84, "来源水印")], [(0.84, "来源水印")], [(0.84, "来源水印")],
        ]))
        self.assertFalse(likely_caption_band([
            [(0.84, "来源水印")], [(0.84, "来源水印"), (0.85, "偶尔出现的文字")], [(0.84, "来源水印")],
        ]))

    def test_rejects_single_frame_and_text_jumping_between_bands(self):
        self.assertFalse(likely_caption_band([[], [(0.81, "第一条说明"), (0.82, "第二条说明")], []]))
        self.assertFalse(likely_caption_band([
            [(0.64, "第一条说明")], [(0.77, "第二条说明")], [(0.91, "第三条说明")],
        ]))


class MediaProbeTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def _make_video(self, *, embedded_text=None):
        path = self.directory / "picture.mp4"
        with av.open(str(path), mode="w") as container:
            video = container.add_stream("libx264", rate=4)
            video.width, video.height, video.pix_fmt = 48, 32, "yuv420p"
            if embedded_text:
                if not hasattr(container, "add_mux_stream"):
                    self.skipTest("This PyAV release cannot mux pre-encoded MP4 subtitles.")
                subtitles = container.add_mux_stream("mov_text")
                subtitles.time_base = Fraction(1, 1000)
            for _ in range(8):
                frame = av.VideoFrame.from_image(Image.new("RGB", (video.width, video.height)))
                for packet in video.encode(frame):
                    container.mux(packet)
            for packet in video.encode(None):
                container.mux(packet)
            if embedded_text:
                encoded = embedded_text.encode("utf-8")
                packet = av.Packet(len(encoded).to_bytes(2, "big") + encoded)
                packet.pts = packet.dts = 250
                packet.duration = 1000
                packet.time_base = Fraction(1, 1000)
                packet.stream = subtitles
                container.mux(packet)
        return path

    def test_decodes_wave_audio_without_video(self):
        path = self.directory / "speech.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            audio.writeframes(bytes(8000))
        self.assertEqual(probe_media(path), {
            "kind": "Audio", "duration": 0.5, "has_audio": True,
            "has_video": False, "has_subtitle_tracks": False, "embedded_subtitles": False,
        })

    def test_decodes_silent_video_without_subtitle_or_audio(self):
        self.assertEqual(probe_media(self._make_video()), {
            "kind": "Video", "duration": 2.0, "has_audio": False,
            "has_video": True, "has_subtitle_tracks": False, "embedded_subtitles": False,
        })

    def test_detects_a_readable_embedded_cue(self):
        path = self._make_video(embedded_text="第一条说明")
        self.assertTrue(probe_media(path)["embedded_subtitles"])
        track_only = probe_media(path, inspect_subtitles=False)
        self.assertTrue(track_only["has_subtitle_tracks"])
        self.assertFalse(track_only["embedded_subtitles"])

    def test_reports_missing_ocr_without_loading_a_model(self):
        path = self._make_video()
        with (patch("core.course.timeline._ocr_version", return_value=None),
              patch("core.course.timeline._ocr_engine") as open_engine):
            self.assertEqual(hard_subtitle_status(path, 2.0), "unavailable")
        open_engine.assert_not_called()

    def test_samples_and_reuses_at_most_six_frames_for_hard_subtitle_detection(self):
        path = self._make_video()
        box = [(12, 24), (36, 24), (36, 28), (12, 28)]
        captions = [SimpleNamespace(boxes=[box], txts=[f"第{i}条字幕"], scores=[0.95])
                    for i in range(6)]
        engine = Mock(side_effect=captions)
        with (patch("core.course.timeline._ocr_version", return_value="fixture"),
              patch("core.course.timeline._ocr_engine", return_value=engine)):
            self.assertEqual(hard_subtitle_status(path, 2.0), "hard")
            self.assertEqual(hard_subtitle_status(path, 2.0), "hard")
        self.assertEqual(engine.call_count, 6)

    def test_rejects_malformed_file_even_with_media_extension(self):
        path = self.directory / "bad.mp4"
        path.write_bytes(b"not a media container")
        with self.assertRaises((ValueError, av.error.FFmpegError)):
            probe_media(path)


if __name__ == "__main__":
    unittest.main()
