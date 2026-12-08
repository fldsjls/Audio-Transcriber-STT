import csv
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from PIL import Image

from core.course import codex_runner, notes
from core.course.presentation import style_preview_html
from core.summarizer import chunk_segments


def _lesson(ref):
    return {
        "notes": [{"title": "重点分解", "text": "老师建议按章节复习。", "evidence_ids": [ref]}],
        "keypoints": [{"text": "按章节复习", "evidence_ids": [ref]}],
        "questions": [{
            "question": "老师建议怎样复习？", "answer": "按章节复习。",
            "tags": ["备考"], "evidence_ids": [ref],
        }],
    }


def _style():
    return {
        "id": "course-style-exam", "title": "考点速记", "revision": "test-revision",
        "instructions": "优先归纳易混点和适用条件。",
        "skill_md": "---\nname: course-style-exam\ndescription: 归纳考试重点。\n---\n考点与例外。\n",
        "theme": {"layout": "compact", "accent": "#35628a", "font_size": 15,
                  "line_height": 1.5, "map_layout": "radial"},
    }


def _styled_lesson(ref):
    return {**_lesson(ref), "mindmap": [
        {"title": "复习策略", "points": ["按章节复盘", "核对适用条件"], "evidence_ids": [ref]},
    ]}


def _unit(ref, title="重点分解", text="老师建议按章节复习。"):
    return {"title": title, "text": text, "methods": ["举例", "经验分享"], "evidence_ids": [ref]}


def _diagram(ref, branch_count=1):
    return {"diagrams": [{
        "title": "复习策略", "evidence_ids": [ref],
        "branches": [{"title": f"复习步骤 {i}", "evidence_ids": [ref],
                      "points": [{"text": "核对适用条件", "evidence_ids": [ref]}] * 4}
                     for i in range(branch_count)],
    }]}


class LegacyChineseChunks(unittest.TestCase):
    def test_chinese_unspaced_transcript_is_bounded(self):
        segments = [{"start": n, "end": n + 1, "text": "参数" * 240} for n in range(90)]
        chunks = chunk_segments(segments, max_words=1300)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c["text"].replace(" ", "")) <= 1300 for c in chunks))
        self.assertEqual("".join(c["text"].replace(" ", "") for c in chunks), "参数" * (240 * 90))
        self.assertEqual((chunks[0]["start"], chunks[-1]["end"]), (0, 90))

    def test_large_cue_preserves_its_real_time_window(self):
        chunks = chunk_segments([{"start": 14.1, "end": 55.5, "text": "设备" * 20}], max_words=9)
        self.assertEqual(len(chunks), 5)
        self.assertTrue(all((c["start"], c["end"]) == (14.1, 55.5) for c in chunks))

    def test_legacy_words_keep_existing_grouping(self):
        segments = [{"start": i, "end": i + 1, "text": word}
                    for i, word in enumerate(["one two", "tres cuatro", "five"])]
        self.assertEqual(chunk_segments(segments, 3), [
            {"start": 0, "end": 1, "text": "one two"},
            {"start": 1, "end": 3, "text": "tres cuatro five"},
        ])


class CourseNotesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.output = self.root / "output"
        frames = self.output / "frames"
        frames.mkdir(parents=True)
        Image.new("RGB", (8, 8), color="white").save(frames / "f1.png")
        self.crop = self.root / "裁剪.png"
        Image.new("RGB", (4, 4), color="red").save(self.crop)
        self.timeline = {
            "source": str(self.root / "课程.mp4"), "title": "课程", "duration": 60,
            "segments": [{"id": "S0001", "start": 2.345, "end": 8, "text": "按章节复习。"}],
            "frames": [{
                "id": "F0001", "time": 12.345, "start": 12, "end": 14, "path": "frames/f1.png",
                "ocr": "预览中的未裁剪文字", "segment_ids": ["S0001"], "match": "weak",
            }],
        }

    def test_all_99_chosen_frames_are_sent_once_to_the_selected_engine(self):
        frame = self.timeline["frames"][0]
        self.timeline["frames"] = [
            {**frame, "id": f"F{index:04d}", "time": index, "start": index, "end": index + 0.5}
            for index in range(1, 100)
        ]
        selected = {item["id"]: None for item in self.timeline["frames"]}
        batches = []

        def fake(prompt, schema, images, *, engine, model, **kwargs):
            self.assertEqual((engine, model), ("claude", "sonnet"))
            evidence = prompt.split("\n证据资料\n", 1)[1]
            fields = schema["properties"]
            if "units" in fields:
                refs = re.search(r"(?m)^按顺序附图的证据 ID (.+)$", prompt)[1].split(", ")
                self.assertEqual(len(refs), len(images))
                self.assertLessEqual(len(images), 12)
                self.assertLessEqual(sum(path.stat().st_size for path in images), 12 * 1024 * 1024)
                batches.append(refs)
                result = {"units": [_unit(ref) for ref in refs]}
            elif "diagrams" in fields:
                self.assertFalse(images)
                result = _diagram("F0001")
            else:
                self.assertFalse(images)
                note = _lesson("F0001")["notes"][0]
                result = _lesson("F0001")
                result["notes"] = [{**note, "unit_id": unit, "evidence_ids": [ref]}
                                   for unit, ref in re.findall(r"(?m)^(U\d+) (F\d+) ", evidence)]
            return result, {"model": "claude-sonnet-test", "input_tokens": 2}

        with patch.object(notes, "run_course_ai", side_effect=fake), patch.object(notes, "run_codex") as codex:
            result = notes.generate_course_notes(self.timeline, self.output, selected, style=_style(),
                                                engine="claude", model="sonnet")
        codex.assert_not_called()
        self.assertEqual([ref for batch in batches for ref in batch], list(selected))
        self.assertEqual([len(batch) for batch in batches], [12] * 8 + [3])
        self.assertEqual(result["image_count"], 99)
        self.assertEqual((result["engine"], result["model"], result["model_requested"]),
                         ("claude", "claude-sonnet-test", "sonnet"))
        self.assertEqual(notes.load_latest_course_result(self.output), result)

    def test_attachment_byte_budget_retains_images_at_the_batch_boundary(self):
        lines = []
        for index, size in enumerate((6 * 1024 * 1024, 6 * 1024 * 1024, 1), 1):
            path = self.root / f"image-{index}.png"
            with path.open("wb") as stream:
                stream.truncate(size)
            ref = f"F{index:04d}"
            lines.append(([ref], f"{ref} 00:01.000 附图 ", path))
        self.assertEqual(notes._batches(lines), [lines[:2], lines[2:]])

    def test_single_oversized_image_is_identified_before_any_ai_call(self):
        previous = self.output / "lesson_notes.md"
        previous.write_text("已有版本", encoding="utf-8")
        oversized = self.root / "oversized.png"
        for engine, limit in (("codex", 12), ("opencode", 10)):
            with self.subTest(engine=engine):
                with oversized.open("wb") as stream:
                    stream.truncate(limit * 1024 * 1024 + 1)
                with patch.object(notes, "_prepare_attachments", return_value=({"F0001": oversized}, {})), \
                        patch.object(notes, "run_codex") as codex, patch.object(notes, "run_course_ai") as other:
                    with self.assertRaisesRegex(ValueError, rf"F0001 00:12\.345.*{limit} MiB"):
                        notes.generate_course_notes(self.timeline, self.output, {"F0001": None}, engine=engine)
                codex.assert_not_called()
                other.assert_not_called()
        self.assertEqual(previous.read_text(encoding="utf-8"), "已有版本")
        self.assertFalse((self.output / "results").exists())

    def test_single_request_uses_crop_and_publishes_references(self):
        Image.new("RGBA", (4, 4), (255, 0, 0, 0)).save(self.crop)
        frame = self.timeline["frames"][0]
        frame["visual_group"] = "scene-one"
        self.timeline["frames"].append({**frame, "id": "F0002", "time": 24.345,
                                        "start": 24, "end": 26, "ocr": "同一画面的重复字段"})

        def fake(prompt, schema, images, **kwargs):
            self.assertNotIn("未裁剪", prompt)
            self.assertNotIn("重复字段", prompt)
            self.assertIn("证据 ID F0001", prompt)
            self.assertEqual(kwargs["model"], "gpt-6-sol")
            self.assertEqual(len(images), 1)
            with Image.open(images[0]) as image:
                self.assertEqual(image.size, (4, 4))
                self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
            return _lesson("F0001"), {"input_tokens": 120, "output_tokens": 42}

        with patch.object(notes, "run_codex", side_effect=fake) as runner:
            result = notes.generate_course_notes(
                self.timeline, self.output, {"F0001": str(self.crop)}, model="gpt-6-sol",
            )
        runner.assert_called_once()
        self.assertEqual(result["image_count"], 1)
        self.assertEqual(result["usage"]["input_tokens"], 120)
        self.assertIsNone(result["usage"]["cached_input_tokens"])
        metrics = json.loads((self.output / "lesson-metrics.json").read_text(encoding="utf-8"))
        self.assertEqual(metrics["image_count"], 1)
        self.assertEqual(metrics["usage"], result["usage"])
        self.assertIn("[00:12.345]", Path(result["paths"]["notes"]).read_text(encoding="utf-8"))
        relative = re.search(r"!\[.*?\]\((lesson-images/[^)]+)\)", result["notes"])[1]
        self.assertTrue((self.output / relative).is_file())
        with Path(result["paths"]["csv"]).open(encoding="utf-8", newline="") as file:
            self.assertEqual(next(file).strip(), "#separator:Comma")
            self.assertEqual(next(file).strip(), "#html:false")
            self.assertEqual(next(file).strip(), "#tags column:3")
            columns = next(file).strip().removeprefix("#columns:").split(",")
            row, = csv.DictReader(file, fieldnames=columns)
        self.assertEqual(row["question"], "老师建议怎样复习？")
        self.assertEqual(row["timestamp"], "00:12.345")
        self.assertEqual(row["source"], "课程.mp4")

    def test_text_only_network_note_keeps_source_url_without_attachments(self):
        url = "https://example.com/interview?p=2"
        self.timeline["source_ref"] = ["url", url]
        self.timeline["title"] = "访谈"
        self.timeline["frames"] = []
        with patch.object(notes, "run_codex", return_value=(_lesson("S0001"), {})) as runner:
            result = notes.generate_course_notes(self.timeline, self.output, {})
        prompt, _, images = runner.call_args.args
        self.assertIn("来源名称 访谈", prompt)
        self.assertEqual(images, [])
        self.assertEqual(result["image_count"], 0)
        self.assertIn(url, Path(result["paths"]["csv"]).read_text(encoding="utf-8"))

    def test_long_material_is_bounded_and_only_attaches_an_image_once(self):
        self.timeline["segments"] = [
            {"id": f"S{i:04d}", "start": i * 25, "end": i * 25 + 15, "text": "复习内容" * 3100}
            for i in range(4)
        ]
        batches = []

        def fake(prompt, schema, images, **_):
            evidence = prompt.split("\n证据资料\n", 1)[1]
            self.assertLessEqual(len(evidence), 20_000)
            ids = re.findall(r"(?m)^([FS]\d+) ", evidence)
            batches.append((ids, len(images), "claims" in schema["properties"]))
            if "claims" in schema["properties"]:
                return {"claims": [{"text": "本段重在章节复习。", "evidence_ids": ids}]}, {"input_tokens": 20}
            return _lesson(ids[0]), {"input_tokens": 5}

        with patch.object(notes, "run_codex", side_effect=fake):
            result = notes.generate_course_notes(self.timeline, self.output, {"F0001": None})
        self.assertEqual({ref for ids, _, is_map in batches if is_map for ref in ids},
                         {"S0000", "S0001", "S0002", "S0003", "F0001"})
        self.assertEqual(sum(count for _, count, _ in batches), 1)
        self.assertEqual(result["usage"]["calls"], len(batches))
        self.assertEqual(result["usage"]["input_tokens"], (len(batches) - 1) * 20 + 5)

    def test_unknown_reference_does_not_overwrite_existing_exports(self):
        previous = self.output / "lesson_notes.md"
        previous.write_text("旧笔记", encoding="utf-8")
        with patch.object(notes, "run_codex", return_value=(_lesson("S9999"), {})):
            with self.assertRaisesRegex(ValueError, "证据编号"):
                notes.generate_course_notes(self.timeline, self.output, {})
        self.assertEqual(previous.read_text(encoding="utf-8"), "旧笔记")
        self.assertFalse((self.output / "cards.csv").exists())

    def test_write_failure_restores_already_replaced_exports(self):
        previous = self.output / "lesson_notes.md"
        previous.write_text("旧笔记", encoding="utf-8")
        real_replace = Path.replace

        def replace(source, destination):
            if source.name == "lesson_questions.md":
                raise OSError("synthetic write failure")
            return real_replace(source, destination)

        with patch.object(notes, "run_codex", return_value=(_lesson("S0001"), {})), \
                patch.object(Path, "replace", replace):
            with self.assertRaisesRegex(OSError, "synthetic write failure"):
                notes.generate_course_notes(self.timeline, self.output, {})
        self.assertEqual(previous.read_text(encoding="utf-8"), "旧笔记")
        self.assertFalse((self.output / "lesson_keypoints.md").exists())

    def test_styled_publish_load_and_relayout_keep_portable_evidence(self):
        self.timeline["course_id"] = "demo"
        self.timeline["cache_key"] = "original-evidence"
        self.timeline["title"] = "课程 <证据>"
        self.timeline["frames"][0]["ocr"] = "样本中的敏感遮挡信息"
        style = _style()

        def fake(prompt, schema, images, **kwargs):
            self.assertNotIn("敏感遮挡信息", prompt)
            if "units" in schema["properties"]:
                self.assertEqual(len(images), 1)
                self.assertIsNone(kwargs.get("skill"))
                return {"units": [_unit("F0001")]}, {"input_tokens": 17}
            self.assertEqual(images, [])
            if "diagrams" in schema["properties"]:
                self.assertIsNone(kwargs.get("skill"))
                return _diagram("F0001"), {}
            self.assertEqual(kwargs["skill"], style)
            lesson = _lesson("F0001")
            lesson["notes"][0]["unit_id"] = "U00001"
            return lesson, {}

        with patch.object(notes, "run_codex", side_effect=fake) as run:
            result = notes.generate_course_notes(self.timeline, self.output, {"F0001": str(self.crop)},
                                                 style=style, layout="follow")
        self.assertEqual(run.call_count, 3)
        folder = Path(result["paths"]["html"]).parent
        self.assertEqual(folder.parent, self.output / "results")
        html = (folder / "lesson.html").read_text(encoding="utf-8")
        self.assertIn("课程 &lt;证据&gt;", html)
        self.assertIn('id="evidence-F0001"', html)
        self.assertIn('href="#evidence-F0001"', html)
        self.assertNotIn("敏感遮挡信息", html)
        svg = ElementTree.parse(result["paths"]["svg"]).getroot()
        self.assertTrue(svg.tag.endswith("}svg"))
        self.assertTrue(any(node.get("href") == "lesson.html#evidence-F0001" for node in svg.iter()))
        self.assertEqual(result["style_id"], "course-style-exam")
        self.assertEqual(result["resolved_layout"], "compact")
        self.assertEqual(result["diagram_type"], "tree")
        self.assertTrue(result["can_regenerate_diagram"])
        self.assertEqual(result["timeline_cache_key"], "original-evidence")
        snapshot = json.loads(Path(result["paths"]["snapshot"]).read_text(encoding="utf-8"))
        self.assertEqual(snapshot["version"], 2)
        self.assertEqual(snapshot["units"][0]["start"], 12.345)
        self.assertEqual(snapshot["units"][0]["methods"], ["举例", "经验分享"])
        asset = folder / snapshot["frame_paths"]["F0001"]
        self.assertTrue(asset.is_file())
        self.assertEqual(notes.load_latest_course_result(self.output, course_id="demo"), result)
        self.assertIsNone(notes.load_latest_course_result(self.output, course_id="other"))

        with patch.object(notes, "run_codex", side_effect=AssertionError("visual restyle used Codex")):
            changed = notes.restyle_course_notes(result, layout="print")
        new_folder = Path(changed["paths"]["html"]).parent
        self.assertNotEqual(new_folder, folder)
        self.assertTrue(folder.is_dir())
        self.assertEqual(changed["resolved_layout"], "print")
        self.assertEqual(changed["usage"]["calls"], 0)
        self.assertEqual(changed["notes"], result["notes"])
        self.assertEqual(changed["diagram_type"], result["diagram_type"])
        self.assertEqual(Path(changed["paths"]["snapshot"]).read_bytes(), Path(result["paths"]["snapshot"]).read_bytes())
        self.assertEqual((new_folder / "cards.csv").read_bytes(), (folder / "cards.csv").read_bytes())
        self.assertEqual((new_folder / asset.relative_to(folder)).read_bytes(), asset.read_bytes())
        self.assertEqual(notes.load_latest_course_result(self.output, course_id="demo"), changed)

    def test_long_course_applies_style_only_to_synthesis_and_caps_summary(self):
        self.timeline["segments"] = [
            {"id": f"S{i:04d}", "start": i * 25, "end": i * 25 + 15, "text": "复习内容" * 3100}
            for i in range(4)
        ]
        phases = []
        style = _style()
        extracted_refs = {}

        def fake(prompt, schema, images, **kwargs):
            evidence = prompt.split("\n证据资料\n", 1)[1]
            unit_refs = dict(re.findall(r"(?m)^(U\d+) ([FS]\d+) ", evidence))
            if "units" in schema["properties"]:
                phases.append(("extract", len(images), kwargs.get("skill")))
                ids = re.findall(r"(?m)^([FS]\d+) ", evidence)
                for ref in ids:
                    extracted_refs[ref] = len(extracted_refs)
                return {"units": [_unit(ref, f"阶段 {extracted_refs[ref]}") for ref in reversed(ids)]}, {}
            if "diagrams" in schema["properties"]:
                phases.append(("diagram", len(images), kwargs.get("skill")))
                ref = re.match(r"([FS]\d+) ", evidence)[1]
                return _diagram(ref, branch_count=8), {}
            phases.append(("write", len(images), kwargs.get("skill")))
            lesson = _lesson(next(iter(unit_refs.values())))
            lesson["notes"] = [
                {"unit_id": unit_id, "title": f"阶段 {extracted_refs[ref]}", "text": "讲师归纳适用条件。",
                 "evidence_ids": [ref]}
                for unit_id, ref in reversed(unit_refs.items())
            ]
            return lesson, {}

        with patch.object(notes, "run_codex", side_effect=fake):
            result = notes.generate_course_notes(self.timeline, self.output, {"F0001": None}, style=style)
        self.assertGreater(sum(phase == "extract" for phase, _, _ in phases), 1)
        self.assertTrue(all(skill == style if phase == "write" else skill is None for phase, _, skill in phases))
        self.assertEqual(sum(images for _, images, _ in phases), 1)
        snapshot = json.loads(Path(result["paths"]["snapshot"]).read_text(encoding="utf-8"))
        self.assertEqual([unit["start"] for unit in snapshot["units"]],
                         sorted(unit["start"] for unit in snapshot["units"]))
        self.assertEqual([unit["id"] for unit in snapshot["units"]],
                         [note["unit_id"] for note in snapshot["lesson"]["notes"]])
        self.assertEqual(len(snapshot["units"]), len(extracted_refs))
        branches = snapshot["diagram"]["branches"]
        self.assertEqual(len(branches), 6)
        self.assertTrue(all(len(branch["points"]) <= 3 for branch in branches))

    def test_regenerating_unsupported_chart_keeps_notes_and_uses_only_saved_units(self):
        def fake(prompt, schema, images, **kwargs):
            if "units" in schema["properties"]:
                return {"units": [_unit("S0001")]}, {}
            if "diagrams" in schema["properties"]:
                return _diagram("S0001"), {}
            lesson = _lesson("S0001")
            lesson["notes"][0]["unit_id"] = "U00001"
            return lesson, {}

        with patch.object(notes, "run_codex", side_effect=fake):
            result = notes.generate_course_notes(self.timeline, self.output, {}, style=_style())
        with patch.object(notes, "run_codex", return_value=({"diagrams": []}, {})) as run:
            changed = notes.regenerate_course_diagram(result, diagram_type="fishbone")
        run.assert_called_once()
        prompt, schema, images = run.call_args.args
        self.assertIn("S0001 00:02.345–00:08.000", prompt)
        self.assertNotIn("U00001", prompt)
        self.assertNotIn("预览中的未裁剪文字", prompt)
        self.assertIn("diagrams", schema["properties"])
        self.assertEqual(images, [])
        self.assertEqual(changed["diagram_type"], "fishbone")
        self.assertEqual(changed["diagram_status"], "insufficient")
        for key in ("notes", "keypoints", "questions", "csv"):
            self.assertEqual(Path(changed["paths"][key]).read_bytes(), Path(result["paths"][key]).read_bytes())
        self.assertIn(changed["diagram_reason"], Path(changed["paths"]["html"]).read_text(encoding="utf-8"))
        self.assertEqual(notes.load_latest_course_result(self.output), changed)

        def rewrite(prompt, schema, images, **kwargs):
            self.assertIn("U00001 S0001", prompt)
            self.assertEqual(images, [])
            self.assertIn("notes", schema["properties"])
            self.assertEqual(kwargs["skill"], _style())
            lesson = _lesson("S0001")
            lesson["notes"][0].update(unit_id="U00001", text="按章节复习可以帮助确定每一阶段的任务。")
            return lesson, {}

        with patch.object(notes, "run_codex", side_effect=rewrite) as run:
            rewritten = notes.regenerate_course_genre(changed, style=_style(), diagram_type="fishbone", layout="reading")
        run.assert_called_once()
        self.assertNotEqual(rewritten["notes"], changed["notes"])
        self.assertEqual(Path(rewritten["paths"]["svg"]).read_bytes(), Path(changed["paths"]["svg"]).read_bytes())

    def test_derivations_route_to_new_engine_and_keep_local_relayout_metadata(self):
        def original(prompt, schema, images, **kwargs):
            if "units" in schema["properties"]:
                return {"units": [_unit("S0001")]}, {}
            if "diagrams" in schema["properties"]:
                return _diagram("S0001"), {}
            lesson = _lesson("S0001")
            lesson["notes"][0]["unit_id"] = "U00001"
            return lesson, {}

        with patch.object(notes, "run_codex", side_effect=original):
            saved = notes.generate_course_notes(self.timeline, self.output, {}, model="formerly-selected", style=_style())
        with patch.object(notes, "run_course_ai", return_value=(_diagram("S0001"), {"model": "vendor/vision"})) as run:
            diagram = notes.regenerate_course_diagram(saved, diagram_type="fishbone", engine="opencode")
        self.assertEqual(run.call_args.args[2], [])
        self.assertEqual(run.call_args.kwargs["engine"], "opencode")
        self.assertIsNone(run.call_args.kwargs["model"])
        self.assertEqual((diagram["engine"], diagram["model"]), ("opencode", "vendor/vision"))

        lesson = _lesson("S0001")
        lesson["notes"][0]["unit_id"] = "U00001"
        with patch.object(notes, "run_course_ai", return_value=(lesson, {"model": "claude-test"})) as run:
            rewritten = notes.regenerate_course_genre(diagram, style=_style(), diagram_type="fishbone",
                                                      layout="reading", engine="claude", model="sonnet")
            changed = notes.restyle_course_notes(rewritten, layout="print")
        run.assert_called_once()
        self.assertEqual(run.call_args.args[2], [])
        self.assertEqual((run.call_args.kwargs["engine"], run.call_args.kwargs["model"]), ("claude", "sonnet"))
        self.assertEqual((changed["engine"], changed["model"], changed["model_requested"]),
                         ("claude", "claude-test", "sonnet"))
        self.assertEqual(changed["usage"]["calls"], 0)

    def test_direct_fishbone_cause_and_retry_reference_validation(self):
        unit = {**_unit("S0001"), "id": "U00001", "start": 2.345, "end": 8}
        bad, good = _diagram("U00001")["diagrams"], _diagram("S0001")["diagrams"]
        good[0]["branches"][0]["points"] = []
        responses = [({"diagrams": bad}, {"input_tokens": 10}), ({"diagrams": good}, {"input_tokens": 11})]
        with patch.object(notes, "run_codex", side_effect=responses) as run:
            diagram, reports = notes._assemble_diagram(
                [unit], {"S0001": 2.345}, "fishbone", "课程", None, lambda *_: None, None,
            )
        self.assertEqual(run.call_count, 2)
        self.assertEqual(notes._usage_summary(reports)["input_tokens"], 21)
        self.assertEqual(diagram["status"], "ready")
        self.assertEqual(diagram["branches"][0]["evidence_ids"], ["S0001"])

    def test_overlapping_subtitles_keep_the_later_end(self):
        segments = [
            {"id": "S0001", "start": 0, "end": 23, "text": "原课程定义"},
            {"id": "S0002", "start": 2, "end": 3, "text": "术语标注"},
        ]
        grouped, = notes._transcript_ranges(segments)
        self.assertEqual(grouped[:3], ("S0001", 0, 23))

    def test_historical_result_opens_and_restyles_without_an_active_skill(self):
        snapshot = {
            "version": 1, "title": "历史结果", "source": "课程.mp4", "style": notes._style_snapshot(_style()),
            "lesson": _styled_lesson("S0001"), "times": {"S0001": 2.345}, "excerpts": {},
            "frame_paths": {}, "attached": [],
        }
        results = self.output / "results"
        metrics = {"course_id": "demo", "image_count": 0, "usage": notes._usage_summary([])}
        result = notes._write_version(results, snapshot, metrics, {}, "follow", None)
        self.assertEqual(notes.load_latest_course_result(self.output, course_id="demo"), result)
        self.assertEqual(result["engine"], "codex")
        self.assertFalse(result["can_regenerate_diagram"])
        self.assertEqual(result["diagram_type"], "radial")
        styled = notes.restyle_course_notes(result, layout="print")
        self.assertEqual(styled["diagram_type"], "radial")
        self.assertEqual(styled["usage"]["calls"], 0)
        with self.assertRaisesRegex(ValueError, "历史结果"):
            notes.regenerate_course_diagram(result, diagram_type="tree")

    def test_bad_style_does_not_call_codex_or_publish(self):
        style = _style()
        style["theme"]["accent"] = "red; background:url(example)"
        with patch.object(notes, "run_codex") as run:
            with self.assertRaisesRegex(ValueError, "强调色"):
                notes.generate_course_notes(self.timeline, self.output, {}, style=style)
        run.assert_not_called()
        self.assertFalse((self.output / "results").exists())

    def test_preview_uses_sample_data_and_visual_override(self):
        source = style_preview_html(_style(), layout="print")
        self.assertIn("课程笔记版式预览", source)
        self.assertIn("width:760px", source)
        self.assertIn("<svg", source)


