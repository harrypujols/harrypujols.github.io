"""A CommonMark-flavoured Markdown renderer (standard library only).

Output mirrors markdown-it (the renderer Eleventy uses) with ``html: true``:

Blocks:  ATX + setext headings, paragraphs, block quotes, ordered and
         unordered lists (nested, tight/loose), fenced and indented code,
         thematic breaks, raw HTML blocks, GFM tables, link reference
         definitions.
Inline:  emphasis / strong (* and _), ~~strikethrough~~, `code`, links,
         images, reference links, <autolinks>, raw inline HTML, hard line
         breaks, backslash escapes, entities.
"""

import html
import re

__all__ = ["render"]

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

_ESCAPABLE = r"""!"#$%&'()*+,-./:;<=>?@[\]^_`{|}~"""
_ENTITY = re.compile(r"&(?:#[xX][0-9a-fA-F]{1,6}|#\d{1,7}|[A-Za-z][A-Za-z0-9]{1,31});")


def _esc(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _esc_keep_entities(text):
    out = []
    pos = 0
    for m in _ENTITY.finditer(text):
        out.append(_esc(text[pos:m.start()]))
        out.append(m.group())
        pos = m.end()
    out.append(_esc(text[pos:]))
    return "".join(out)


def _unescape_md(text):
    return re.sub(r"\\([%s])" % re.escape(_ESCAPABLE), r"\1", text)


def _normalize_url(url):
    url = _unescape_md(url.strip())
    if url.startswith("<") and url.endswith(">"):
        url = url[1:-1]
    url = html.unescape(url)
    from urllib.parse import quote
    return _esc(quote(url, safe="/:?#[]@!$&'()*+,;=%~-._"))


def _expand_tabs(line):
    if "\t" not in line:
        return line
    out = []
    col = 0
    for c in line:
        if c == "\t":
            spaces = 4 - (col % 4)
            out.append(" " * spaces)
            col += spaces
        else:
            out.append(c)
            col += 1
    return "".join(out)


def _indent_of(line):
    return len(line) - len(line.lstrip(" "))


def _label(s):
    return re.sub(r"\s+", " ", s.strip()).lower()


# ---------------------------------------------------------------------------
# block level
# ---------------------------------------------------------------------------

_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_HR = re.compile(r"^ {0,3}((?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})[ \t]*([^`]*?)[ \t]*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_BULLET = re.compile(r"^( {0,3})([-+*])( +|\t|$)(.*)$")
_ORDERED = re.compile(r"^( {0,3})(\d{1,9})([.)])( +|\t|$)(.*)$")
_QUOTE = re.compile(r"^ {0,3}> ?(.*)$")
_REFDEF = re.compile(
    r"""^ {0,3}\[((?:[^\]\\]|\\.)+)\]:[ \t]*\n?[ \t]*(<[^>\n]*>|\S+)"""
    r"""(?:[ \t]*\n?[ \t]*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'|\(((?:[^)\\]|\\.)*)\)))?[ \t]*$"""
)
_TABLE_SEP = re.compile(r"^ {0,3}\|?[ \t]*:?-+:?[ \t]*(\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")

_HTML_BLOCK_TAGS = (
    "address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|"
    "dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h1|h2|h3|h4|h5|h6|"
    "head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|"
    "param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul"
)
_HTML_START = [
    (re.compile(r"^ {0,3}<(script|pre|style|textarea)(?:\s|>|$)", re.I), re.compile(r"</(script|pre|style|textarea)>", re.I)),
    (re.compile(r"^ {0,3}<!--"), re.compile(r"-->")),
    (re.compile(r"^ {0,3}<\?"), re.compile(r"\?>")),
    (re.compile(r"^ {0,3}<![A-Za-z]"), re.compile(r">")),
    (re.compile(r"^ {0,3}<!\[CDATA\["), re.compile(r"\]\]>")),
    (re.compile(r"^ {0,3}</?(?:%s)(?:\s|/?>|$)" % _HTML_BLOCK_TAGS, re.I), None),
    (re.compile(r"^ {0,3}(?:<[A-Za-z][A-Za-z0-9-]*(?:\s+[A-Za-z_:][\w.:-]*(?:\s*=\s*(?:[^\s\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*\s*/?>|</[A-Za-z][A-Za-z0-9-]*\s*>)[ \t]*$"), None),
]


class _Doc:
    def __init__(self):
        self.refs = {}


def _html_block_kind(line, in_paragraph=False):
    for idx, (start, end) in enumerate(_HTML_START):
        if start.match(line):
            if idx == 6 and in_paragraph:
                return None  # type 7 cannot interrupt a paragraph
            return idx
    return None


def _backtick_run(text, i):
    """The run of backticks starting at text[i] (e.g. "``")."""
    rest = text[i:]
    return rest[:len(rest) - len(rest.lstrip("`"))]


def _starts_block(line):
    """True if `line` can interrupt a paragraph."""
    return bool(
        _ATX.match(line) or _HR.match(line) or _FENCE.match(line) or _QUOTE.match(line)
        or (_html_block_kind(line, True) is not None)
        or ((bm := _BULLET.match(line)) is not None and bm.group(4).strip())
        or ((om := _ORDERED.match(line)) is not None and om.group(2) == "1" and om.group(5).strip())
    )


def _split_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells, buf, i, in_code = [], [], 0, 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if c == "`":
            in_code = not in_code
        if c == "|" and not in_code:
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(c)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _parse_blocks(lines, doc):
    """Return a list of block nodes from a list of lines."""
    blocks = []
    i = 0
    n = len(lines)
    para = []

    def flush():
        if para:
            # link reference definitions at the start of a paragraph
            while True:
                consumed = False
                for k in range(1, min(len(para), 3) + 1):
                    chunk = "\n".join(para[:k])
                    m = _REFDEF.match(chunk)
                    if m:
                        key = _label(m.group(1))
                        title = next((g for g in m.group(3, 4, 5) if g is not None), None)
                        doc.refs.setdefault(key, (m.group(2), title))
                        del para[:k]
                        consumed = True
                        break
                if not consumed or not para:
                    break
            if para:
                text = "\n".join(l.lstrip() for l in para)
                blocks.append(("p", text.strip()))
            para.clear()

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            flush()
            i += 1
            continue

        # indented code (cannot interrupt a paragraph)
        if not para and _indent_of(line) >= 4:
            code = []
            while i < n and (_indent_of(lines[i]) >= 4 or not lines[i].strip()):
                code.append(lines[i][4:] if lines[i].strip() else "")
                i += 1
            while code and not code[-1].strip():
                code.pop()
            blocks.append(("code", "", "\n".join(code) + "\n"))
            continue

        m = _FENCE.match(line)
        if m and not (m.group(2)[0] == "`" and "`" in m.group(3)):
            flush()
            indent, fence, info = len(m.group(1)), m.group(2), m.group(3)
            close = re.compile(r"^ {0,3}%s{%d,}[ \t]*$" % (re.escape(fence[0]), len(fence)))
            code = []
            i += 1
            while i < n and not close.match(lines[i]):
                ln = lines[i]
                code.append(ln[min(indent, _indent_of(ln)):])
                i += 1
            i += 1
            blocks.append(("code", _unescape_md(html.unescape(info)), "\n".join(code) + ("\n" if code else "")))
            continue

        m = _ATX.match(line)
        if m:
            flush()
            blocks.append(("h", len(m.group(1)), (m.group(2) or "").strip()))
            i += 1
            continue

        # setext heading
        if para and _SETEXT.match(line) and _indent_of(line) < 4:
            level = 1 if line.strip()[0] == "=" else 2
            text = "\n".join(l.strip() for l in para)
            para.clear()
            blocks.append(("h", level, text))
            i += 1
            continue

        if _HR.match(line):
            flush()
            blocks.append(("hr",))
            i += 1
            continue

        kind = _html_block_kind(line, bool(para))
        if kind is not None:
            flush()
            end = _HTML_START[kind][1]
            chunk = []
            if end is None:
                while i < n and lines[i].strip():
                    chunk.append(lines[i])
                    i += 1
            else:
                while i < n:
                    chunk.append(lines[i])
                    i += 1
                    if end.search(chunk[-1]) and (len(chunk) > 1 or end.search(chunk[-1], _HTML_START[kind][0].match(chunk[-1]).end())):
                        break
            blocks.append(("html", "\n".join(chunk) + "\n"))
            continue

        m = _QUOTE.match(line)
        if m:
            flush()
            inner = []
            while i < n:
                qm = _QUOTE.match(lines[i])
                if qm:
                    inner.append(qm.group(1))
                elif lines[i].strip() and inner and inner[-1].strip() and not _starts_block(lines[i]):
                    inner.append(lines[i])  # lazy continuation
                else:
                    break
                i += 1
            blocks.append(("quote", _parse_blocks(inner, doc)))
            continue

        bm, om = _BULLET.match(line), _ORDERED.match(line)
        if bm or om:
            if para and not _starts_block(line):
                para.append(line)
                i += 1
                continue
            flush()
            i = _parse_list(lines, i, doc, blocks)
            continue

        # GFM table: header row followed by a delimiter row
        if not para and "|" in line and i + 1 < n and _TABLE_SEP.match(lines[i + 1]):
            header = _split_row(line)
            aligns = []
            for cell in _split_row(lines[i + 1]):
                cell = cell.strip()
                if cell.startswith(":") and cell.endswith(":"):
                    aligns.append("center")
                elif cell.endswith(":"):
                    aligns.append("right")
                elif cell.startswith(":"):
                    aligns.append("left")
                else:
                    aligns.append(None)
            if len(aligns) == len(header):
                i += 2
                rows = []
                while i < n and lines[i].strip() and not _starts_block(lines[i]):
                    cells = _split_row(lines[i])
                    cells = (cells + [""] * len(header))[:len(header)]
                    rows.append(cells)
                    i += 1
                blocks.append(("table", header, aligns, rows))
                continue

        para.append(line)
        i += 1

    flush()
    return blocks


def _parse_list(lines, i, doc, blocks):
    n = len(lines)
    first = lines[i]
    bm, om = _BULLET.match(first), _ORDERED.match(first)
    ordered = om is not None
    if om is not None:
        marker, start = om.group(3), int(om.group(2))
    elif bm is not None:
        marker, start = bm.group(2), None
    else:
        raise ValueError("_parse_list called on a line that is not a list item")
    items = []
    loose = False
    blank_between = False

    while i < n:
        line = lines[i]
        m = _ORDERED.match(line) if ordered else _BULLET.match(line)
        if not m or (m.group(3) if ordered else m.group(2)) != marker or _HR.match(line) and not ordered:
            break
        if ordered:
            lead, num, _, space, rest = m.groups()
            marker_width = len(lead) + len(num) + 1
        else:
            lead, _, space, rest = m.groups()
            marker_width = len(lead) + 1
        if not rest.strip():
            content_indent = marker_width + 1
            item_lines = [""]
        elif len(space) > 4:
            content_indent = marker_width + 1
            item_lines = [" " * (len(space) - 1) + rest]
        else:
            content_indent = marker_width + len(space)
            item_lines = [rest]
        if blank_between:
            loose = True
        i += 1
        saw_blank = False
        while i < n:
            ln = lines[i]
            if not ln.strip():
                item_lines.append("")
                saw_blank = True
                i += 1
                continue
            if _indent_of(ln) >= content_indent:
                if saw_blank and any(l.strip() for l in item_lines):
                    loose = True  # blank line between blocks inside an item
                item_lines.append(ln[content_indent:])
                saw_blank = False
                i += 1
                continue
            if not saw_blank and not _starts_block(ln) and not (_BULLET.match(ln) or _ORDERED.match(ln)):
                item_lines.append(ln.strip())  # lazy continuation
                i += 1
                continue
            break
        # trailing blanks belong between items
        trailing = 0
        while item_lines and not item_lines[-1].strip():
            item_lines.pop()
            trailing += 1
        blank_between = trailing > 0
        children = _parse_blocks(item_lines, doc)
        items.append(children)
        if blank_between:
            nxt = lines[i] if i < n else ""
            nm = _ORDERED.match(nxt) if ordered else _BULLET.match(nxt)
            if not nm:
                break
    blocks.append(("ol" if ordered else "ul", start, items, not loose))
    return i


# ---------------------------------------------------------------------------
# inline level
# ---------------------------------------------------------------------------

_INLINE_HTML = re.compile(
    r"<(?:[A-Za-z][A-Za-z0-9-]*(?:\s+[A-Za-z_:][\w.:-]*(?:\s*=\s*(?:[^\s\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*\s*/?"
    r"|/[A-Za-z][A-Za-z0-9-]*\s*|!--(?:(?!--).)*?--|\?.*?\?|![A-Za-z][^>]*|!\[CDATA\[.*?\]\])>",
    re.S,
)
_AUTOLINK = re.compile(r"<([A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*)>")
_EMAIL = re.compile(r"<([A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*)>")
_LINK_DEST = re.compile(
    r"""\(\s*(<[^<>\n]*>|(?:[^\s()\\]|\\.|\((?:[^\s()\\]|\\.)*\))*)"""
    r"""(?:\s+(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'|\(((?:[^()\\]|\\.)*)\)))?\s*\)""",
    re.S,
)


class _Inline:
    def __init__(self, doc):
        self.doc = doc
        self.slots = []

    def stash(self, html_text):
        self.slots.append(html_text)
        return "\x00%d\x00" % (len(self.slots) - 1)

    def restore(self, text):
        prev = None
        while prev != text:
            prev = text
            text = re.sub(r"\x00(\d+)\x00", lambda m: self.slots[int(m.group(1))], text)
        return text

    def render(self, text):
        out = self.restore(self.emphasis(self.tokens(text)))
        return out

    def find_bracket_end(self, text, start):
        depth = 0
        i = start
        while i < len(text):
            c = text[i]
            if c == "\\":
                i += 2
                continue
            if c == "`":
                run = _backtick_run(text, i)
                close = text.find(run, i + len(run))
                if close >= 0:
                    i = close + len(run)
                    continue
            if c == "[":
                depth += 1
            elif c == "]":
                depth -= 1
                if depth == 0:
                    return i
            i += 1
        return -1

    def tokens(self, text):
        """First pass: code spans, escapes, links, html, breaks -> placeholders."""
        out = []
        i = 0
        n = len(text)
        while i < n:
            c = text[i]
            if c == "\\" and i + 1 < n:
                nxt = text[i + 1]
                if nxt == "\n":
                    out.append(self.stash("<br>\n"))
                    i += 2
                    continue
                if nxt in _ESCAPABLE:
                    out.append(self.stash(_esc(nxt)))
                    i += 2
                    continue
            if c == "`":
                run = _backtick_run(text, i)
                j = i + len(run)
                close = None
                while True:
                    k = text.find(run, j)
                    if k < 0:
                        break
                    if text[k + len(run):k + len(run) + 1] != "`" and (k == 0 or text[k - 1] != "`"):
                        close = k
                        break
                    j = k + 1
                    while j < n and text[j] == "`":
                        j += 1
                if close is not None:
                    code = text[i + len(run):close].replace("\n", " ")
                    if len(code) > 2 and code[0] == " " and code[-1] == " " and code.strip():
                        code = code[1:-1]
                    out.append(self.stash("<code>%s</code>" % _esc(code)))
                    i = close + len(run)
                    continue
                out.append(self.stash(run))
                i += len(run)
                continue
            if c == "<":
                m = _AUTOLINK.match(text, i)
                if m:
                    url = m.group(1)
                    out.append(self.stash('<a href="%s">%s</a>' % (_normalize_url(url), _esc(url))))
                    i = m.end()
                    continue
                m = _EMAIL.match(text, i)
                if m:
                    addr = m.group(1)
                    out.append(self.stash('<a href="mailto:%s">%s</a>' % (_esc(addr), _esc(addr))))
                    i = m.end()
                    continue
                m = _INLINE_HTML.match(text, i)
                if m:
                    out.append(self.stash(m.group()))
                    i = m.end()
                    continue
            if c == "&":
                m = _ENTITY.match(text, i)
                if m:
                    decoded = html.unescape(m.group())
                    out.append(self.stash(_esc(decoded) if decoded != m.group() else "&amp;" + m.group()[1:]))
                    i = m.end()
                    continue
            if c == "!" and text[i + 1:i + 2] == "[" or c == "[":
                is_img = c == "!"
                bstart = i + 1 if is_img else i
                bend = self.find_bracket_end(text, bstart)
                if bend > 0:
                    label = text[bstart + 1:bend]
                    rest = text[bend + 1:]
                    href = title = None
                    consumed = 0
                    m = _LINK_DEST.match(rest)
                    if m:
                        href = m.group(1)
                        title = next((g for g in m.group(2, 3, 4) if g is not None), None)
                        consumed = m.end()
                    else:
                        rm = re.match(r"\[((?:[^\]\\]|\\.)*)\]", rest)
                        key = None
                        if rm:
                            key = _label(rm.group(1) or label)
                            if key in self.doc.refs:
                                consumed = rm.end()
                            else:
                                key = None
                        if key is None and _label(label) in self.doc.refs:
                            key = _label(label)
                            consumed = 0
                        if key is not None:
                            href, title = self.doc.refs[key]
                    if href is not None:
                        title_attr = ' title="%s"' % _esc_keep_entities(_unescape_md(title)) if title is not None else ""
                        if is_img:
                            alt = re.sub(r"<[^>]*>", "", self.restore(self.emphasis(self.tokens(label))))
                            alt = html.unescape(alt)
                            out.append(self.stash('<img src="%s" alt="%s"%s>' % (_normalize_url(href), _esc(alt), title_attr)))
                        else:
                            inner = self.restore(self.emphasis(self.tokens(label)))
                            out.append(self.stash('<a href="%s"%s>%s</a>' % (_normalize_url(href), title_attr, inner)))
                        i = bend + 1 + consumed
                        continue
            if c == "\n":
                # hard break: two+ trailing spaces
                trailing = 0
                while out and out[-1] == " ":
                    out.pop()
                    trailing += 1
                out.append(self.stash("<br>\n") if trailing >= 2 else "\n")
                i += 1
                while i < n and text[i] == " ":
                    i += 1
                continue
            out.append(c)
            i += 1
        return "".join(out)

    def emphasis(self, text):
        # escape what is left (placeholders use \x00 so they survive)
        text = _esc(text)
        text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<s>\1</s>", text, flags=re.S)
        for _ in range(3):
            prev = text
            text = re.sub(r"\*\*\*(?=\S)(.+?)(?<=\S)\*\*\*", r"<em><strong>\1</strong></em>", text, flags=re.S)
            text = re.sub(r"(?<![\w])___(?=\S)(.+?)(?<=\S)___(?![\w])", r"<em><strong>\1</strong></em>", text, flags=re.S)
            text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", text, flags=re.S)
            text = re.sub(r"(?<![\w])__(?=\S)(.+?)(?<=\S)__(?![\w])", r"<strong>\1</strong>", text, flags=re.S)
            text = re.sub(r"\*(?=[^\s*])(.+?)(?<=[^\s*])\*", r"<em>\1</em>", text, flags=re.S)
            text = re.sub(r"(?<![\w])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w])", r"<em>\1</em>", text, flags=re.S)
            if text == prev:
                break
        return text


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------

def _render_blocks(blocks, doc, tight=False):
    out = []
    for b in blocks:
        kind = b[0]
        if kind == "p":
            inner = _Inline(doc).render(b[1])
            out.append(inner + "\n" if tight else "<p>%s</p>\n" % inner)
        elif kind == "h":
            out.append("<h%d>%s</h%d>\n" % (b[1], _Inline(doc).render(b[2]), b[1]))
        elif kind == "hr":
            out.append("<hr>\n")
        elif kind == "code":
            info = b[1].split()[0] if b[1].strip() else ""
            cls = ' class="language-%s"' % _esc(info) if info else ""
            out.append("<pre><code%s>%s</code></pre>\n" % (cls, _esc(b[2])))
        elif kind == "html":
            out.append(b[1])
        elif kind == "quote":
            out.append("<blockquote>\n%s</blockquote>\n" % _render_blocks(b[1], doc))
        elif kind in ("ul", "ol"):
            _, start, items, is_tight = b
            attrs = ' start="%d"' % start if kind == "ol" and start not in (None, 1) else ""
            out.append("<%s%s>\n" % (kind, attrs))
            for children in items:
                body = _render_blocks(children, doc, tight=is_tight)
                if is_tight:
                    if not children:
                        out.append("<li></li>\n")
                        continue
                    # markdown-it: <li>text</li> or <li>text\n<ul>...</ul>\n</li>
                    if children[0][0] == "p" and len(children) == 1:
                        out.append("<li>%s</li>\n" % body.rstrip("\n"))
                    elif children[0][0] == "p":
                        out.append("<li>%s</li>\n" % body)
                    else:
                        out.append("<li>\n%s</li>\n" % body)
                else:
                    out.append("<li>\n%s</li>\n" % body if children else "<li></li>\n")
            out.append("</%s>\n" % kind)
        elif kind == "table":
            _, header, aligns, rows = b
            def cell(tag, text, align):
                style = ' style="text-align:%s"' % align if align else ""
                return "<%s%s>%s</%s>\n" % (tag, style, _Inline(doc).render(text), tag)
            out.append("<table>\n<thead>\n<tr>\n")
            out.extend(cell("th", h, a) for h, a in zip(header, aligns))
            out.append("</tr>\n</thead>\n")
            if rows:
                out.append("<tbody>\n")
                for row in rows:
                    out.append("<tr>\n")
                    out.extend(cell("td", c, a) for c, a in zip(row, aligns))
                    out.append("</tr>\n")
                out.append("</tbody>\n")
            out.append("</table>\n")
    return "".join(out)


def render(source):
    """Render Markdown source to HTML."""
    text = source.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "�")
    lines = [_expand_tabs(l) for l in text.split("\n")]
    doc = _Doc()
    # inline rendering happens after the whole parse, so forward references work
    blocks = _parse_blocks(lines, doc)
    return _render_blocks(blocks, doc)
