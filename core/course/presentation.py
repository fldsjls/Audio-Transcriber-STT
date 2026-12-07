"""Local renderers for verified course notes and their summary map."""

from html import escape
import re
import unicodedata
from urllib.parse import quote

from .diagrams import DEFAULT_DIAGRAM_TYPE, diagram_label, insufficient_reason


_LAYOUTS = {
    "reading": (16, 1.7, 820, 24, "#315b77"),
    "compact": (14, 1.45, 940, 14, "#536378"),
    "print": (15, 1.55, 760, 18, "#46515c"),
}
_ACCENT = re.compile(r"#[0-9a-fA-F]{6}\Z")


def timestamp(seconds):
    minutes, millis = divmod(round(max(0, seconds) * 1000), 60_000)
    seconds, millis = divmod(millis, 1000)
    hours, minutes = divmod(minutes, 60)
    prefix = f"{hours:02d}:" if hours else ""
    return f"{prefix}{minutes:02d}:{seconds:02d}.{millis:03d}"


def resolve_theme(style, layout="follow", *, independent=False):
    theme = style["theme"]
    resolved = theme["layout"] if layout == "follow" else layout
    if resolved not in _LAYOUTS:
        raise ValueError("请选择有效的笔记版式。")
    accent = theme["accent"]
    if not isinstance(accent, str) or not _ACCENT.fullmatch(accent):
        raise ValueError("Skill 的强调色必须为十六进制颜色。")
    map_layout = theme.get("map_layout", DEFAULT_DIAGRAM_TYPE)
    if map_layout not in ("tree", "radial"):
        raise ValueError("Skill 的导图布局无效。")
    font_size, line_height, width, gap, preset_accent = _LAYOUTS[resolved]
    if layout == "follow":
        font_size, line_height = theme["font_size"], theme["line_height"]
    elif independent:
        accent = preset_accent
    if (type(font_size) not in (int, float) or not 10 <= font_size <= 24
            or type(line_height) not in (int, float) or not 1.2 <= line_height <= 2.2):
        raise ValueError("Skill 的字号或行距无效。")
    return {"layout": resolved, "accent": accent, "font_size": font_size,
            "line_height": line_height, "width": width, "gap": gap, "map_layout": map_layout}


def _anchor(ref):
    return f"evidence-{quote(ref, safe='')}"


def _split_label(label, width):
    """Wrap CJK and Latin labels to two lines of measured text."""
    lines = []
    current, length = "", 0
    for char in " ".join(label.split()):
        units = 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        if current and length + units > width:
            lines.append(current.rstrip())
            if len(lines) == 2:
                lines[-1] = lines[-1][:-1] + "…"
                return lines
            current, length = "", 0
        current += char
        length += units
    lines.append(current)
    return lines


