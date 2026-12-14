"""Минимальный порт Quill Delta на Python (compose / transform) + валидация.

Нужен серверу, чтобы выполнять Operational Transformation: правки клиентов
приходят как дельты относительно некоторой ревизии, и сервер приводит их к
актуальной версии документа. Алгоритмы повторяют библиотеку quill-delta,
которую использует Quill на клиенте, поэтому результат у всех совпадает.

Все длины считаются в UTF-16 code units — так же, как в JavaScript, иначе
индексы разъедутся на эмодзи и символах вне BMP.
"""
import copy
import json
import re

INF = float("inf")

MAX_OPS = 20000
MAX_ATTRS = 16
MAX_ATTR_KEY_LEN = 40
MAX_ATTR_STR_LEN = 2000

_COLOR_RE = re.compile(r"^(#[0-9a-fA-F]{3,8}|rgba?\([\d\s,.%]+\)|[a-zA-Z]{1,30})$")
_LINK_RE = re.compile(r"^(https?://|mailto:|tel:)", re.I)


class DeltaError(ValueError):
    """Некорректная дельта."""


def u16len(s):
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def u16slice(s, start, end):
    b = s.encode("utf-16-le", "surrogatepass")
    return b[start * 2:end * 2].decode("utf-16-le", "surrogatepass")


def op_length(op):
    if "delete" in op:
        return op["delete"]
    if "retain" in op:
        return op["retain"]
    ins = op["insert"]
    return u16len(ins) if isinstance(ins, str) else 1


def _compose_attrs(a, b, keep_null):
    a = a or {}
    b = b or {}
    attrs = copy.deepcopy(b)
    if not keep_null:
        attrs = {k: v for k, v in attrs.items() if v is not None}
    for k, v in a.items():
        if k not in b:
            attrs[k] = v
    return attrs or None


def _transform_attrs(a, b, priority):
    if not a:
        return b or None
    if not b:
        return None
    if not priority:
        return b
    attrs = {k: v for k, v in b.items() if k not in a}
    return attrs or None


class _OpIterator:
    def __init__(self, ops):
        self.ops = ops
        self.index = 0
        self.offset = 0

    def has_next(self):
        return self.peek_length() < INF

    def peek_length(self):
        if self.index < len(self.ops):
            return op_length(self.ops[self.index]) - self.offset
        return INF

    def peek_type(self):
        if self.index < len(self.ops):
            op = self.ops[self.index]
            if "delete" in op:
                return "delete"
            if "retain" in op:
                return "retain"
            return "insert"
        return "retain"

    def next(self, length=INF):
        if self.index >= len(self.ops):
            return {"retain": INF}
        op = self.ops[self.index]
        offset = self.offset
        op_len = op_length(op)
        if length >= op_len - offset:
            length = op_len - offset
            self.index += 1
            self.offset = 0
        else:
            self.offset += length
        if "delete" in op:
            return {"delete": length}
        ret = {}
        if "attributes" in op:
            ret["attributes"] = op["attributes"]
        if "retain" in op:
            ret["retain"] = length
        elif isinstance(op["insert"], str):
            ret["insert"] = u16slice(op["insert"], offset, offset + length)
        else:
            ret["insert"] = op["insert"]
        return ret


