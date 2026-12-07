"""Exercise local rendering of supported course summary structures."""

from xml.etree import ElementTree
import unittest

from core.course.diagrams import DIAGRAM_TYPES
from core.course.presentation import render_lesson_html, render_mindmap


_SVG = {"s": "http://www.w3.org/2000/svg"}
_STYLE = {"title": "标准笔记", "theme": {"layout": "reading", "accent": "#36605a",
                                 "font_size": 18, "line_height": 1.8}}
_BRANCHES = [
    {"title": "核对术语", "evidence_ids": ["S2", "S1"], "points": [
        {"text": "按讲师的对照示例核对适用条件", "evidence_ids": ["F1"]},
    ]},
    {"title": "记录讲授的处理顺序", "evidence_ids": ["S3"], "points": ["核对处理结果"]},
]
_TIMES = {"S1": 13.25, "S2": 18, "S3": 87.5, "F1": 24}


def _parse(svg):
    return ElementTree.fromstring(svg)


class CourseDiagramsTests(unittest.TestCase):
    def test_all_types_follow_selection_and_keep_distinct_point_evidence(self):
        viewboxes = set()
        for diagram_type, label in DIAGRAM_TYPES.items():
            with self.subTest(diagram_type=diagram_type):
                svg = _parse(render_mindmap("课程", _BRANCHES, _STYLE, diagram_type=diagram_type,
                                           diagram_evidence_ids=["S1"], times=_TIMES))
                self.assertEqual(svg.get("class"), diagram_type)
                self.assertIn(label, svg.findtext("s:title", namespaces=_SVG))
                viewboxes.add(svg.get("viewBox"))
                links = {link.get("href") for link in svg.findall("s:a", _SVG)}
                self.assertEqual(links, {f"lesson.html#evidence-{ref}" for ref in _TIMES})
        self.assertGreaterEqual(len(viewboxes), 4)

    def test_timeline_links_each_displayed_time_to_that_reference(self):
        svg = _parse(render_mindmap("课程", _BRANCHES, _STYLE, diagram_type="timeline", times=_TIMES))
        self.assertEqual(len(svg.findall("s:circle", _SVG)), 2)
        for clock, ref in [("00:13.250", "S1"), ("01:27.500", "S3")]:
            link = next(node for node in svg.findall("s:a", _SVG) if clock in node.itertext())
            self.assertEqual(link.get("href"), f"lesson.html#evidence-{ref}")

    def test_flow_and_fishbone_show_direction(self):
        for diagram_type in ("flow", "fishbone"):
            with self.subTest(diagram_type=diagram_type):
                svg = _parse(render_mindmap("课程", _BRANCHES, _STYLE, diagram_type=diagram_type))
                arrows = [path for path in svg.findall("s:path", _SVG) if path.get("marker-end")]
                self.assertEqual(len(arrows), 1)
                x1, y1, x2, y2 = map(float, arrows[0].get("d").replace("M", "").replace("L", "").split())
                if diagram_type == "flow":
                    self.assertEqual(x1, x2)
                    self.assertLess(y1, y2)
                else:
                    self.assertEqual(y1, y2)
                    self.assertLess(x1, x2)

    def test_insufficient_diagram_keeps_type_and_reason(self):
        reason = "讲师只给出了结果。"
        svg = _parse(render_mindmap("课程", [], _STYLE, diagram_type="fishbone",
                                   diagram_status="insufficient", diagram_reason=reason))
        self.assertEqual(svg.get("class"), "fishbone")
        self.assertEqual(svg.get("data-diagram-status"), "insufficient")
        self.assertEqual(svg.findtext("s:desc", namespaces=_SVG), reason)
        self.assertFalse(svg.findall("s:path", _SVG))

    def test_explicit_layout_changes_appearance_without_affecting_links(self):
        def render(layout, style):
            return _parse(render_mindmap("课程", _BRANCHES, style, layout, diagram_type="tree"))

        reading, printing = render("reading", _STYLE), render("print", _STYLE)
        self.assertEqual(reading.get("viewBox"), printing.get("viewBox"))
        self.assertNotEqual(reading.get("font-size"), printing.get("font-size"))
        self.assertEqual([a.get("href") for a in reading.findall("s:a", _SVG)],
                         [a.get("href") for a in printing.findall("s:a", _SVG)])
        modified = {**_STYLE, "theme": {**_STYLE["theme"], "accent": "#88584c", "map_layout": "radial"}}
        self.assertEqual(ElementTree.tostring(reading), ElementTree.tostring(render("reading", modified)))

    def test_legacy_radial_snapshot_keeps_skill_palette_and_geometry(self):
        style = {**_STYLE, "theme": {**_STYLE["theme"], "map_layout": "radial"}}
        svg = _parse(render_mindmap("课程", _BRANCHES, style, "print"))
        self.assertEqual(svg.get("class"), "radial")
        self.assertEqual(svg.get("font-size"), "15")
        self.assertIsNone(svg.get("data-diagram-status"))
        self.assertEqual(svg.find("s:path", _SVG).get("stroke"), style["theme"]["accent"])

    def test_embedded_fishbone_links_outcome_and_detail_to_html_evidence(self):
        lesson = {"notes": [], "keypoints": [], "questions": [], "mindmap": _BRANCHES}
        source = render_lesson_html("课程", lesson, _TIMES, {}, _STYLE, diagram_type="fishbone",
                                    diagram_title="故障 & 原因", diagram_evidence_ids=["S1"])
        self.assertIn("摘要导图 · 鱼骨图", source)
        self.assertIn("故障 &amp; 原因", source)
        self.assertIn('href="#evidence-F1"', source)
        self.assertIn('id="evidence-F1"', source)
        self.assertIn('href="#evidence-S1"', source)


if __name__ == "__main__":
    unittest.main()
