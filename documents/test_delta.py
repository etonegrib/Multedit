import random

import pytest

from documents.delta import Delta, DeltaError, u16len

ATTRS = [None, {"bold": True}, {"italic": True}, {"bold": True, "color": "#ff0000"}]
ALPHABET = "abc \n😀é"


def canon(delta):
    """Поэлементное представление (UTF-16 unit + атрибуты): не зависит от разбиения на ops."""
    out = []
    for op in delta.ops:
        attrs = tuple(sorted((op.get("attributes") or {}).items()))
        raw = op["insert"].encode("utf-16-le", "surrogatepass")
        out.extend((raw[i:i + 2], attrs) for i in range(0, len(raw), 2))
    return out


def rand_text(rng):
    return "".join(rng.choice(ALPHABET) for _ in range(rng.randint(1, 4)))


def rand_doc(rng):
    d = Delta()
    for _ in range(rng.randint(1, 5)):
        op = {"insert": rand_text(rng)}
        attrs = rng.choice(ATTRS)
        if attrs:
            op["attributes"] = dict(attrs)
        d.push(op)
    return d.ensure_trailing_newline()


def rand_delta(rng, doc_length):
    """Случайная правка, не трогающая завершающий перевод строки документа."""
    d = Delta()
    pos = 0
    limit = max(doc_length - 1, 0)
    while pos < limit:
        kind = rng.choice(["retain", "insert", "delete", "format"])
        n = rng.randint(1, max(1, min(3, limit - pos)))
        if kind == "insert":
            op = {"insert": rand_text(rng)}
            attrs = rng.choice(ATTRS)
            if attrs:
                op["attributes"] = dict(attrs)
            d.push(op)
        elif kind == "retain":
            d.retain(n)
            pos += n
        elif kind == "delete":
            d.push({"delete": n})
            pos += n
        else:
            d.retain(n, rng.choice([{"bold": True}, {"bold": None}, {"italic": True}]))
            pos += n
    if rng.random() < 0.4:
        d.push({"insert": rand_text(rng)})
    return d.chop()


def test_transform_converges():
    rng = random.Random(1)
    for _ in range(5000):
        doc = rand_doc(rng)
        a = rand_delta(rng, doc.length())
        b = rand_delta(rng, doc.length())
        left = doc.compose(a).compose(a.transform(b, True))
        right = doc.compose(b).compose(b.transform(a, False))
        assert left.is_document()
        assert canon(left) == canon(right)


def test_utf16_lengths():
    assert u16len("a😀") == 3
    d = Delta([{"insert": "a😀\n"}])
    assert d.length() == 4


def test_compose_basic():
    doc = Delta([{"insert": "Hello\n"}])
    edit = Delta([{"retain": 5}, {"insert": " world"}])
    assert doc.compose(edit).ops == [{"insert": "Hello world\n"}]
    delete = Delta([{"delete": 1}])
    assert doc.compose(delete).ops == [{"insert": "ello\n"}]


def test_from_stored_variants():
    assert Delta.from_stored('[{"insert": "Hi\\n"}]').ops == [{"insert": "Hi\n"}]
    assert Delta.from_stored('{"ops": [{"insert": "Hi\\n"}]}').ops == [{"insert": "Hi\n"}]
    assert Delta.from_stored("").ops == [{"insert": "\n"}]
    assert Delta.from_stored("<p>Старый <b>текст</b></p>").ops == [{"insert": "Старый текст\n"}]


@pytest.mark.parametrize("bad", [
    "not a list",
    [{"insert": ""}],
    [{"insert": "a", "retain": 1}],
    [{"retain": 0}],
    [{"retain": True}],
    [{"delete": -3}],
    [{"delete": 1, "attributes": {"bold": True}}],
    [{"insert": {"video": "x"}}],
    [{"insert": {"image": "https://evil.example/x.png"}}],
    [{"insert": "a", "attributes": {"link": "javascript:alert(1)"}}],
    [{"insert": "a", "attributes": {"color": "red; background:url(x)"}}],
    [{"insert": "a", "attributes": {"bold": {"nested": 1}}}],
    [1, 2, 3],
])
def test_from_json_rejects_bad_input(bad):
    with pytest.raises(DeltaError):
        Delta.from_json(bad)


def test_from_json_accepts_good_input():
    import re
    image_re = re.compile(r"^/media/doc_images/[0-9a-f]{32}\.png$")
    d = Delta.from_json([
        {"retain": 2},
        {"insert": "x", "attributes": {"bold": True, "link": "https://example.com", "color": "#fff"}},
        {"insert": {"image": "/media/doc_images/" + "a" * 32 + ".png"}},
        {"delete": 1},
    ], image_re=image_re)
    assert d.base_length() == 3
