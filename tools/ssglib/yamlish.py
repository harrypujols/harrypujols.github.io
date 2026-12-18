"""A small YAML subset parser (standard library only).

Covers what data files and front matter normally use:

  * block mappings and sequences (indentation based, any depth)
  * ``- key: value`` list items (lists of mappings)
  * flow collections: ``[a, b]`` and ``{a: 1, b: 2}`` (nestable)
  * literal ``|`` and folded ``>`` block scalars (with ``-`` / ``+`` chomping)
  * single / double quoted strings, comments, ``---`` document markers
  * scalars: null / ~, true / false, ints, floats, ISO dates and timestamps

Anchors, aliases, tags and multi-document streams are not supported.
"""

import datetime
import re

__all__ = ["load", "YAMLError"]


class YAMLError(ValueError):
    pass


_INT = re.compile(r"^[-+]?(0|[1-9][0-9_]*)$")
_HEX = re.compile(r"^0x[0-9a-fA-F_]+$")
_FLOAT = re.compile(r"^[-+]?(\d[\d_]*\.\d*|\.\d+|\d[\d_]*)([eE][-+]?\d+)?$")
_DATE = re.compile(r"^(\d{4})-(\d\d)-(\d\d)$")
_TIMESTAMP = re.compile(
    r"^(\d{4})-(\d\d?)-(\d\d?)(?:[Tt]|[ \t]+)(\d\d?):(\d\d):(\d\d)(?:\.(\d+))?"
    r"(?:[ \t]*(Z|[-+]\d\d?(?::?\d\d)?))?$"
)


def _resolve_plain(text):
    s = text.strip()
    if s in ("", "~", "null", "Null", "NULL"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if _INT.match(s):
        return int(s.replace("_", ""))
    if _HEX.match(s):
        return int(s.replace("_", ""), 16)
    if _FLOAT.match(s) and any(c in s for c in ".eE"):
        return float(s.replace("_", ""))
    if s in (".inf", ".Inf", "+.inf"):
        return float("inf")
    if s in ("-.inf", "-.Inf"):
        return float("-inf")
    if s in (".nan", ".NaN"):
        return float("nan")
    m = _DATE.match(s)
    if m:
        try:
            return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return s
    m = _TIMESTAMP.match(s)
    if m:
        y, mo, d, h, mi, se, frac, tz = m.groups()
        micro = int((frac or "0")[:6].ljust(6, "0"))
        tzinfo = None
        if tz:
            if tz == "Z":
                tzinfo = datetime.timezone.utc
            else:
                sign = -1 if tz[0] == "-" else 1
                parts = tz[1:].replace(":", "")
                hours = int(parts[:2] if len(parts) > 2 else parts)
                minutes = int(parts[2:]) if len(parts) > 2 else 0
                tzinfo = datetime.timezone(sign * datetime.timedelta(hours=hours, minutes=minutes))
        try:
            return datetime.datetime(int(y), int(mo), int(d), int(h), int(mi), int(se), micro, tzinfo)
        except ValueError:
            return s
    return s


def _unquote_double(body):
    out = []
    i = 0
    escapes = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "\\": "\\", "/": "/", " ": " ", "b": "\b", "f": "\f", "e": "\x1b"}
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            n = body[i + 1]
            if n in escapes:
                out.append(escapes[n])
                i += 2
                continue
            if n in "xuU":
                width = {"x": 2, "u": 4, "U": 8}[n]
                out.append(chr(int(body[i + 2:i + 2 + width], 16)))
                i += 2 + width
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _strip_comment(text):
    """Remove a trailing ``# comment`` that sits outside quotes."""
    quote = None
    for i, c in enumerate(text):
        if quote:
            if c == quote:
                if quote == "'" and text[i + 1:i + 2] == "'":
                    continue
                quote = None
            elif c == "\\" and quote == '"':
                continue
        elif c in "'\"" and (i == 0 or text[i - 1] in " \t[{,:"):
            quote = c
        elif c == "#" and (i == 0 or text[i - 1] in " \t"):
            return text[:i].rstrip()
    return text.rstrip()


def _find_colon(text):
    """Index of the mapping colon (``: `` or trailing ``:``) outside quotes/brackets."""
    quote = None
    depth = 0
    for i, c in enumerate(text):
        if quote:
            if c == quote:
                quote = None
            continue
        if c in "'\"" and (i == 0 or text[i - 1] in " \t[{,"):
            quote = c
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        elif c == ":" and depth == 0 and (i + 1 == len(text) or text[i + 1] in " \t"):
            return i
    return -1