class Delta:
    def __init__(self, ops=None):
        self.ops = []
        for op in ops or []:
            self.push(op)

    def push(self, new_op):
        new_op = copy.deepcopy(new_op)
        index = len(self.ops)
        last = self.ops[index - 1] if index else None
        if last is not None:
            if "delete" in new_op and "delete" in last:
                self.ops[index - 1] = {"delete": last["delete"] + new_op["delete"]}
                return self
            # вставка перед удалением в той же точке — порядок не важен, ставим первой
            if "delete" in last and "insert" in new_op:
                index -= 1
                last = self.ops[index - 1] if index else None
                if last is None:
                    self.ops.insert(0, new_op)
                    return self
            if last is not None and new_op.get("attributes") == last.get("attributes"):
                if isinstance(new_op.get("insert"), str) and isinstance(last.get("insert"), str):
                    merged = {"insert": last["insert"] + new_op["insert"]}
                    if new_op.get("attributes"):
                        merged["attributes"] = new_op["attributes"]
                    self.ops[index - 1] = merged
                    return self
                if "retain" in new_op and "retain" in last:
                    merged = {"retain": last["retain"] + new_op["retain"]}
                    if new_op.get("attributes"):
                        merged["attributes"] = new_op["attributes"]
                    self.ops[index - 1] = merged
                    return self
        if index == len(self.ops):
            self.ops.append(new_op)
        else:
            self.ops.insert(index, new_op)
        return self

    def retain(self, length, attrs=None):
        if length <= 0:
            return self
        op = {"retain": length}
        if attrs:
            op["attributes"] = attrs
        return self.push(op)

    def chop(self):
        if self.ops:
            last = self.ops[-1]
            if "retain" in last and not last.get("attributes"):
                self.ops.pop()
        return self

    def length(self):
        return sum(op_length(op) for op in self.ops)

    def base_length(self):
        """Сколько символов исходного документа затрагивает дельта."""
        return sum(op["retain"] if "retain" in op else op.get("delete", 0) for op in self.ops)

    def is_document(self):
        return all("insert" in op for op in self.ops)

    def compose(self, other):
        this_it = _OpIterator(self.ops)
        other_it = _OpIterator(other.ops)
        delta = Delta()
        while this_it.has_next() or other_it.has_next():
            if other_it.peek_type() == "insert":
                delta.push(other_it.next())
            elif this_it.peek_type() == "delete":
                delta.push(this_it.next())
            else:
                length = min(this_it.peek_length(), other_it.peek_length())
                this_op = this_it.next(length)
                other_op = other_it.next(length)
                if "retain" in other_op:
                    new_op = {}
                    if "retain" in this_op:
                        new_op["retain"] = length
                    else:
                        new_op["insert"] = this_op["insert"]
                    attrs = _compose_attrs(
                        this_op.get("attributes"), other_op.get("attributes"), "retain" in this_op
                    )
                    if attrs:
                        new_op["attributes"] = attrs
                    delta.push(new_op)
                elif "delete" in other_op and "retain" in this_op:
                    delta.push(other_op)
                # delete поверх insert — вставка просто исчезает
        return delta.chop()

    def transform(self, other, priority=False):
        """Преобразовать `other` так, будто `self` был применён раньше.

        priority=True: при вставке в одну и ту же точку вставка `self` идёт первой.
        """
        this_it = _OpIterator(self.ops)
        other_it = _OpIterator(other.ops)
        delta = Delta()
        while this_it.has_next() or other_it.has_next():
            if this_it.peek_type() == "insert" and (priority or other_it.peek_type() != "insert"):
                delta.retain(op_length(this_it.next()))
            elif other_it.peek_type() == "insert":
                delta.push(other_it.next())
            else:
                length = min(this_it.peek_length(), other_it.peek_length())
                this_op = this_it.next(length)
                other_op = other_it.next(length)
                if "delete" in this_op:
                    continue
                if "delete" in other_op:
                    delta.push(other_op)
                else:
                    delta.retain(
                        length,
                        _transform_attrs(this_op.get("attributes"), other_op.get("attributes"), priority),
                    )
        return delta.chop()

    def to_json(self):
        return copy.deepcopy(self.ops)

    @classmethod
    def from_json(cls, raw, image_re=None):
        """Строгая проверка пришедшей от клиента дельты (список операций)."""
        if isinstance(raw, dict):
            raw = raw.get("ops")
        if not isinstance(raw, list) or len(raw) > MAX_OPS:
            raise DeltaError("ops must be a list")
        return cls([_validate_op(item, image_re) for item in raw])

    @classmethod
    def from_stored(cls, text):
        """Загрузить документ из БД. Понимает JSON-дельту и старый plain/HTML-текст."""
        text = text or ""
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict) and isinstance(parsed.get("ops"), list):
                parsed = parsed["ops"]
            if isinstance(parsed, list):
                d = cls(parsed)
                if d.is_document() and d.length() > 0:
                    return d.ensure_trailing_newline()
        except (ValueError, TypeError, KeyError):
            pass
        plain = re.sub(r"<[^>]+>", "", text)
        return cls([{"insert": plain}] if plain else []).ensure_trailing_newline()

    def ensure_trailing_newline(self):
        last = self.ops[-1] if self.ops else None
        if last is None or not isinstance(last.get("insert"), str) or not last["insert"].endswith("\n"):
            self.push({"insert": "\n"})
        return self


def _validate_attrs(attrs):
    if attrs is None:
        return None
    if not isinstance(attrs, dict) or len(attrs) > MAX_ATTRS:
        raise DeltaError("bad attributes")
    clean = {}
    for key, val in attrs.items():
        if not isinstance(key, str) or not key or len(key) > MAX_ATTR_KEY_LEN:
            raise DeltaError("bad attribute key")
        if val is not None and not isinstance(val, (str, int, float, bool)):
            raise DeltaError("bad attribute value")
        if isinstance(val, str):
            if len(val) > MAX_ATTR_STR_LEN:
                raise DeltaError("attribute too long")
            if key == "link" and not _LINK_RE.match(val.strip()):
                raise DeltaError("bad link")
            if key in ("color", "background") and not _COLOR_RE.match(val):
                raise DeltaError("bad color")
        clean[key] = val
    return clean or None


def _validate_op(item, image_re):
    if not isinstance(item, dict):
        raise DeltaError("op must be an object")
    kinds = [k for k in ("insert", "retain", "delete") if k in item]
    if len(kinds) != 1:
        raise DeltaError("op must have exactly one of insert/retain/delete")
    kind = kinds[0]
    op = {}
    if kind == "insert":
        value = item["insert"]
        if isinstance(value, str):
            if not value:
                raise DeltaError("empty insert")
            op["insert"] = value
        elif isinstance(value, dict):
            url = value.get("image")
            if len(value) != 1 or not isinstance(url, str) or image_re is None or not image_re.match(url):
                raise DeltaError("unsupported embed")
            op["insert"] = {"image": url}
        else:
            raise DeltaError("bad insert")
    else:
        n = item[kind]
        if isinstance(n, bool) or not isinstance(n, int) or n <= 0 or n > 10_000_000:
            raise DeltaError("bad length")
        op[kind] = n
    if kind != "delete":
        attrs = _validate_attrs(item.get("attributes"))
        if attrs:
            op["attributes"] = attrs
    elif "attributes" in item:
        raise DeltaError("delete cannot have attributes")
    return op