def _node(x, y, width, label, *, href=None, root=False, leaf=False):
    height = 50 if leaf else 56
    left, top = x - width / 2, y - height / 2
    lines = _split_label(label, (width - 20) // 8)
    text = "".join(f'<tspan x="{x}" dy="{0 if i == 0 else 19}">{escape(line)}</tspan>'
                   for i, line in enumerate(lines))
    fill = "#eaf0f4" if root else "#ffffff"
    body = (f'<g><title>{escape(label)}</title><rect x="{left}" y="{top}" width="{width}" '
            f'height="{height}" rx="9" fill="{fill}" stroke="#9ba7b2"/>'
            f'<text x="{x}" y="{y + (5 if len(lines) == 1 else -4)}" text-anchor="middle" '
            f'fill="#233349" font-weight="{600 if not leaf else 400}">{text}</text></g>')
    return f'<a href="{href}">{body}</a>' if href else body


def _edge(start_x, start_y, end_x, end_y, color):
    mid = (start_x + end_x) / 2
    return (f'<path d="M {start_x} {start_y} C {mid} {start_y}, {mid} {end_y}, {end_x} {end_y}" '
            f'fill="none" stroke="{color}" stroke-width="1.5"/>')


def _line(start_x, start_y, end_x, end_y, color, *, arrow=False):
    marker = ' marker-end="url(#diagram-arrow)"' if arrow else ""
    return (f'<path d="M {start_x} {start_y} L {end_x} {end_y}" stroke="{color}" '
            f'fill="none" stroke-width="2"{marker}/>')


def _evidence_href(target, evidence_ids):
    return f"{target}#{_anchor(evidence_ids[0])}" if evidence_ids else None


def _point_label(point, branch):
    if isinstance(point, str):
        return point, branch["evidence_ids"]
    return point["text"], point["evidence_ids"]


def _topics(title, branches, accent, target, title_refs, *, radial):
    sides = ((branches[::2], -1), (branches[1::2], 1)) if radial else ((branches, 1),)
    width, root_x = (1160, 580) if radial else (880, 120)

    def side_height(items):
        return sum(68 * max(1, len(item["points"])) + 18 for item in items)

    height = max(160, 40 + max(side_height(items) for items, _ in sides))
    mid_y = height / 2
    paths = []
    nodes = [_node(root_x, mid_y, 208, title, href=_evidence_href(target, title_refs), root=True)]
    for items, direction in sides:
        cursor = (height - side_height(items)) / 2
        branch_x = root_x + direction * (216 if radial else 286)
        leaf_x = branch_x + direction * (232 if radial else 284)
        for branch in items:
            points = branch["points"]
            center = cursor + 34 * max(1, len(points))
            href = _evidence_href(target, branch["evidence_ids"])
            paths.append(_edge(root_x + direction * 104, mid_y, branch_x - direction * 100,
                               center, accent))
            nodes.append(_node(branch_x, center, 200, branch["title"], href=href))
            for index, point in enumerate(points):
                y = cursor + 68 * index + 34
                paths.append(_edge(branch_x + direction * 100, center, leaf_x - direction * 101,
                                   y, accent))
                label, refs = _point_label(point, branch)
                nodes.append(_node(leaf_x, y, 202, label, href=_evidence_href(target, refs), leaf=True))
            cursor += 68 * max(1, len(points)) + 18
    return width, height, paths + nodes


def _ordered(title, branches, accent, target, title_refs, *, times, timeline):
    width = 820
    x, detail_x = (355, 642) if timeline else (206, 572)
    branch_width, detail_width = 280, 270
    nodes = [_node(x, 52, branch_width, title, href=_evidence_href(target, title_refs), root=True)]
    paths = []
    cursor, previous = 106, None
    for branch in branches:
        points = branch["points"]
        band = max(1, len(points)) * 60
        y = cursor + band / 2
        branch_refs = branch["evidence_ids"]
        href = _evidence_href(target, branch_refs)
        nodes.append(_node(x, y, branch_width, branch["title"], href=href))
        if timeline:
            time_ref = min((ref for ref in branch_refs if ref in times), key=times.get, default=None)
            if time_ref is not None:
                nodes.append(_node(84, y, 126, timestamp(times[time_ref]),
                                   href=_evidence_href(target, [time_ref]), leaf=True))
            paths.append(_line(147 if time_ref is not None else 163, y, x - branch_width / 2, y, accent))
            nodes.append(f'<circle cx="178" cy="{y}" r="5" fill="{accent}"/>')
        elif previous is not None:
            paths.append(_line(x, previous + 28, x, y - 33, accent, arrow=True))
        for index, point in enumerate(points):
            detail_y = cursor + 30 + index * 60
            paths.append(_edge(x + branch_width / 2, y, detail_x - detail_width / 2, detail_y, accent))
            label, refs = _point_label(point, branch)
            nodes.append(_node(detail_x, detail_y, detail_width, label,
                               href=_evidence_href(target, refs), leaf=True))
        cursor += band + 28
        previous = y
    if timeline and branches:
        paths.insert(0, _line(178, 102, 178, cursor - 35, accent))
    return width, cursor, paths + nodes


def _fishbone(title, branches, accent, target, title_refs):
    columns = (len(branches) + 1) // 2
    count = max((len(branch["points"]) for branch in branches), default=0)
    width, center = 266 * columns + 268, 160 + 59 * count
    root_x = width - 122
    paths = [_line(20, center, root_x - 116, center, accent, arrow=True)]
    nodes = [_node(root_x, center, 220, title, href=_evidence_href(target, title_refs), root=True)]
    for index, branch in enumerate(branches):
        x = 140 + index // 2 * 266
        direction = -1 if index % 2 == 0 else 1
        y = center + 83 * direction
        href = _evidence_href(target, branch["evidence_ids"])
        paths.append(_line(x + 72, y, x + 124, center, accent))
        nodes.append(_node(x, y, 212, branch["title"], href=href))
        for point_index, point in enumerate(branch["points"]):
            detail_y = y + (58 + point_index * 59) * direction
            paths.append(_line(x, detail_y, x, y, accent))
            label, refs = _point_label(point, branch)
            nodes.append(_node(x, detail_y, 212, label, href=_evidence_href(target, refs), leaf=True))
    return width, center * 2, paths + nodes


def render_mindmap(title, branches, style, layout="follow", *, embedded=False, diagram_type=None,
                   diagram_status="ready", diagram_reason="", times=None, diagram_evidence_ids=()):
    """Render a linked course diagram from verified summary branches."""
    explicit_type = diagram_type is not None
    theme = resolve_theme(style, layout, independent=explicit_type)
    if not explicit_type:
        diagram_type = theme["map_layout"]
    name = diagram_label(diagram_type)
    accent = theme["accent"]
    target = "" if embedded else "lesson.html"
    args = title, branches, accent, target, diagram_evidence_ids
    if diagram_status == "insufficient" or (explicit_type and not branches):
        diagram_status = "insufficient"
        reason = diagram_reason or insufficient_reason(diagram_type)
        width, height = 720, 184
        drawing = [f'<desc>{escape(reason)}</desc>', _node(360, 50, 640, name, root=True),
                   _node(360, 124, 640, reason, leaf=True)]
    elif diagram_type == "fishbone":
        width, height, drawing = _fishbone(*args)
    elif diagram_type in ("flow", "timeline"):
        width, height, drawing = _ordered(*args, times=times or {}, timeline=diagram_type == "timeline")
    else:
        width, height, drawing = _topics(*args, radial=diagram_type == "radial")
    type_label = f" · {name}" if explicit_type else ""
    status = f' data-diagram-status="{escape(diagram_status)}"' if explicit_type else ""
    font_size = min(16, max(12, theme["font_size"])) if explicit_type else 15
    arrow = ""
    if diagram_type in ("flow", "fishbone") and diagram_status != "insufficient":
        arrow = ('<defs><marker id="diagram-arrow" viewBox="0 0 8 8" refX="7" refY="4" '
                 'markerWidth="5" markerHeight="5" orient="auto">'
                 f'<path d="M 0 0 L 8 4 L 0 8 Z" fill="{accent}"/></marker></defs>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            f'class="{diagram_type}"{status} '
            f'width="{width}" height="{height}" role="img" aria-labelledby="map-title" '
            f'font-family="monospace, Microsoft YaHei, PingFang SC, sans-serif" font-size="{font_size}">'
            f'<title id="map-title">{escape(title)} · 摘要思维导图{type_label}</title>{arrow}'
            f'<rect width="{width}" height="{height}" rx="12" fill="#f6f8fa"/>'
            + "".join(drawing) + "</svg>\n")


def render_lesson_html(title, lesson, times, frame_paths, style, layout="follow", *, excerpts=None,
                       diagram_type=None, diagram_status="ready", diagram_reason="", diagram_title=None,
                       diagram_evidence_ids=()):
    theme = resolve_theme(style, layout, independent=diagram_type is not None)
    excerpts = excerpts or {}

    def citations(item):
        return " ".join(f'<a href="#{_anchor(ref)}">[{timestamp(times[ref])}]</a>'
                        for ref in dict.fromkeys(item["evidence_ids"]))

    notes = "".join(f'<article><h3>{escape(item["title"])}</h3><p>{escape(item["text"])}</p>'
                    f'<p class="references">{citations(item)}</p></article>' for item in lesson["notes"])
    points = "".join(f'<li>{escape(item["text"])} <span class="references">{citations(item)}</span></li>'
                     for item in lesson["keypoints"])
    questions = "".join(f'<details open><summary>{escape(item["question"])}</summary>'
                        f'<p>{escape(item["answer"])}</p><p class="references">{citations(item)}</p></details>'
                        for item in lesson["questions"])
    refs = []
    for ref, time in sorted(times.items(), key=lambda pair: (pair[1], pair[0])):
        image = frame_paths.get(ref)
        figure = (f'<img src="{quote(image)}" alt="{timestamp(time)} 课程截图" loading="lazy">'
                  if image else "")
        text = f'<p>{escape(excerpts[ref])}</p>' if excerpts.get(ref) else ""
        refs.append(f'<li id="{_anchor(ref)}"><span>{escape(ref)} · {timestamp(time)}</span>{text}{figure}</li>')
    map_svg = render_mindmap(diagram_title or title, lesson["mindmap"], style, layout,
                            embedded=True, diagram_type=diagram_type, diagram_status=diagram_status,
                            diagram_reason=diagram_reason, times=times, diagram_evidence_ids=diagram_evidence_ids)
    map_heading = "摘要导图" if diagram_type is None else f"摘要导图 · {diagram_label(diagram_type)}"
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>
:root {{ color-scheme:light; --accent:{theme['accent']}; --gap:{theme['gap']}px; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:#f5f7fa; color:#202c3d; font:{theme['font_size']}px/{theme['line_height']}
        system-ui,"Microsoft YaHei","PingFang SC",sans-serif; overflow-wrap:anywhere; }}
main {{ max-width:{theme['width']}px; margin:auto; background:white; min-height:100vh; padding:clamp(18px,5vw,48px); }}
h1,h2,h3 {{ line-height:1.3; }} h1 {{ margin-bottom:8px; }} h2 {{ border-bottom:1px solid #d9e0e9; padding-bottom:6px; }}
header {{ border-left:4px solid var(--accent); padding-left:var(--gap); }}
nav {{ display:flex; flex-wrap:wrap; gap:12px; margin:var(--gap) 0; }}
section {{ margin-block:calc(var(--gap)*1.5); }}
article {{ border-bottom:1px solid #e7ebf0; padding-bottom:6px; }}
article p, details p {{ white-space:pre-line; }}
details {{ padding:8px 12px; border:1px solid #dbe2ea; border-radius:6px; margin:8px 0; }}
summary {{ cursor:pointer; }} a {{ color:#164c70; }}
.references {{ font-size:.88em; }} .map {{ overflow:auto; border-radius:8px; }}
svg {{ display:block; width:100%; min-width:700px; height:auto; }}
svg.radial, svg.fishbone {{ min-width:880px; }}
svg[data-diagram-status="insufficient"] {{ min-width:0; }}
.evidence {{ list-style:none; padding:0; }} .evidence li {{ padding:.3em 0; }}
.evidence p {{ margin:.3em 0 .7em; white-space:pre-line; }}
.evidence li:target {{ outline:2px solid var(--accent); }}
img {{ display:block; width:auto; max-width:100%; max-height:60vh; margin:.5em 0; }}
@media print {{ body,main {{ background:white; }} main {{ max-width:none; padding:0; }}
  nav {{ display:none; }} .map {{ overflow:visible; }} svg,svg.radial,svg.fishbone {{ min-width:0; }}
  article,details,img {{ break-inside:avoid; }} a {{ color:inherit; }} }}
</style></head><body><main>
<header><h1>{escape(title)}</h1><p>{escape(style['title'])}</p></header>
<nav aria-label="课程目录"><a href="#notes">详细笔记</a><a href="#map">摘要导图</a><a href="#points">重点</a><a href="#questions">自测</a><a href="#evidence">证据</a></nav>
<section id="notes"><h2>详细笔记</h2>{notes}</section>
<section id="map"><h2>{map_heading}</h2><div class="map">{map_svg}</div></section>
<section id="points"><h2>考试与复习重点</h2><ul>{points}</ul></section>
<section id="questions"><h2>自测题</h2>{questions}</section>
<section id="evidence"><h2>证据索引</h2><ul class="evidence">{"".join(refs)}</ul></section>
</main></body></html>
'''


def style_preview_html(style, layout="follow"):
    """Preview rendering from fixed demo data without sending course evidence."""
    ref = ["S00001"]
    lesson = {
        "notes": [{"title": "区分示例与规范", "text": "记录讲师举例的适用条件，并在复习时回看对应的画面和字幕。",
                   "evidence_ids": ref}],
        "keypoints": [{"text": "先确认适用条件，再记操作顺序。", "evidence_ids": ref}],
        "questions": [{"question": "复习前要确认什么？", "answer": "确认示例的前提和适用条件。",
                       "evidence_ids": ref}],
        "mindmap": [{"title": "课堂示例", "points": ["适用条件", "操作顺序"], "evidence_ids": ref}],
    }
    return render_lesson_html("课程笔记版式预览", lesson, {"S00001": 12.5}, {}, style, layout,
                              diagram_type=DEFAULT_DIAGRAM_TYPE)