class _Flow:
    """Parser for flow collections: [a, b], {k: v}."""

    def __init__(self, text):
        self.s = text
        self.i = 0

    def ws(self):
        while self.i < len(self.s) and self.s[self.i] in " \t\r\n":
            self.i += 1

    def parse(self):
        self.ws()
        value = self.value()
        self.ws()
        if self.i != len(self.s):
            raise YAMLError("Unexpected characters in flow collection: %r" % self.s)
        return value

    def value(self, stop=None):
        self.ws()
        c = self.s[self.i:self.i + 1]
        if stop is not None and c not in "[{":
            return self.scalar(stop)
        if c == "[":
            self.i += 1
            items = []
            while True:
                self.ws()
                if self.s[self.i:self.i + 1] == "]":
                    self.i += 1
                    return items
                items.append(self.value())
                self.ws()
                c = self.s[self.i:self.i + 1]
                if c == ",":
                    self.i += 1
                elif c == "]":
                    self.i += 1
                    return items
                else:
                    raise YAMLError("Expected , or ] in %r" % self.s)
        if c == "{":
            self.i += 1
            mapping = {}
            while True:
                self.ws()
                if self.s[self.i:self.i + 1] == "}":
                    self.i += 1
                    return mapping
                key = self.value(stop=":,}")
                self.ws()
                val = None
                if self.s[self.i:self.i + 1] == ":":
                    self.i += 1
                    val = self.value()
                mapping[key if isinstance(key, str) else str(key)] = val
                self.ws()
                c = self.s[self.i:self.i + 1]
                if c == ",":
                    self.i += 1
                elif c == "}":
                    self.i += 1
                    return mapping
                else:
                    raise YAMLError("Expected , or } in %r" % self.s)
        return self.scalar()

    def scalar(self, stop=",]}"):
        c = self.s[self.i:self.i + 1]
        if c in ("'", '"'):
            return self.quoted(c)
        start = self.i
        while self.i < len(self.s):
            ch = self.s[self.i]
            if ch in stop and ch != ":":
                break
            if ch == ":" and (self.i + 1 == len(self.s) or self.s[self.i + 1] in " \t,]}"):
                break
            self.i += 1
        return _resolve_plain(self.s[start:self.i])

    def quoted(self, q):
        self.i += 1
        start = self.i
        while self.i < len(self.s):
            ch = self.s[self.i]
            if ch == "\\" and q == '"':
                self.i += 2
                continue
            if ch == q:
                if q == "'" and self.s[self.i + 1:self.i + 2] == "'":
                    self.i += 2
                    continue
                body = self.s[start:self.i]
                self.i += 1
                return _unquote_double(body) if q == '"' else body.replace("''", "'")
            self.i += 1
        raise YAMLError("Unterminated string in %r" % self.s)


def _scalar(text):
    s = text.strip()
    if not s:
        return None
    if s[0] in "[{":
        return _Flow(s).parse()
    if s[0] in ("'", '"'):
        f = _Flow(s)
        v = f.quoted(s[0])
        if f.s[f.i:].strip():
            raise YAMLError("Unexpected text after string: %r" % s)
        return v
    return _resolve_plain(s)


class _Line:
    __slots__ = ("no", "indent", "text", "raw")

    def __init__(self, no, indent, text, raw):
        self.no = no
        self.indent = indent
        self.text = text
        self.raw = raw


