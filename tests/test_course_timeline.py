import json
import os
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import av
from PIL import Image, ImageDraw, ImageFont

from core import media_meta, video_index
from core.course.input import course_directory, network_course_directory, save_subtitles, source_identity
from core.course.timeline import (load_cached_timeline, prepare_course, prepare_text_course,
                                  publish_timeline_stage, search_evidence)
from core.video_frames import primary_video_stream


def _make_video(path, colors, fps=8):
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("libx264", rate=fps)
        stream.width, stream.height, stream.pix_fmt = 160, 96, "yuv420p"
        stream.codec_context.gop_size = len(colors) + 1
        stream.options = {"x264-params": "scenecut=0:bframes=0"}
        for color in colors:
            image = color if isinstance(color, Image.Image) else Image.new("RGB", (160, 96), color)
            frame = av.VideoFrame.from_image(image)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)


class SeekTests(unittest.TestCase):
    def test_precise_seek_uses_visible_frame_after_initial_keyframe(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "long-gop.mp4"
            _make_video(path, [(255, 0, 0)] * 16 + [(0, 255, 0)] * 16)
            preview = media_meta.frame_at(path, 2.64)
            actual, image = video_index.extract_frames(path, [2.64])[0]

        self.assertGreater(preview.getpixel((10, 10))[1], 200)
        self.assertGreater(image.getpixel((10, 10))[1], 200)
        self.assertAlmostEqual(actual, 2.625)

    def test_nonzero_pts_origin_vfr_keeps_the_visible_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "vfr.mp4"
            with av.open(str(path), mode="w") as container:
                stream = container.add_stream("libx264", rate=20)
                stream.width, stream.height, stream.pix_fmt = 160, 96, "yuv420p"
                stream.options = {"x264-params": "scenecut=0:bframes=0"}
                for pts, color in [(40, "red"), (44, "red"), (100, "green"), (108, "yellow"), (109, "blue")]:
                    frame = av.VideoFrame.from_image(Image.new("RGB", (160, 96), color))
                    frame.pts = pts
                    frame.time_base = Fraction(1, 20)
                    for packet in stream.encode(frame):
                        container.mux(packet)
                for packet in stream.encode(None):
                    container.mux(packet)
            actual, image = media_meta.frame_at_with_time(path, 3.42)

        self.assertAlmostEqual(actual, 3.4)
        self.assertGreater(image.getpixel((10, 10))[0], 200)
        self.assertGreater(image.getpixel((10, 10))[1], 200)


class TimelineTests(unittest.TestCase):
    def test_text_timeline_reopens_only_for_matching_network_audio_asset(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "cached-audio.m4a"
            media.touch()
            output = network_course_directory(root, "provider:episode-p2")
            stamp = {"provider": "provider:episode-p2", "audio_id": "main"}
            ref = ("url", "https://example.com/video?p=2")
            cues = [{"start": 4, "end": 9, "text": "访谈里提到的计划"}]
            timeline = prepare_text_course(media, cues, output, source_stamp=stamp, source_ref=ref, title="访谈")
            self.assertEqual(timeline, load_cached_timeline(media, output, source_stamp=stamp))
            self.assertEqual(timeline["source_ref"], list(ref))
            self.assertEqual(timeline["title"], "访谈")
            self.assertEqual(timeline["frames"], [])
            self.assertEqual(timeline["duration"], 9)
            hit = search_evidence(timeline, "计划")[0]
            self.assertEqual((hit["start"], hit["end"], hit["frame_id"]), (4, 9, None))
            self.assertIsNone(load_cached_timeline(media, output, source_stamp={**stamp, "audio_id": "dub"}))
            media.write_bytes(b"changed audio")
            self.assertIsNone(load_cached_timeline(media, output, source_stamp=stamp))

    def test_legacy_video_and_new_local_audio_have_compatible_source_paths(self):
        with tempfile.TemporaryDirectory() as tmp, patch("core.course.timeline._ocr_version", return_value=None):
            root = Path(tmp)
            video = root / "legacy.mp4"
            _make_video(video, ["blue"] * 4)
            output = course_directory(root, video)
            timeline = prepare_course(video, [], output)
            for key in ("asset_stamp", "media_kind", "source_ref"):
                del timeline[key]
            path = output / "timeline.json"
            path.write_text(json.dumps(timeline, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(timeline, load_cached_timeline(video, output))

            audio = root / "audio.ogg"
            audio.touch()
            text = prepare_text_course(audio, [{"start": 0, "end": 1, "text": "测试音频"}],
                                       course_directory(root, audio))
            self.assertEqual(text["media_kind"], "audio")

    def test_cover_art_is_not_a_video_track(self):
        cover = SimpleNamespace(disposition=0x0400)
        actual = SimpleNamespace(disposition=1)
        container = SimpleNamespace(streams=SimpleNamespace(video=[cover, actual]))
        self.assertIs(primary_video_stream(container), actual)
        container.streams.video = [cover]
        self.assertIsNone(primary_video_stream(container))

    def test_short_slide_survives_and_subtitles_are_searchable_without_ocr(self):
        with tempfile.TemporaryDirectory() as tmp, patch("core.course.timeline._ocr_version", return_value=None):
            video = Path(tmp) / "short-slide.mp4"
            output = Path(tmp) / "course"
            _make_video(video, [(20, 30, 40)] * 10 + [(230, 220, 170)] * 4 + [(20, 30, 40)] * 18)
            subtitles = [{"start": 1.2, "end": 1.9, "text": "这是消防联动流程。"}]
            timeline = prepare_course(video, subtitles, output)
            self.assertTrue(any(1.25 <= frame["time"] < 1.75 for frame in timeline["frames"]))
            self.assertEqual("unavailable", timeline["ocr_status"])
            hit = search_evidence(timeline, "消防联动")[0]
            self.assertEqual("subtitle", hit["kind"])
            self.assertEqual(1.2, hit["start"])
            self.assertEqual(timeline, load_cached_timeline(video, output))
            self.assertEqual(timeline, prepare_course(video, subtitles, output))

    def test_number_change_is_not_deduplicated(self):
        def slide(number):
            image = Image.new("RGB", (160, 96), "white")
            draw = ImageDraw.Draw(image)
            draw.text((20, 22), "Param", font=ImageFont.load_default(size=18), fill="black")
            draw.text((105, 56), str(number), font=ImageFont.load_default(size=18), fill="black")
            return image

        with tempfile.TemporaryDirectory() as tmp, patch("core.course.timeline._ocr_version", return_value=None):
            video = Path(tmp) / "number-change.mp4"
            output = Path(tmp) / "course"
            _make_video(video, [slide(3)] * 8 + [slide(8)] * 8)
            timeline = prepare_course(video, [], output)
            self.assertEqual(2, len({frame["path"] for frame in timeline["frames"]}))

    def test_ocr_weak_match_keeps_time_aligned_subtitle_and_search_evidence(self):
        recognize = lambda _image: SimpleNamespace(txts=("架空电缆技术参数 89",))
        with (tempfile.TemporaryDirectory() as tmp,
              patch("core.course.timeline._ocr_version", return_value="test"),
              patch("core.course.timeline._ocr_engine", return_value=recognize)):
            video = Path(tmp) / "weak-alignment.mp4"
            _make_video(video, ["white"] * 16)
            timeline = prepare_course(video, [{"start": 0.3, "end": 1.7, "text": "民用建筑材料验收"}],
                                      Path(tmp) / "course")

        frame = timeline["frames"][0]
        self.assertEqual("ready", timeline["ocr_status"])
        self.assertEqual("weak", frame["match"])
        self.assertEqual([timeline["segments"][0]["id"]], frame["segment_ids"])
        hit = search_evidence(timeline, "电缆技术参数")[0]
        self.assertEqual(frame["id"], hit["frame_id"])
        self.assertEqual("ocr", hit["kind"])

    def test_cancellation_preserves_previous_valid_cache(self):
        with tempfile.TemporaryDirectory() as tmp, patch("core.course.timeline._ocr_version", return_value=None):
            video = Path(tmp) / "cancel.mp4"
            output = Path(tmp) / "course"
            _make_video(video, ["red"] * 8 + ["green"] * 8)
            original = prepare_course(video, [{"start": 0, "end": 1, "text": "之前的字幕"}], output)
            cancelled = False

            def progress(fraction, _message):
                nonlocal cancelled
                if fraction >= 0.66:
                    cancelled = True

            with self.assertRaisesRegex(RuntimeError, "已取消"):
                prepare_course(video, [{"start": 0, "end": 1, "text": "改过的字幕"}], output,
                               progress_cb=progress, cancel_check=lambda: cancelled)
            self.assertEqual(original, load_cached_timeline(video, output))

    def test_staged_video_publish_restores_files_if_timeline_replace_fails(self):
        with tempfile.TemporaryDirectory() as tmp, patch("core.course.timeline._ocr_version", return_value=None):
            root = Path(tmp)
            video = root / "course.mp4"
            output = root / "course"
            stage = root / "staging"
            _make_video(video, ["red"] * 8 + ["green"] * 8)
            cues = [{"start": 0.0, "end": 1.0, "text": "原来的字幕"}]
            original = prepare_course(video, cues, output)
            save_subtitles(output, source_identity(video), cues)
            previous_files = {name: (output / name).read_bytes() for name in
                              ("timeline.json", "course-subtitles.json", "transcript.srt")}
            new_cues = [{**cues[0], "text": "新的字幕"}]
            prepared = prepare_course(video, new_cues, output, staging_dir=stage)
            save_subtitles(stage / "subtitles", source_identity(video), new_cues)
            self.assertTrue(all((stage / frame["path"]).is_file() for frame in prepared["frames"]))
            self.assertTrue(all(not (output / frame["path"]).exists() for frame in prepared["frames"]))
            self.assertEqual(load_cached_timeline(video, output), original)

            replace_file = os.replace

            def reject_timeline_replace(source, destination):
                if Path(destination).name == "timeline.json":
                    raise PermissionError("timeline is locked")
                replace_file(source, destination)

            with patch("core.course.timeline.os.replace", side_effect=reject_timeline_replace):
                with self.assertRaisesRegex(PermissionError, "timeline is locked"):
                    publish_timeline_stage(stage, output, subtitle_directory=output)

            for name, previous in previous_files.items():
                self.assertEqual((output / name).read_bytes(), previous)
            self.assertEqual(load_cached_timeline(video, output), original)
            self.assertTrue(all(not (output / frame["path"]).exists() for frame in prepared["frames"]))
