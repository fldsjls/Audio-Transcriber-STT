"""Exportacion de transcripciones y resumenes: .txt / .srt / .vtt / .md / .pdf"""
import re
import html

_HAN_TEXT = re.compile(r"[\u3000-\u303f\u3400-\u9fff\uf900-\ufaff\uff00-\uffef\U00020000-\U000323af]+")


def _ts_srt(seconds):
    ms = int(round((seconds - int(seconds)) * 1000))
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"


def _ts_vtt(seconds):
    return _ts_srt(seconds).replace(",", ".")


def save_txt(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.strip() + "\n")
    return path


def save_srt(path, segments):
    lines = []
    for i, seg in enumerate(segments, 1):
        lines.append(str(i))
        lines.append(f"{_ts_srt(seg['start'])} --> {_ts_srt(seg['end'])}")
        lines.append(seg["text"].strip())
        lines.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


def save_vtt(path, segments):
    lines = ["WEBVTT", ""]
    for seg in segments:
        lines.append(f"{_ts_vtt(seg['start'])} --> {_ts_vtt(seg['end'])}")
        lines.append(seg["text"].strip())
        lines.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


def save_md(path, summary_md, meta=None):
    header = ""
    if meta:
        title = meta.get("title")
        if title:
            header += f"# {title}\n\n"
        bits = []
        if meta.get("uploader"):
            bits.append(f"**作者** {meta['uploader']}")
        if meta.get("platform"):
            bits.append(f"**来源** {meta['platform']}")
        if meta.get("webpage_url"):
            bits.append(f"**链接** {meta['webpage_url']}")
        if bits:
            header += "  \n".join(bits) + "\n\n---\n\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write(header + summary_md.strip() + "\n")
    return path


def _md_inline_to_rl(text):
    """Convierte **negrita** a <b>..</b> escapando el resto para reportlab (Paragraph)."""
    text = html.escape(text, quote=False)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    return text


def save_pdf(path, summary_md, meta=None):
    """
    Exporta el resumen Markdown a un PDF con formato (encabezados, negritas, vinetas)
    usando reportlab (PDF puro en Python, sin binarios externos).
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.lib import colors
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, HRFlowable

    ACCENT = colors.HexColor("#16A34A")
    DARK = colors.HexColor("#0F172A")
    GRAY = colors.HexColor("#334155")

    ss = getSampleStyleSheet()
    fnt, fntb = "Helvetica", "Helvetica-Bold"
    st_title = ParagraphStyle("title", parent=ss["Title"], fontName=fntb, fontSize=18,
                              textColor=DARK, spaceAfter=6, leading=22)
    st_meta = ParagraphStyle("meta", fontName=fnt, fontSize=9, textColor=GRAY, spaceAfter=2, leading=13)
    st_h2 = ParagraphStyle("h2", fontName=fntb, fontSize=14, textColor=ACCENT,
                           spaceBefore=12, spaceAfter=5, leading=17)
    st_h3 = ParagraphStyle("h3", fontName=fntb, fontSize=11.5, textColor=DARK,
                           spaceBefore=8, spaceAfter=3, leading=15)
    st_body = ParagraphStyle("body", fontName=fnt, fontSize=10, textColor=DARK,
                             spaceAfter=3, leading=14)
    st_bullet = ParagraphStyle("bullet", parent=st_body, leftIndent=16, bulletIndent=4)
    st_num = ParagraphStyle("num", parent=st_body, leftIndent=18, bulletIndent=4)

    flow = []
    chinese_styles = {}

    def add_paragraph(text, style, **kwargs):
        if _HAN_TEXT.search(text):
            font = "STSong-Light"
            if style.name not in chinese_styles:
                if font not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(UnicodeCIDFont(font))
                chinese_styles[style.name] = ParagraphStyle(
                    f"{style.name}-zh", parent=style, wordWrap="CJK"
                )
            text = _HAN_TEXT.sub(lambda match: f'<font name="{font}">{match[0]}</font>', text)
            style = chinese_styles[style.name]
        flow.append(Paragraph(text, style, **kwargs))

    if meta:
        if meta.get("title"):
            add_paragraph(html.escape(meta["title"], quote=False), st_title)
        bits = []
        if meta.get("uploader"):
            bits.append(f"作者 {html.escape(str(meta['uploader']), quote=False)}")
        if meta.get("platform"):
            bits.append(f"来源 {html.escape(str(meta['platform']), quote=False)}")
        if meta.get("webpage_url"):
            bits.append(f"链接 {html.escape(str(meta['webpage_url']), quote=False)}")
        for b in bits:
            add_paragraph(b, st_meta)
        flow.append(Spacer(1, 4))
        flow.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#CBD5E1")))
        flow.append(Spacer(1, 6))

    for raw in summary_md.split("\n"):
        s = raw.strip()
        if not s:
            flow.append(Spacer(1, 4))
            continue
        if s.startswith("### "):
            add_paragraph(_md_inline_to_rl(s[4:]), st_h3)
        elif s.startswith("## "):
            add_paragraph(_md_inline_to_rl(s[3:]), st_h2)
        elif s.startswith("# "):
            add_paragraph(_md_inline_to_rl(s[2:]), st_title)
        elif s.startswith("---") and set(s) <= {"-"}:
            flow.append(Spacer(1, 4))
        else:
            mb = re.match(r"^[-*+]\s+(.*)$", s)
            mn = re.match(r"^(\d+)\.\s+(.*)$", s)
            if mb:
                add_paragraph(_md_inline_to_rl(mb.group(1)), st_bullet, bulletText="•")
            elif mn:
                add_paragraph(_md_inline_to_rl(mn.group(2)), st_num, bulletText=f"{mn.group(1)}.")
            else:
                add_paragraph(_md_inline_to_rl(s), st_body)

    doc = SimpleDocTemplate(path, pagesize=A4, topMargin=1.8 * cm, bottomMargin=1.8 * cm,
                            leftMargin=2 * cm, rightMargin=2 * cm,
                            title=(meta or {}).get("title") or "摘要")
    doc.build(flow)
    return path


def default_filename(base_title, ext):
    """Nombre de archivo seguro a partir del titulo."""
    safe = "".join(c for c in (base_title or "transcripcion") if c.isalnum() or c in " -_").strip()
    safe = safe[:80] or "transcripcion"
    return f"{safe}.{ext.lstrip('.')}"