class CodexInvocation(unittest.TestCase):
    def test_reads_utf8_schema_response_and_jsonl_usage(self):
        fake_cli = """
import json
import pathlib
import sys
assert "read-only" in sys.argv
assert "--ephemeral" in sys.argv
names = sys.argv[sys.argv.index("--image") + 1].split(",")
assert names == ["image-1.png", "image-2.png"]
assert [pathlib.Path(name).read_bytes() for name in names] == [b"first", b"second"]
schema_path = pathlib.Path(sys.argv[sys.argv.index("--output-schema") + 1])
assert json.loads(schema_path.read_text(encoding="utf-8"))["type"] == "object"
assert "课程测试" in sys.stdin.buffer.read().decode("utf-8")
output_path = pathlib.Path(sys.argv[sys.argv.index("--output-last-message") + 1])
output_path.write_text('{"status":"课程已生成"}', encoding="utf-8")
print('{"type":"turn.completed","usage":{"input_tokens":9,"output_tokens":2}}')
"""
        real_popen = subprocess.Popen
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(codex_runner, "_resolve", return_value=sys.executable), \
                patch.object(codex_runner.subprocess, "Popen", side_effect=lambda args, **kwargs:
                             real_popen([args[0], "-c", fake_cli, *args[1:]], **kwargs)):
            first = Path(directory) / "带空格 的图 1.png"
            second = Path(directory) / "带标记%2.png"
            first.write_bytes(b"first")
            second.write_bytes(b"second")
            result, usage = codex_runner.run_codex("课程测试", {"type": "object"}, [first, second])
        self.assertEqual(result["status"], "课程已生成")
        self.assertEqual(usage, {"input_tokens": 9, "output_tokens": 2})

    def test_cancellation_after_process_launch_terminates_worker(self):
        real_popen = subprocess.Popen
        processes = []

        def start(args, **kwargs):
            if args[0] != sys.executable:
                return real_popen(args, **kwargs)
            process = real_popen([args[0], "-c", "import time; time.sleep(15)"], **kwargs)
            processes.append(process)
            return process

        with patch.object(codex_runner, "_resolve", return_value=sys.executable), \
                patch.object(codex_runner.subprocess, "Popen", side_effect=start):
            with self.assertRaises(InterruptedError):
                codex_runner.run_codex("test", {"type": "object"}, [], cancel_check=lambda: bool(processes))
        self.assertIsNotNone(processes[0].poll())

    def test_stages_the_selected_real_skill_and_invokes_its_name(self):
        fake_cli = """
import pathlib
import sys
root = pathlib.Path('.agents/skills/course-style-exam')
assert 'name: course-style-exam' in (root / 'SKILL.md').read_text(encoding='utf-8')
prompt = sys.stdin.buffer.read().decode('utf-8')
assert '$course-style-exam' in prompt
assert '优先归纳易混点和适用条件。' in prompt
assert '课程输入' in prompt
output = pathlib.Path(sys.argv[sys.argv.index('--output-last-message') + 1])
output.write_text('{"status":"ok"}', encoding='utf-8')
"""
        real_popen = subprocess.Popen
        with patch.object(codex_runner, "_resolve", return_value=sys.executable), \
                patch.object(codex_runner.subprocess, "Popen", side_effect=lambda args, **kwargs:
                             real_popen([args[0], "-c", fake_cli, *args[1:]], **kwargs)):
            response, _ = codex_runner.run_codex("课程输入", {"type": "object"}, [], skill=_style())
        self.assertEqual(response, {"status": "ok"})


if __name__ == "__main__":
    unittest.main()
