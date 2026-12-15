import io

import pytest

docx = pytest.importorskip("docx")
from PIL import Image  # noqa: E402

from documents.delta import Delta  # noqa: E402
from documents.docx_export import delta_to_docx  # noqa: E402


def load(data):
    return docx.Document(io.BytesIO(data))


def test_text_formats_and_headings(tmp_path):
    delta = Delta([
        {"insert": "Заголовок"}, {"insert": "\n", "attributes": {"header": 1}},
        {"insert": "жирный", "attributes": {"bold": True, "color": "#e60000"}},
        {"insert": " и "}, {"insert": "курсив", "attributes": {"italic": True, "underline": True}},
        {"insert": "\n"},
        {"insert": "пункт"}, {"insert": "\n", "attributes": {"list": "bullet"}},
        {"insert": "по центру"}, {"insert": "\n", "attributes": {"align": "center"}},
    ])
    doc = load(delta_to_docx(delta, str(tmp_path), "/media/", "Тест"))
    paras = doc.paragraphs
    assert [p.text for p in paras] == ["Заголовок", "жирный и курсив", "пункт", "по центру"]
    assert paras[0].style.name == "Heading 1"
    assert paras[2].style.name == "List Bullet"
    assert paras[3].alignment == 1                      # CENTER
    runs = paras[1].runs
    assert runs[0].bold and str(runs[0].font.color.rgb) == "E60000"
    assert runs[2].italic and runs[2].underline
    assert doc.core_properties.title == "Тест"


def test_link_becomes_hyperlink(tmp_path):
    delta = Delta([{"insert": "сайт", "attributes": {"link": "https://example.com"}}, {"insert": "\n"}])
    data = delta_to_docx(delta, str(tmp_path), "/media/")
    doc = load(data)
    xml = doc.element.xml
    assert "w:hyperlink" in xml
    assert any(r.target_ref == "https://example.com" for r in doc.part.rels.values())


@pytest.mark.parametrize("fmt,ext", [("PNG", "png"), ("JPEG", "jpg"), ("WEBP", "webp")])
def test_images_are_embedded(tmp_path, fmt, ext):
    media = tmp_path / "media"
    (media / "doc_images").mkdir(parents=True)
    name = "a" * 32 + "." + ext
    Image.new("RGB", (3000, 1000), "blue").save(media / "doc_images" / name, format=fmt)
    delta = Delta([{"insert": {"image": f"/media/doc_images/{name}"}}, {"insert": "\n"}])
    doc = load(delta_to_docx(delta, str(media), "/media/"))
    assert len(doc.inline_shapes) == 1
    shape = doc.inline_shapes[0]
    section = doc.sections[0]
    assert shape.width <= section.page_width - section.left_margin - section.right_margin


def test_missing_or_escaping_image_gives_placeholder(tmp_path):
    (tmp_path / "secret.txt").write_text("x")
    delta = Delta([
        {"insert": {"image": "/media/../secret.txt"}}, {"insert": "\n"},
        {"insert": {"image": "/media/doc_images/none.png"}}, {"insert": "\n"},
    ])
    doc = load(delta_to_docx(delta, str(tmp_path / "media"), "/media/"))
    assert [p.text for p in doc.paragraphs] == ["[изображение недоступно]"] * 2
    assert len(doc.inline_shapes) == 0


def test_control_characters_do_not_break_export(tmp_path):
    delta = Delta([{"insert": "a\x00b\x0bc\ud800d\n"}])
    doc = load(delta_to_docx(delta, str(tmp_path), "/media/"))
    assert doc.paragraphs[0].text.startswith("abc")