class _Parser:
    def __init__(self, source):
        self.raw = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self.i = 0

    # -- line helpers ------------------------------------------------------
    def peek(self):
        """Next meaningful line (skipping blanks/comments) without consuming."""
        j = self.i
        while j < len(self.raw):
            raw = self.raw[j]
            if "\t" in raw[: len(raw) - len(raw.lstrip())]:
                raise YAMLError("Tabs are not allowed for indentation (line %d)" % (j + 1))
            stripped = raw.strip()
            if stripped and not stripped.startswith("#") and stripped not in ("---", "..."):
                text = _strip_comment(raw.strip())
                self.i = j
                return _Line(j, len(raw) - len(raw.lstrip(" ")), text, raw)
            j += 1
        self.i = j
        return None

    def error(self, line, msg):
        return YAMLError("%s (line %d: %r)" % (msg, line.no + 1, line.raw.strip()))

    # -- grammar -------------------------------------------------------------
    def parse(self):
        line = self.peek()
        if line is None:
            return None
        value = self.node(line.indent)
        rest = self.peek()
        if rest is not None:
            raise self.error(rest, "Unexpected content")
        return value

    def node(self, indent, override=None):
        line = override or self.peek()
        if _is_seq_item(line.text):
            return self.sequence(line.indent, override)
        if _find_colon(line.text) >= 0:
            return self.mapping(line.indent, override)
        # a bare (possibly multi-line) scalar
        self.i = line.no + 1
        parts = [line.text]
        while True:
            nxt = self.peek()
            if nxt is None or nxt.indent < indent or nxt.indent <= (line.indent - 1):
                break
            if nxt.indent < line.indent:
                break
            parts.append(nxt.text)
            self.i = nxt.no + 1
        if len(parts) == 1:
            return _scalar(parts[0])
        return " ".join(p.strip() for p in parts)

    def mapping(self, indent, first=None):
        result = {}
        line = first
        while True:
            if line is None:
                line = self.peek()
            if line is None or line.indent < indent:
                break
            if line.indent > indent:
                raise self.error(line, "Bad indentation")
            if _is_seq_item(line.text):
                break
            colon = _find_colon(line.text)
            if colon < 0:
                raise self.error(line, "Expected 'key: value'")
            key = _scalar(line.text[:colon])
            key = key if isinstance(key, str) else ("null" if key is None else _key_str(key))
            rest = line.text[colon + 1:].strip()
            self.i = line.no + 1
            result[key] = self.value_after_indicator(rest, indent, line)
            line = None
        return result

    def sequence(self, indent, first=None):
        result = []
        line = first
        while True:
            if line is None:
                line = self.peek()
            if line is None or line.indent < indent:
                break
            if line.indent > indent:
                raise self.error(line, "Bad indentation")
            if not _is_seq_item(line.text):
                break
            rest = line.text[1:]
            stripped = rest.lstrip(" ")
            self.i = line.no + 1
            if not stripped:
                nxt = self.peek()
                if nxt is not None and nxt.indent > indent:
                    result.append(self.node(nxt.indent))
                else:
                    result.append(None)
            elif _is_seq_item(stripped) or (_find_colon(stripped) >= 0 and stripped[0] not in "[{'\""):
                inner_indent = line.indent + 1 + (len(rest) - len(stripped))
                virtual = _Line(line.no, inner_indent, stripped, line.raw)
                result.append(self.node(inner_indent, virtual))
            else:
                result.append(self.value_after_indicator(stripped, indent, line))
            line = None
        return result

    def value_after_indicator(self, rest, indent, line):
        if rest[:1] in ("|", ">"):
            return self.block_scalar(rest, indent)
        if rest:
            value = _scalar(rest)
            # plain multi-line continuation
            if isinstance(value, str) and rest[0] not in "'\"[{":
                parts = [rest]
                while True:
                    nxt = self.peek()
                    if nxt is None or nxt.indent <= indent or _find_colon(nxt.text) >= 0 or _is_seq_item(nxt.text):
                        break
                    parts.append(nxt.text)
                    self.i = nxt.no + 1
                if len(parts) > 1:
                    return " ".join(p.strip() for p in parts)
            return value
        nxt = self.peek()
        if nxt is None:
            return None
        if nxt.indent > indent:
            return self.node(nxt.indent)
        if nxt.indent == indent and _is_seq_item(nxt.text) and not _is_seq_item(line.text):
            return self.sequence(indent)
        return None

    def block_scalar(self, header, indent):
        style = header[0]
        chomp = "clip"
        explicit = None
        for c in _strip_comment(header[1:]).strip():
            if c == "-":
                chomp = "strip"
            elif c == "+":
                chomp = "keep"
            elif c.isdigit():
                explicit = int(c)
        lines = []
        block_indent = indent + explicit if explicit else None
        j = self.i
        while j < len(self.raw):
            raw = self.raw[j]
            if raw.strip() == "":
                lines.append("")
                j += 1
                continue
            ind = len(raw) - len(raw.lstrip(" "))
            if block_indent is None:
                if ind <= indent:
                    break
                block_indent = ind
            if ind < block_indent:
                break
            lines.append(raw[block_indent:])
            j += 1
        self.i = j
        # trailing blank lines are subject to chomping
        trailing = 0
        while lines and lines[-1] == "":
            lines.pop()
            trailing += 1
        if style == "|":
            text = "\n".join(lines)
        else:
            out = []
            prev_blank = False
            for idx, ln in enumerate(lines):
                if ln == "":
                    out.append("\n")
                    prev_blank = True
                elif ln.startswith((" ", "\t")):
                    if out and not out[-1].endswith("\n"):
                        out.append("\n")
                    out.append(ln + "\n")
                    prev_blank = False
                else:
                    if out and not prev_blank and not out[-1].endswith("\n"):
                        out.append(" ")
                    out.append(ln)
                    prev_blank = False
            text = "".join(out).rstrip("\n") if out else ""
        if not lines:
            return "" if chomp != "keep" else "\n" * trailing
        if chomp == "strip":
            return text
        if chomp == "keep":
            return text + "\n" + "\n" * trailing
        return text + "\n"


def _is_seq_item(text):
    return text == "-" or text.startswith("- ")


def _key_str(key):
    if isinstance(key, bool):
        return "true" if key else "false"
    return str(key)


def load(source):
    """Parse a YAML string and return Python objects."""
    return _Parser(source).parse()
