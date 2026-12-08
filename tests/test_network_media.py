from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import wave

import av
from PIL import Image

from core import downloader, network_media as network


def _video(format_id, height, *, width=1920, codec="avc1", audio="none", size=None, **extra):
    return {"format_id": format_id, "height": height, "width": width, "vcodec": codec,
            "acodec": audio, "filesize": size, **extra}


def _audio(format_id, *, size=None, **extra):
    return {"format_id": format_id, "vcodec": "none", "acodec": "aac", "filesize": size, **extra}


def _metadata(*formats, part=2):
    url = f"https://www.bilibili.com/video/BVtest?p={part}"
    return {"webpage_url": url, "raw": {"id": "BVtest", "extractor_key": "BiliBili", "formats": formats}}


class NetworkDownloadPlanTests(unittest.TestCase):
    def test_highest_below_cap_selects_preferred_codec_and_matches_audio_track(self):
        catalog = network.format_catalog(_metadata(
            _video("large", 1080, size=1000),
            _video("small-hevc", 480, codec="hev1", size=140),
            _video("landscape", 720, audio="aac", language="zh", size=330),
            _video("portrait", 1280, width=720, codec="hvc1", size=220),
            _audio("original", language="zh", language_preference=10, size=50),
            _audio("dubbed", language="ja", size=35),
        ))
        self.assertEqual(catalog.resolutions, (1080, 720, 480))
        tracks = {item.label: item.id for item in catalog.audio_tracks}
        plan = network.plan_download(catalog, network.DownloadSettings(codec="hevc", audio_track=tracks["ja"]))
        self.assertEqual((plan.video_id, plan.audio_id), ("portrait", "dubbed"))
        self.assertEqual((plan.resolution, plan.codec, plan.estimated_size), (720, "hevc", 255))
        self.assertEqual(plan.warnings, ())

    def test_combined_size_counted_once_and_missing_codec_falls_back_at_same_resolution(self):
        catalog = network.format_catalog(_metadata(
            _audio("audio", size=100), _video("split", 720, size=300),
            _video("combined", 720, audio="aac", size=315),
        ))
        plan = network.plan_download(catalog, network.DownloadSettings(codec="av1"))
        self.assertEqual((plan.video_id, plan.audio_id), ("combined", "combined"))
        self.assertEqual(plan.estimated_size, 315)
        self.assertTrue(plan.warnings)

    def test_audio_fallback_respects_video_cap_and_reports_unknown_size(self):
        catalog = network.format_catalog(_metadata(_video("large", 1080, audio="aac", size=1000), _audio("audio")))
        plan = network.plan_download(catalog, network.DownloadSettings())
        self.assertIsNone(plan.video_id)
        self.assertEqual(plan.audio_id, "audio")
        self.assertIsNone(plan.estimated_size)
        self.assertTrue(plan.warnings)

    def test_same_language_distinct_roles_are_grouped_separately_from_bitrates(self):
        catalog = network.format_catalog(_metadata(
            _audio("main1", language="en", language_preference=10, size=10),
            _audio("main2", language="en", language_preference=10, size=20),
            _audio("description", language="en", format_note="descriptive", size=10),
        ))
        self.assertEqual(len(catalog.audio_tracks), 2)
        default = network.plan_download(catalog, network.DownloadSettings(mode="audio"))
        self.assertEqual(default.audio_id, "main2")

    def test_bilibili_part_is_in_source_identity(self):
        first, second = _metadata(part=1), _metadata(part=2)
        self.assertNotEqual(network.network_source_key(first), network.network_source_key(second))
        self.assertEqual(network.network_source_key(second), network.network_source_key(
            {"extractor_key": "BiliBili", "id": "BVtest_p2"},
        ))

    def test_generic_urls_with_same_filename_do_not_share_source_identity(self):
        def info(folder):
            return {"extractor_key": "Generic", "id": "song", "webpage_url": f"https://example.com/{folder}/song.wav",
                    "format_id": "wav", "ext": "wav", "vcodec": "none"}

        first, second = network.format_catalog(info("first")), network.format_catalog(info("second"))
        self.assertNotEqual(first.source_key, second.source_key)
        plan = network.plan_download(first, network.DownloadSettings(mode="audio"))
        self.assertEqual(plan.audio_id, "wav")


class NetworkMediaTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.audio = self.root / "voice.wav"
        self.video = self.root / "picture.mp4"
        with wave.open(str(self.audio), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            audio.writeframes(bytes(1600))
        with av.open(str(self.video), "w") as video:
            stream = video.add_stream("libx264", rate=8)
            stream.width, stream.height, stream.pix_fmt = 160, 96, "yuv420p"
            frame = av.VideoFrame.from_image(Image.new("RGB", (160, 96), "black"))
            for packet in (*stream.encode(frame), *stream.encode(None)):
                video.mux(packet)
        self.output = self.root / "network"
        self.meta = _metadata(_audio("audio", size=100), _video("720", 720, size=300), _video("480", 480, size=200))
        self.url = self.meta["webpage_url"]

    def _download(self, _url, _source, rendition, staging, _progress, _cancel):
        fixture = self.audio if rendition == "audio" else self.video
        downloaded = staging / f"media{fixture.suffix}"
        shutil.copyfile(fixture, downloaded)
        return downloaded

    def test_split_tracks_validated_and_audio_reused_when_picture_quality_changes(self):
        with patch.object(network, "_download_rendition", side_effect=self._download) as download:
            first = network.prepare_network_media(self.url, self.meta, network.DownloadSettings(), self.output)
            second = network.prepare_network_media(self.url, self.meta, network.DownloadSettings(max_resolution=480), self.output)
        self.assertEqual([call.args[2] for call in download.call_args_list], ["720", "audio", "480"])
        self.assertEqual((first.video_id, second.video_id), ("720", "480"))
        self.assertNotEqual(first.video_path, second.video_path)
        self.assertEqual(first.audio_path, second.audio_path)
        self.assertEqual((first.resolution, first.codec), (96, "h264"))

    def test_invalid_video_falls_back_to_audio_and_is_not_cached(self):
        def download(url, source, rendition, staging, progress, cancel):
            if rendition == "720":
                file = staging / "media.mp4"
                file.write_bytes(b"incomplete video")
                return file
            return self._download(url, source, rendition, staging, progress, cancel)

        with patch.object(network, "_download_rendition", side_effect=download):
            result = network.prepare_network_media(self.url, self.meta, network.DownloadSettings(), self.output)
        self.assertIsNone(result.video_path)
        self.assertTrue(result.warnings)
        self.assertTrue(result.audio_path.is_file())
        self.assertEqual(list(self.output.rglob("media.mp4")), [])

    def test_actual_resolution_over_cap_is_rejected_even_if_metadata_says_it_fits(self):
        metadata = _metadata(_audio("audio"), _video("incorrect-size", 48))
        with patch.object(network, "_download_rendition", side_effect=self._download):
            result = network.prepare_network_media(self.url, metadata, network.DownloadSettings(max_resolution=48),
                                                   self.output)
        self.assertIsNone(result.video_path)
        self.assertTrue(result.audio_path.is_file())
        self.assertEqual(list(self.output.rglob("media.mp4")), [])

    def test_cancellation_after_download_does_not_publish_unvalidated_staging(self):
        cancelled = False

        def download(*args):
            nonlocal cancelled
            result = self._download(*args)
            cancelled = True
            return result

        with patch.object(network, "_download_rendition", side_effect=download):
            with self.assertRaises(InterruptedError):
                network.prepare_network_media(self.url, self.meta, network.DownloadSettings(), self.output,
                                              cancel_check=lambda: cancelled)
        self.assertEqual(list(self.output.rglob("media.*")), [])

    def test_extractor_download_verifies_source_before_publishing_media(self):
        fixture = self.audio

        class FakeYoutubeDL:
            def __init__(self, options):
                self.options = options

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def extract_info(self, _url, *, download):
                assert self.options["noplaylist"] and download
                choices = [{"format_id": "video"}, {"format_id": "audio"}]
                assert list(self.options["format"]({"formats": choices})) == choices[1:]
                filename = self.options["outtmpl"].replace("%(ext)s", "wav")
                shutil.copyfile(fixture, filename)
                return {"extractor_key": "BiliBili", "id": "BVtest_p9", "filepath": filename}

        with patch.object(network.yt_dlp, "YoutubeDL", FakeYoutubeDL):
            with self.assertRaises(RuntimeError):
                network.prepare_network_media(self.url, self.meta, network.DownloadSettings(mode="audio"), self.output)
        self.assertEqual(list(self.output.rglob("media.*")), [])

    def test_ordinary_audio_download_reports_the_selected_format_for_its_file(self):
        filename = str(self.audio)

        class FakeYoutubeDL:
            def __init__(self, options):
                self.options = options

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def extract_info(self, _url, *, download):
                assert self.options["format"] == "bestaudio/best" and download
                self.options["progress_hooks"][0]({"status": "finished", "filename": filename})
                return {"format_id": "generic", "requested_downloads": [
                    {"filepath": filename + ".other", "format_id": "incorrect"},
                    {"filepath": filename, "format_id": "native-audio"},
                ]}

        seen = []
        with patch.object(downloader.yt_dlp, "YoutubeDL", FakeYoutubeDL):
            path = downloader.download_audio(self.url, self.output, on_format=seen.append)
        self.assertEqual(path, filename)
        self.assertEqual(seen, ["native-audio"])

    def test_ordinary_audio_source_matching_uses_distinct_templates_for_equal_titles(self):
        filename = str(self.audio)
        templates = []

        class FakeYoutubeDL:
            def __init__(self, options):
                templates.append(options["outtmpl"])
                self.options = options

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def extract_info(self, _url, *, download):
                self.options["progress_hooks"][0]({"status": "finished", "filename": filename})
                return {"format_id": "native-audio"}

        with patch.object(downloader.yt_dlp, "YoutubeDL", FakeYoutubeDL):
            for path in ("first/song.wav", "second/song.wav", "first/song.wav#t=10"):
                downloader.download_audio(f"https://example.com/{path}", self.output, on_format=lambda _: None)
            downloader.download_audio(self.url, self.output)
        self.assertNotEqual(templates[0], templates[1])
        self.assertEqual(templates[0], templates[2])
        self.assertIn("%(format_id)", templates[0])
        self.assertEqual(Path(templates[3]).name, "%(title).80s.%(ext)s")
