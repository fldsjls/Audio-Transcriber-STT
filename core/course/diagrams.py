"""Supported structures for a course summary diagram."""

DEFAULT_DIAGRAM_TYPE = "tree"
DIAGRAM_TYPES = {
    "tree": "树状图",
    "radial": "放射图",
    "flow": "流程图",
    "timeline": "时间线",
    "fishbone": "鱼骨图",
}

_INSUFFICIENT = {
    "flow": "课程证据未提供足够的连续步骤。",
    "timeline": "课程证据未提供足够的阶段及对应时间。",
    "fishbone": "课程证据未提供足够的结果及对应成因。",
}


def diagram_label(diagram_type):
    if not isinstance(diagram_type, str) or diagram_type not in DIAGRAM_TYPES:
        raise ValueError("请选择有效的思维结构。")
    return DIAGRAM_TYPES[diagram_type]


def insufficient_reason(diagram_type):
    diagram_label(diagram_type)
    return _INSUFFICIENT.get(diagram_type, "课程证据未提供足够的主题关系。")
