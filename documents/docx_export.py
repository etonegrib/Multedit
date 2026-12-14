"""Экспорт документа (Quill Delta) в настоящий .docx через python-docx."""
import io
import os
import re

from docx import Document as WordDocument
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

SIZES = {"small": 10, "large": 18, "huge": 32}
ALIGN = {
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
    "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
}
FONTS = {"monospace": "Consolas", "serif": "Times New Roman"}
_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_RGB_RE = re.compile(r"^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})")
_BAD_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _clean(text):
    # lone surrogates и управляющие символы недопустимы в XML
    return _BAD_XML_RE.sub("", text.encode("utf-8", "replace").decode("utf-8"))


def _parse_color(value):
    """'#abc' / '#aabbcc' / 'rgb(1,2,3)' -> 'aabbcc' или None."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    m = _HEX_RE.match(value)
    if m:
        h = m.group(1)
        if len(h) == 3:
            h = "".join(ch * 2 for ch in h)
        return h.lower()
    m = _RGB_RE.match(value)
    if m:
        r, g, b = (min(255, int(x)) for x in m.groups())
        return f"{r:02x}{g:02x}{b:02x}"
    return None


def _split_lines(delta):
    """[(runs, line_attrs)]; атрибуты строки лежат на символе перевода строки."""
    lines, cur = [], []
    for op in delta.ops:
        ins = op["insert"]
        attrs = op.get("attributes") or {}
        if isinstance(ins, dict):
            cur.append(("image", ins.get("image", ""), attrs))
            continue
        parts = ins.split("\n")
        for i, part in enumerate(parts):
            if part:
                cur.append(("text", part, attrs))
            if i < len(parts) - 1:
                lines.append((cur, attrs))
                cur = []
    if cur:
        lines.append((cur, {}))
    if lines and not lines[-1][0] and not lines[-1][1]:
        lines.pop()                    # завершающий пустой перевод строки Quill
    return lines


def _style_run(run, attrs, code=False):
    f = run.font
    if attrs.get("bold"):
        f.bold = True
    if attrs.get("italic"):
        f.italic = True
    if attrs.get("underline"):
        f.underline = True
    if attrs.get("strike"):
        f.strike = True
    script = attrs.get("script")
    if script == "sub":
        f.subscript = True
    elif script == "super":
        f.superscript = True
    size = SIZES.get(attrs.get("size"))
    if size:
        f.size = Pt(size)
    font = "Consolas" if code else FONTS.get(attrs.get("font"))
    if font:
        f.name = font
    color = _parse_color(attrs.get("color"))
    if color:
        f.color.rgb = RGBColor.from_string(color.upper())
    bg = _parse_color(attrs.get("background"))
    if bg:
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), bg)
        run._r.get_or_add_rPr().append(shd)


def _add_text(para, text, attrs, code=False):
    text = _clean(text)
    link = attrs.get("link")
    run = para.add_run(text)
    _style_run(run, attrs, code)
    if isinstance(link, str) and link:
        r_id = para.part.relate_to(link, RT.HYPERLINK, is_external=True)
        h = OxmlElement("w:hyperlink")
        h.set(qn("r:id"), r_id)
        h.set(qn("w:history"), "1")
        run.font.underline = True
        run.font.color.rgb = RGBColor(0x1A, 0x4F, 0x8B)
        h.append(run._r)               # переносим run внутрь hyperlink
        para._p.append(h)


def _resolve_media(url, media_root, media_url):
    if not isinstance(url, str) or not url.startswith(media_url):
        return None
    try:
        root = os.path.realpath(media_root)
        path = os.path.realpath(os.path.join(root, url[len(media_url):]))
        if os.path.commonpath([path, root]) != root or not os.path.isfile(path):
            return None
    except ValueError:
        return None
    return path


def _add_image(para, url, media_root, media_url, max_width):
    path = _resolve_media(url, media_root, media_url)
    run = para.add_run()
    if path is None:
        run.text = "[изображение недоступно]"
        run.font.italic = True
        return
    try:
        try:
            shape = run.add_picture(path)
        except Exception:               # например WebP: python-docx его не знает
            from PIL import Image
            buf = io.BytesIO()
            with Image.open(path) as img:
                img.convert("RGBA").save(buf, format="PNG")
            buf.seek(0)
            shape = run.add_picture(buf)
        if shape.width > max_width:
            ratio = max_width / shape.width
            shape.height = int(shape.height * ratio)
            shape.width = int(max_width)
    except Exception:
        run.text = "[изображение недоступно]"
        run.font.italic = True


def _new_paragraph(word, line):
    style = None
    header = line.get("header")
    lst = line.get("list")
    indent = line.get("indent")
    indent = indent if isinstance(indent, int) and indent > 0 else 0
    if isinstance(header, int) and 1 <= header <= 6:
        style = f"Heading {header}"
    elif lst in ("ordered", "bullet"):
        base = "List Number" if lst == "ordered" else "List Bullet"
        level = min(indent, 2)
        style = base if level == 0 else f"{base} {level + 1}"
    elif line.get("blockquote"):
        style = "Quote"
    try:
        para = word.add_paragraph(style=style)
    except KeyError:                    # стиля нет в шаблоне
        para = word.add_paragraph()
    if style is None and indent:
        para.paragraph_format.left_indent = Pt(36 * min(indent, 8))
    if line.get("align") in ALIGN:
        para.alignment = ALIGN[line["align"]]
    return para


def delta_to_docx(delta, media_root, media_url, title=""):
    """Вернуть содержимое .docx (bytes) для документа-Delta."""
    word = WordDocument()
    word.core_properties.title = _clean(title)[:200]
    section = word.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)          # A4
    section.left_margin = section.right_margin = Mm(20)
    section.top_margin = section.bottom_margin = Mm(20)
    max_width = section.page_width - section.left_margin - section.right_margin

    for runs, line in _split_lines(delta):
        para = _new_paragraph(word, line)
        code = bool(line.get("code-block"))
        for kind, value, attrs in runs:
            if kind == "text":
                _add_text(para, value, attrs, code)
            else:
                _add_image(para, value, media_root, media_url, max_width)

    buf = io.BytesIO()
    word.save(buf)
    return buf.getvalue()
