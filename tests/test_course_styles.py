"""Exercise project Skill management without calling the hosted model."""

import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from core.course import styles


_PROJECT = Path(__file__).resolve().parents[1]
_STYLE_ID = styles.DEFAULT_STYLE_ID


def _proposal(**changes):
    return {"id": "course-style-annotated", "title": "来源注释笔记",
            "description": "适合按出处核对课程结论。",
            "instructions": "按课程顺序说明结论并保留证据引用。",
            "theme": {"layout": "compact", "accent": "#355e67", "font_size": 15,
                      "line_height": 1.6}, **changes}


class CourseStylesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.library = self.root / ".agents" / "skills"
        shutil.copytree(_PROJECT / ".agents" / "skills", self.library)

    def draft(self, mode, *, base_id=None, proposal=None):
        with patch.object(styles, "run_codex", return_value=(proposal or _proposal(), {})) as runner:
            result = styles.draft_style(self.root, "强调内容出处", mode=mode, base_id=base_id)
        self.assertIn("强调内容出处", runner.call_args.args[0])
        self.assertEqual(runner.call_args.args[2], [])
        return result

    def test_project_lists_real_builtins(self):
        library = styles.list_styles(self.root)
        self.assertEqual([item["title"] for item in library], ["标准笔记", "课堂讲义"])
        for style in library:
            self.assertIn(f"name: {style['id']}", style["skill_md"])
            self.assertIn("description:", style["skill_md"])
            self.assertNotIn("map_layout", style["theme"])
            self.assertEqual(style, styles.load_style(self.root, style["id"]))

    def test_archived_stock_skills_can_be_reactivated(self):
        for style_id in ("course-style-exam", "course-style-review"):
            with self.assertRaisesRegex(ValueError, "找不到"):
                styles.load_style(self.root, style_id)
            shutil.copytree(_PROJECT / ".agents" / "archived-skills" / style_id, self.library / style_id)
            original = styles.load_style(self.root, style_id)
            draft = self.draft("edit", base_id=style_id)
            self.assertEqual(draft["theme"]["map_layout"], original["theme"]["map_layout"])
            styles.save_style(self.root, draft)
            self.assertEqual(styles.restore_style(self.root, style_id), original)
        self.assertEqual([item["id"] for item in styles.list_styles(self.root)],
                         [_STYLE_ID, "course-style-lecture", "course-style-exam", "course-style-review"])

    def test_new_is_read_only_until_saved(self):
        draft = self.draft("new")
        folder = self.library / draft["id"]
        self.assertFalse(folder.exists())
        saved = styles.save_style(self.root, draft)
        self.assertEqual(saved["revision"], draft["revision"])
        self.assertEqual(saved["title"], "来源注释笔记")
        self.assertTrue((folder / "SKILL.md").is_file())
        self.assertEqual(styles.list_styles(self.root)[-1], saved)

    def test_draft_routes_to_selected_engine_and_rejects_invalid_schema(self):
        responses = [(_proposal(), {}), (_proposal(unexpected="text"), {})]
        with patch.object(styles, "run_course_ai", side_effect=responses) as runner, \
                patch.object(styles, "run_codex") as codex:
            draft = styles.draft_style(self.root, "强调内容出处", mode="new", engine="opencode", model="vendor/model")
            with self.assertRaisesRegex(ValueError, "可用的体裁风格草稿"):
                styles.draft_style(self.root, "强调内容出处", mode="new", engine="opencode", model="vendor/model")
        self.assertEqual(draft["title"], "来源注释笔记")
        self.assertEqual(runner.call_args.args[2], [])
        self.assertEqual(runner.call_args.kwargs, {"engine": "opencode", "model": "vendor/model", "cancel_check": None})
        codex.assert_not_called()
        self.assertFalse((self.library / draft["id"]).exists())

    def test_cancelled_authoring_never_publishes_a_skill(self):
        before = styles.list_styles(self.root)
        with patch.object(styles, "run_codex", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                styles.draft_style(self.root, "编写复习大纲", mode="new", cancel_check=lambda: True)
        self.assertEqual(styles.list_styles(self.root), before)
        self.assertFalse((self.root / "output" / ".course-style-history").exists())

    def test_copy_keeps_original_and_allocates_new_name(self):
        original = styles.load_style(self.root, _STYLE_ID)
        draft = self.draft("copy", base_id=_STYLE_ID, proposal=_proposal(id=_STYLE_ID))
        self.assertEqual(draft["id"], _STYLE_ID + "-2")
        styles.save_style(self.root, draft)
        self.assertEqual(styles.load_style(self.root, _STYLE_ID), original)

    def test_edit_and_restore_keep_original_id(self):
        original = styles.load_style(self.root, _STYLE_ID)
        draft = self.draft("edit", base_id=_STYLE_ID)
        self.assertEqual(draft["base_skill_md"], original["skill_md"])
        self.assertEqual(draft["id"], _STYLE_ID)
        saved = styles.save_style(self.root, draft)
        self.assertNotEqual(saved["revision"], original["revision"])
        self.assertEqual(styles.restore_style(self.root, _STYLE_ID), original)
        self.assertEqual(styles.restore_style(self.root, _STYLE_ID), saved)

    def test_invalid_palette_leaves_existing_style_usable(self):
        original = styles.load_style(self.root, _STYLE_ID)
        draft = self.draft("edit", base_id=_STYLE_ID)
        draft["theme"]["accent"] = "url(https://example.com)"
        with self.assertRaisesRegex(ValueError, "强调色"):
            styles.save_style(self.root, draft)
        self.assertEqual(styles.load_style(self.root, _STYLE_ID), original)

    def test_concurrent_edit_is_not_overwritten(self):
        draft = self.draft("edit", base_id=_STYLE_ID)
        source = self.library / _STYLE_ID / "SKILL.md"
        with source.open("a", encoding="utf-8") as handle:
            handle.write("\n人工调整了例题的位置。\n")
        with self.assertRaisesRegex(ValueError, "已有更新"):
            styles.save_style(self.root, draft)
        self.assertIn("人工调整", styles.load_style(self.root, _STYLE_ID)["instructions"])

    def test_failed_save_rolls_back_files_and_preserves_backup(self):
        first = self.draft("edit", base_id=_STYLE_ID)
        original = styles.load_style(self.root, _STYLE_ID)
        saved = styles.save_style(self.root, first)
        second = self.draft("edit", base_id=_STYLE_ID, proposal=_proposal(title="修改中的提案"))
        replace = styles._replace

        def refuse_backup(path, data):
            if path.parent.name == ".course-style-history":
                raise PermissionError("backup denied")
            replace(path, data)

        with patch.object(styles, "_replace", side_effect=refuse_backup):
            with self.assertRaises(PermissionError):
                styles.save_style(self.root, second)
        self.assertEqual(styles.load_style(self.root, _STYLE_ID), saved)
        self.assertEqual(styles.restore_style(self.root, _STYLE_ID), original)

    def test_invalid_packages_do_not_hide_valid_styles(self):
        folder = self.library / "course-style-invalid"
        folder.mkdir()
        (folder / "SKILL.md").write_text("broken", encoding="utf-8")
        (folder / "style.json").write_text(json.dumps(_proposal()["theme"]), encoding="utf-8")
        self.assertEqual(len(styles.list_styles(self.root)), 2)
        with self.assertRaises(ValueError):
            styles.load_style(self.root, "../course-style-standard")


if __name__ == "__main__":
    unittest.main()
