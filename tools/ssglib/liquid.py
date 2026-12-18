"""A Liquid-compatible template engine (standard library only).

Supported syntax
----------------
Output:   {{ expression | filter: arg, key: value }}
Tags:     if / elsif / else / endif, unless, case / when, for (limit, offset,
          reversed, ranges, else, forloop.*), break, continue, assign,
          capture, increment, decrement, cycle, comment, raw,
          include, render (with / for / as / key: value), echo, liquid
Control:  {{- -}} and {%- -%} whitespace trimming

Truthiness follows Liquid: only ``nil`` and ``false`` are falsy.
"""

import datetime
import html
import json
import math
import operator
import os
import re
import urllib.parse
from typing import Any, Callable, Dict

__all__ = ["Environment", "LiquidError", "Lazy"]


class LiquidError(Exception):
    pass


class Lazy:
    """A value computed on first access (e.g. a page's rendered content)."""

    def __init__(self, fn):
        self.fn = fn
        self.done = False
        self.value = None

    def get(self):
        if not self.done:
            self.value = self.fn()
            self.done = True
        return self.value


class _Empty:
    """The special ``empty`` / ``blank`` literal."""

    def __init__(self, blank=False):
        self.blank = blank

    def matches(self, other):
        other = _unlazy(other)
        if other is None:
            return self.blank
        if isinstance(other, str):
            return other.strip() == "" if self.blank else other == ""
        if isinstance(other, (list, tuple, dict)):
            return len(other) == 0
        if other is False:
            return self.blank
        return False


EMPTY = _Empty()
BLANK = _Empty(blank=True)


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


def _unlazy(v):
    return v.get() if isinstance(v, Lazy) else v


def truthy(v):
    v = _unlazy(v)
    return v is not None and v is not False


def to_str(v):
    v = _unlazy(v)
    if v is None:
        return ""
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e16:
        return "%d.0" % v
    if isinstance(v, (list, tuple)):
        return "".join(to_str(x) for x in v)
    if isinstance(v, dict):
        return json.dumps(v, default=str)
    if isinstance(v, datetime.datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    return str(v)


# ---------------------------------------------------------------------------
# Expression lexer / parser
# ---------------------------------------------------------------------------

_TOKEN = re.compile(
    r"""\s*(?:
      (?P<str>"[^"]*"|'[^']*')
    | (?P<num>-?\d+\.\d+|-?\d+)
    | (?P<range>\.\.)
    | (?P<op>==|!=|<>|<=|>=|<|>)
    | (?P<punct>[|:,\[\]().=])
    | (?P<id>[A-Za-z_][\w-]*\??)
    )""",
    re.X,
)


def _tokenize(src):
    tokens = []
    pos = 0
    src = src.strip()
    while pos < len(src):
        m = _TOKEN.match(src, pos)
        if not m or m.end() == pos:
            raise LiquidError("Cannot parse expression near %r in %r" % (src[pos:], src))
        kind = m.lastgroup  # every alternative in _TOKEN is a named group
        tokens.append((kind, m.group(kind or 0)))
        pos = m.end()
        while pos < len(src) and src[pos].isspace():
            pos += 1
    return tokens


class _Expr:
    def __init__(self, src):
        self.src = src
        self.toks = _tokenize(src)
        self.i = 0

    def peek(self, offset=0):
        j = self.i + offset
        return self.toks[j] if j < len(self.toks) else (None, None)

    def take(self, kind=None, value=None):
        tok = self.peek()
        if tok[0] is None or (kind and tok[0] != kind) or (value is not None and tok[1] != value):
            raise LiquidError("Unexpected %r in expression %r" % (tok[1], self.src))
        self.i += 1
        return tok

    def at(self, kind, value=None):
        tok = self.peek()
        return tok[0] == kind and (value is None or tok[1] == value)

    def done(self):
        return self.i >= len(self.toks)

    def expect_end(self):
        if not self.done():
            raise LiquidError("Unexpected %r in expression %r" % (self.peek()[1], self.src))

    # primary := literal | range | path
    def primary(self):
        kind, val = self.peek()
        if kind == "str":
            self.i += 1
            s = val[1:-1]
            return lambda ctx: s
        if kind == "num":
            self.i += 1
            n = float(val) if "." in val else int(val)
            return lambda ctx: n
        if kind == "punct" and val == "(":
            self.i += 1
            lo = self.primary()
            self.take("range")
            hi = self.primary()
            self.take("punct", ")")
            return lambda ctx: list(range(_to_int(lo(ctx)), _to_int(hi(ctx)) + 1))
        if kind == "punct" and val == "[":
            # [ "key" ] at the start of a path (e.g. ["my var"])
            self.i += 1
            key = self.filtered()
            self.take("punct", "]")
            return self.path_tail(lambda ctx: ctx.resolve(to_str(key(ctx))))
        if kind == "id":
            self.i += 1
            if val in ("true", "false"):
                b = val == "true"
                if not self.at("punct", ".") and not self.at("punct", "["):
                    return lambda ctx: b
            if val in ("nil", "null") and not self.at("punct", "."):
                return lambda ctx: None
            if val == "empty" and not self.at("punct", "."):
                return lambda ctx: EMPTY
            if val == "blank" and not self.at("punct", "."):
                return lambda ctx: BLANK
            return self.path_tail(lambda ctx, name=val: ctx.resolve(name))
        raise LiquidError("Unexpected %r in expression %r" % (val, self.src))

    def path_tail(self, base):
        getter = base
        while True:
            if self.at("punct", "."):
                self.i += 1
                _, name = self.take("id")
                getter = (lambda g, n: lambda ctx: _prop(g(ctx), n))(getter, name)
            elif self.at("punct", "["):
                self.i += 1
                key = self.filtered()
                self.take("punct", "]")
                getter = (lambda g, k: lambda ctx: _prop(g(ctx), k(ctx)))(getter, key)
            else:
                return getter

    # filtered := primary ('|' name (':' args)?)*
    def filtered(self):
        value = self.primary()
        filters = []
        while self.at("punct", "|"):
            self.i += 1
            _, name = self.take("id")
            args, kwargs = [], {}
            if self.at("punct", ":"):
                self.i += 1
                while True:
                    if self.peek()[0] == "id" and self.peek(1) == ("punct", ":"):
                        _, k = self.take("id")
                        self.take("punct", ":")
                        kwargs[k] = self.primary()
                    else:
                        args.append(self.primary())
                    if self.at("punct", ","):
                        self.i += 1
                        continue
                    break
            filters.append((name, args, kwargs))
        if not filters:
            return value

        def run(ctx):
            v = value(ctx)
            for name, args, kwargs in filters:
                fn = ctx.env.filters.get(name)
                if fn is None:
                    raise LiquidError("Unknown filter %r" % name)
                v = fn(_unlazy(v), *[_unlazy(a(ctx)) for a in args],
                       **{k: _unlazy(a(ctx)) for k, a in kwargs.items()})
            return v

        return run

    # condition := comparison (('and'|'or') condition)?   (right associative)
    def condition(self):
        left = self.comparison()
        if self.at("id", "and") or self.at("id", "or"):
            _, op = self.take()
            right = self.condition()
            if op == "and":
                return lambda ctx: truthy(left(ctx)) and truthy(right(ctx))
            return lambda ctx: truthy(left(ctx)) or truthy(right(ctx))
        return left

    def comparison(self):
        left = self.filtered()
        if self.at("op") or self.at("id", "contains"):
            _, op = self.take()
            right = self.filtered()
            return lambda ctx: _compare(op, left(ctx), right(ctx))
        return left


def _to_int(v):
    v = _unlazy(v)
    if v is None:
        return 0
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _prop(obj, key):
    obj = _unlazy(obj)
    key = _unlazy(key)
    if obj is None:
        return None
    if isinstance(obj, dict):
        if key in obj:
            return _unlazy(obj[key])
        if key == "size":
            return len(obj)
        return None
    if isinstance(obj, (list, tuple, str)):
        if isinstance(key, (int, float)) and not isinstance(key, bool):
            k = int(key)
            if isinstance(obj, str):
                return None
            return _unlazy(obj[k]) if -len(obj) <= k < len(obj) else None
        if key == "size":
            return len(obj)
        if key == "first":
            return _unlazy(obj[0]) if obj and not isinstance(obj, str) else None
        if key == "last":
            return _unlazy(obj[-1]) if obj and not isinstance(obj, str) else None
        return None
    if isinstance(key, str) and not key.startswith("_"):
        return getattr(obj, key, None)
    return None


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        try:
            return float(v) if "." in v else int(v)
        except ValueError:
            return None
    return None


# Callable[..., Any]: values of any type are compared; a TypeError means "false"
_ORDER: Dict[str, Callable[..., Any]] = {"<": operator.lt, ">": operator.gt, "<=": operator.le, ">=": operator.ge}


def _compare(op, a, b):
    a, b = _unlazy(a), _unlazy(b)
    if op == "contains":
        if a is None:
            return False
        if isinstance(a, str):
            return to_str(b) in a
        if isinstance(a, (list, tuple, dict)):
            return b in a
        return False
    if isinstance(b, _Empty) or isinstance(a, _Empty):
        if isinstance(b, _Empty):
            eq = b.matches(a)
        else:
            assert isinstance(a, _Empty)
            eq = a.matches(b)
        return eq if op == "==" else (not eq if op in ("!=", "<>") else False)
    if op == "==":
        return a == b
    if op in ("!=", "<>"):
        return a != b
    try:
        if isinstance(a, str) and isinstance(b, str):
            pass
        elif _num(a) is not None and _num(b) is not None and not (isinstance(a, str) or isinstance(b, str)):
            a, b = _num(a), _num(b)
        if op in _ORDER:
            return _ORDER[op](a, b)
    except TypeError:
        return False
    raise LiquidError("Unknown operator %r" % op)


def compile_expr(src):
    p = _Expr(src)
    fn = p.filtered()
    p.expect_end()
    return fn


def compile_condition(src):
    p = _Expr(src)
    fn = p.condition()
    p.expect_end()
    return fn


# ---------------------------------------------------------------------------
# Template lexer
# ---------------------------------------------------------------------------

_MARKUP = re.compile(r"\{\{-?|\{%-?")


def _lex(source, name):
    """Split source into ("text", s) / ("out", expr) / ("tag", name, markup)."""
    tokens = []
    pos = 0
    trim_next = False
    n = len(source)
    while pos < n:
        m = _MARKUP.search(source, pos)
        if not m:
            text = source[pos:]
            tokens.append(["text", text.lstrip() if trim_next else text])
            break
        text = source[pos:m.start()]
        if trim_next:
            text = text.lstrip()
        if m.group().endswith("-"):
            text = text.rstrip()
        if text:
            tokens.append(["text", text])
        is_out = m.group().startswith("{{")
        closer = "}}" if is_out else "%}"
        end = source.find(closer, m.end())
        if end < 0:
            raise LiquidError("%s: unclosed %r" % (name, m.group()))
        inner = source[m.end():end]
        trim_next = inner.endswith("-")
        if trim_next:
            inner = inner[:-1]
        pos = end + 2
        if is_out:
            tokens.append(["out", inner.strip()])
            continue
        parts = inner.split(None, 1)
        tag = parts[0] if parts else ""
        markup = parts[1].strip() if len(parts) > 1 else ""
        if tag == "raw":
            close = re.compile(r"\{%-?\s*endraw\s*-?%\}")
            cm = close.search(source, pos)
            if not cm:
                raise LiquidError("%s: unclosed raw tag" % name)
            raw = source[pos:cm.start()]
            tokens.append(["text", raw])
            pos = cm.end()
            trim_next = cm.group().rstrip("}%").endswith("-")
            continue
        if tag == "comment":
            close = re.compile(r"\{%-?\s*endcomment\s*-?%\}")
            cm = close.search(source, pos)
            if not cm:
                raise LiquidError("%s: unclosed comment tag" % name)
            pos = cm.end()
            trim_next = cm.group().rstrip("}%").endswith("-")
            continue
        if tag.startswith("#"):
            continue  # inline comment {% # note %}
        tokens.append(["tag", tag, markup])
    return tokens


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------

class _Text:
    __slots__ = ("text",)

    def __init__(self, text):
        self.text = text

    def render(self, ctx, out):
        out.append(self.text)


class _Output:
    __slots__ = ("expr",)

    def __init__(self, markup):
        self.expr = compile_expr(markup) if markup else (lambda ctx: "")

    def render(self, ctx, out):
        out.append(to_str(self.expr(ctx)))


class _Block:
    __slots__ = ("nodes",)

    def __init__(self, nodes):
        self.nodes = nodes

    def render(self, ctx, out):
        for node in self.nodes:
            node.render(ctx, out)


class _If:
    def __init__(self, branches, else_block, negate_first=False):
        self.branches = branches  # [(cond, block)]
        self.else_block = else_block
        self.negate_first = negate_first

    def render(self, ctx, out):
        for idx, (cond, block) in enumerate(self.branches):
            result = truthy(cond(ctx))
            if idx == 0 and self.negate_first:
                result = not result
            if result:
                block.render(ctx, out)
                return
        if self.else_block:
            self.else_block.render(ctx, out)


class _Case:
    def __init__(self, subject, whens, else_block):
        self.subject = subject
        self.whens = whens  # [([values], block)]
        self.else_block = else_block

    def render(self, ctx, out):
        value = _unlazy(self.subject(ctx))
        matched = False
        for values, block in self.whens:
            if any(_compare("==", value, v(ctx)) for v in values):
                block.render(ctx, out)
                matched = True
        if not matched and self.else_block:
            self.else_block.render(ctx, out)


_FOR = re.compile(r"^([\w-]+)\s+in\s+(.+?)((?:\s+(?:reversed|limit:\s*\S+|offset:\s*\S+))*)\s*$")


class _For:
    def __init__(self, markup, body, else_block):
        m = _FOR.match(markup)
        if not m:
            raise LiquidError("Invalid for loop: %r" % markup)
        self.var = m.group(1)
        self.iterable = compile_expr(m.group(2))
        opts = m.group(3) or ""
        self.reversed = "reversed" in opts.split()
        lm = re.search(r"limit:\s*(\S+)", opts)
        om = re.search(r"offset:\s*(\S+)", opts)
        self.limit = compile_expr(lm.group(1)) if lm else None
        self.offset = compile_expr(om.group(1)) if om else None
        self.body = body
        self.else_block = else_block

    def render(self, ctx, out):
        items = _unlazy(self.iterable(ctx))
        if items is None or items is False:
            items = []
        elif isinstance(items, dict):
            items = [[k, v] for k, v in items.items()]
        elif isinstance(items, str):
            items = [items] if items else []
        elif not isinstance(items, (list, tuple)):
            items = list(items)
        items = list(items)
        if self.offset is not None:
            items = items[_to_int(self.offset(ctx)):]
        if self.limit is not None:
            items = items[:_to_int(self.limit(ctx))]
        if self.reversed:
            items.reverse()
        if not items:
            if self.else_block:
                self.else_block.render(ctx, out)
            return
        length = len(items)
        parent = ctx.resolve("forloop")
        ctx.push({})
        try:
            for i, item in enumerate(items):
                ctx.scopes[-1][self.var] = _unlazy(item)
                ctx.scopes[-1]["forloop"] = {
                    "index": i + 1, "index0": i, "rindex": length - i, "rindex0": length - i - 1,
                    "first": i == 0, "last": i == length - 1, "length": length, "parentloop": parent,
                }
                try:
                    self.body.render(ctx, out)
                except _Continue:
                    continue
                except _Break:
                    break
        finally:
            ctx.pop()


class _Assign:
    def __init__(self, markup):
        name, eq, expr = markup.partition("=")
        if not eq:
            raise LiquidError("Invalid assign: %r" % markup)
        self.name = name.strip()
        self.expr = compile_expr(expr)

    def render(self, ctx, out):
        ctx.assign(self.name, self.expr(ctx))


class _Capture:
    def __init__(self, name, body):
        self.name = name.strip().strip("'\"")
        self.body = body

    def render(self, ctx, out):
        buf = []
        self.body.render(ctx, buf)
        ctx.assign(self.name, "".join(buf))


class _Counter:
    def __init__(self, name, step):
        self.name = name.strip()
        self.step = step

    def render(self, ctx, out):
        counters = ctx.registers.setdefault("counters", {})
        value = counters.get(self.name, 0)
        if self.step > 0:
            out.append(str(value))
            counters[self.name] = value + 1
        else:
            counters[self.name] = value - 1
            out.append(str(value - 1))


class _Cycle:
    def __init__(self, markup):
        group = None
        if re.match(r"^\s*('[^']*'|\"[^\"]*\"|[\w-]+)\s*:", markup):
            g, _, markup = markup.partition(":")
            group = g.strip()
        self.values = [compile_expr(v) for v in _split_args(markup)]
        self.key = group or markup

    def render(self, ctx, out):
        cycles = ctx.registers.setdefault("cycles", {})
        idx = cycles.get(self.key, 0)
        out.append(to_str(self.values[idx % len(self.values)](ctx)))
        cycles[self.key] = idx + 1


class _Signal:
    def __init__(self, exc):
        self.exc = exc

    def render(self, ctx, out):
        raise self.exc()


_PARTIAL = re.compile(
    r"""^\s*(?P<name>'[^']*'|"[^"]*"|[^\s,]+)
        (?:\s+(?P<mode>with|for)\s+(?P<obj>[^\s,]+)(?:\s+as\s+(?P<alias>[\w-]+))?)?
        \s*,?\s*(?P<args>.*)$""",
    re.X | re.S,
)


def _split_args(text):
    """Split on commas that are outside quotes."""
    parts, buf, quote = [], [], None
    for c in text:
        if quote:
            buf.append(c)
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
            buf.append(c)
        elif c == ",":
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(c)
    if "".join(buf).strip():
        parts.append("".join(buf).strip())
    return parts


class _Partial:
    def __init__(self, markup, isolated):
        m = _PARTIAL.match(markup)
        if not m:
            raise LiquidError("Invalid include: %r" % markup)
        raw = m.group("name")
        if raw[0] in "'\"":
            self.name_literal = raw[1:-1]
            self.name_expr = None
        else:
            self.name_literal = raw
            self.name_expr = compile_expr(raw) if re.match(r"^[A-Za-z_][\w.-]*$", raw) else None
        self.mode = m.group("mode")
        self.obj = compile_expr(m.group("obj")) if m.group("obj") else None
        self.alias = m.group("alias")
        self.kwargs = []
        for part in _split_args(m.group("args") or ""):
            k, sep, v = part.partition(":")
            if not sep:
                raise LiquidError("Invalid include argument %r" % part)
            self.kwargs.append((k.strip(), compile_expr(v)))
        self.isolated = isolated

    def template_name(self, ctx):
        if self.name_expr is not None:
            v = _unlazy(self.name_expr(ctx))
            if isinstance(v, str) and v:
                return v
        return self.name_literal

    def render(self, ctx, out):
        name = self.template_name(ctx)
        template = ctx.env.get_partial(name)
        alias = self.alias or os.path.splitext(os.path.basename(name))[0]
        scope = {k: expr(ctx) for k, expr in self.kwargs}
        sub = ctx.isolated() if self.isolated else ctx
        if self.mode == "for" and self.obj is not None:
            items = _unlazy(self.obj(ctx))
            items = items if isinstance(items, (list, tuple)) else [items]
            for i, item in enumerate(items):
                s = dict(scope)
                s[alias] = item
                s["forloop"] = {"index": i + 1, "index0": i, "first": i == 0, "last": i == len(items) - 1, "length": len(items)}
                sub.push(s)
                try:
                    template.root.render(sub, out)
                finally:
                    sub.pop()
            return
        if self.obj is not None:
            scope[alias] = self.obj(ctx)
        if self.isolated:
            sub.push(scope)
            template.root.render(sub, out)
        else:
            # include shares the caller's scope (assigns leak out, like Liquid)
            ctx.push(scope)
            try:
                template.root.render(ctx, out)
            finally:
                ctx.pop()


class _Echo:
    def __init__(self, markup):
        self.out = _Output(markup)

    def render(self, ctx, out):
        self.out.render(ctx, out)


# ---------------------------------------------------------------------------
# Parser (token stream -> node tree)
# ---------------------------------------------------------------------------

class _Parser:
    def __init__(self, tokens, name):
        self.tokens = tokens
        self.i = 0
        self.name = name

    def parse(self, until=()):
        nodes = []
        while self.i < len(self.tokens):
            tok = self.tokens[self.i]
            self.i += 1
            kind = tok[0]
            if kind == "text":
                nodes.append(_Text(tok[1]))
            elif kind == "out":
                nodes.append(self.wrap(_Output, tok[1]))
            else:
                tag, markup = tok[1], tok[2]
                if tag in until:
                    return _Block(nodes), tag, markup
                nodes.append(self.tag(tag, markup))
        if until:
            raise LiquidError("%s: missing {%% %s %%}" % (self.name, until[-1]))
        return _Block(nodes), None, None

    def wrap(self, cls, *args):
        try:
            return cls(*args)
        except LiquidError as e:
            raise LiquidError("%s: %s" % (self.name, e))

    def tag(self, tag, markup):
        if tag in ("if", "unless"):
            end = "end" + tag
            branches = []
            cond = markup
            else_block = None
            while True:
                block, t, m = self.parse(("elsif", "else", end))
                branches.append((self.wrap(compile_condition, cond), block))
                if t == "elsif":
                    cond = m
                    continue
                if t == "else":
                    else_block, _, _ = self.parse((end,))
                break
            return _If(branches, else_block, negate_first=(tag == "unless"))
        if tag == "case":
            subject = self.wrap(compile_expr, markup)
            _, t, m = self.parse(("when", "else", "endcase"))
            whens, else_block = [], None
            while t == "when":
                values = [self.wrap(compile_expr, v) for v in re.split(r"\s*,\s*|\s+or\s+", (m or "").strip())]
                block, t, m2 = self.parse(("when", "else", "endcase"))
                whens.append((values, block))
                m = m2
            if t == "else":
                else_block, _, _ = self.parse(("endcase",))
            return _Case(subject, whens, else_block)
        if tag == "for":
            body, t, _ = self.parse(("else", "endfor"))
            else_block = None
            if t == "else":
                else_block, _, _ = self.parse(("endfor",))
            return self.wrap(_For, markup, body, else_block)
        if tag == "capture":
            body, _, _ = self.parse(("endcapture",))
            return _Capture(markup, body)
        if tag == "assign":
            return self.wrap(_Assign, markup)
        if tag == "increment":
            return _Counter(markup, 1)
        if tag == "decrement":
            return _Counter(markup, -1)
        if tag == "cycle":
            return self.wrap(_Cycle, markup)
        if tag == "break":
            return _Signal(_Break)
        if tag == "continue":
            return _Signal(_Continue)
        if tag == "include":
            return self.wrap(_Partial, markup, False)
        if tag == "render":
            return self.wrap(_Partial, markup, True)
        if tag == "echo":
            return self.wrap(_Echo, markup)
        if tag == "liquid":
            lines = [ln.strip() for ln in markup.splitlines() if ln.strip()]
            src = "".join(("{{ %s }}" % ln[5:]) if ln.startswith("echo ") else ("{%% %s %%}" % ln) for ln in lines)
            sub = _Parser(_lex(src, self.name), self.name)
            block, _, _ = sub.parse()
            return block
        raise LiquidError("%s: unknown tag {%% %s %%}" % (self.name, tag))


class Template:
    def __init__(self, source, env, name="<string>"):
        self.env = env
        self.name = name
        self.root, _, _ = _Parser(_lex(source, name), name).parse()

    def render(self, data=None, registers=None):
        ctx = Context(self.env, data or {}, registers)
        out = []
        try:
            self.root.render(ctx, out)
        except (_Break, _Continue):
            pass
        return "".join(out)


class Context:
    def __init__(self, env, data, registers=None):
        self.env = env
        self.globals = env.globals
        self.scopes = [data]
        self.registers = registers if registers is not None else {}

    def resolve(self, name):
        for scope in reversed(self.scopes):
            if name in scope:
                return _unlazy(scope[name])
        if name in self.globals:
            return _unlazy(self.globals[name])
        return None

    def assign(self, name, value):
        # assigns go to the outermost (template-level) scope, like Liquid
        self.scopes[0][name] = value

    def push(self, scope):
        self.scopes.append(scope)

    def pop(self):
        self.scopes.pop()

    def isolated(self):
        return Context(self.env, {}, self.registers)


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------

def _as_list(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [_unlazy(x) for x in v]
    if isinstance(v, dict):
        return [v]
    return [v]


def _number(v, default=0):
    v = _unlazy(v)
    if isinstance(v, bool):
        return default
    if isinstance(v, (int, float)):
        return v
    try:
        s = str(v).strip()
        return float(s) if "." in s or "e" in s.lower() else int(s)
    except (TypeError, ValueError):
        return default


def to_date(v):
    if isinstance(v, datetime.datetime):
        return v
    if isinstance(v, datetime.date):
        return datetime.datetime(v.year, v.month, v.day)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return datetime.datetime.fromtimestamp(v)
    if isinstance(v, str):
        s = v.strip()
        if s.lower() in ("now", "today"):
            return datetime.datetime.now()
        for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z",
                    "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.datetime.strptime(s, fmt)
            except ValueError:
                continue
        try:
            return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _f_date(v, fmt=None):
    d = to_date(v)
    if d is None:
        return v
    if not fmt:
        return d.isoformat()
    # %-d style (no padding) is not portable to Windows; emulate it
    def repl(m):
        code = m.group(1)
        return str(int(d.strftime("%" + code)))
    fmt = re.sub(r"%-([dmHIMSjy])", repl, fmt)
    fmt = fmt.replace("%s", str(int(d.timestamp())))
    return d.strftime(fmt)


def _aware(d):
    """Attach the local time zone to a naive datetime so %z prints an offset."""
    return d if d.tzinfo else d.astimezone()


def _date_filter(fmt, ordinal=False):
    """Jekyll / LiquidJS date shortcuts: date_to_rfc822, date_to_xmlschema, ..."""
    def f(v, *args):
        d = to_date(v)
        if d is None:
            return v
        d = _aware(d)
        if fmt == "xmlschema":
            return d.isoformat(timespec="seconds")
        out = d.strftime(fmt)
        return out.replace("{day}", str(d.day))
    return f


_XML_ESCAPE = lambda v: html.escape(to_str(v), quote=True).replace("&#x27;", "&#39;")


def _slugify(v):
    s = to_str(v)
    try:
        import unicodedata
        s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    except Exception:
        pass
    s = re.sub(r"[^\w\s-]", "", s).strip().lower()
    return re.sub(r"[\s_-]+", "-", s).strip("-")


def _sort_key(prop=None, natural=False):
    def key(item):
        v = _prop(item, prop) if prop else _unlazy(item)
        if natural and isinstance(v, str):
            v = v.lower()
        if v is None:
            return (1, 0, "")
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return (0, 0, v)
        if isinstance(v, datetime.datetime):
            return (0, 1, v.timestamp() if v.tzinfo else v.replace(tzinfo=datetime.timezone.utc).timestamp())
        if isinstance(v, datetime.date):
            return (0, 1, datetime.datetime(v.year, v.month, v.day, tzinfo=datetime.timezone.utc).timestamp())
        return (0, 2, str(v))
    return key


def _f_where(v, prop, value=None):
    items = _as_list(v)
    if value is None:
        return [i for i in items if truthy(_prop(i, prop))]
    return [i for i in items if _prop(i, prop) == value]


def _f_truncate(v, length=50, ellipsis="..."):
    s = to_str(v)
    length = int(_number(length, 50))
    if len(s) <= length:
        return s
    keep = max(0, length - len(ellipsis))
    return s[:keep] + ellipsis


def _f_truncatewords(v, words=15, ellipsis="..."):
    parts = to_str(v).split()
    words = max(1, int(_number(words, 15)))
    if len(parts) <= words:
        return " ".join(parts)
    return " ".join(parts[:words]) + ellipsis


def _f_slice(v, start, length=1):
    start, length = int(_number(start)), int(_number(length, 1))
    seq = v if isinstance(v, (list, tuple)) else to_str(v)
    if start < 0:
        start += len(seq)
    return seq[start:start + length]


def _f_divided_by(a, b):
    a, b = _number(a), _number(b)
    if b == 0:
        raise LiquidError("divided by 0")
    if isinstance(a, int) and isinstance(b, int):
        return a // b
    return a / b


def _f_round(v, digits=0):
    n = _number(v)
    digits = int(_number(digits))
    r = round(n + 0.0, digits)
    return int(r) if digits == 0 else r


def _f_default(v, fallback="", allow_false=False):
    if v is None or (v is False and not allow_false):
        return fallback
    if isinstance(v, (str, list, tuple, dict)) and len(v) == 0:
        return fallback
    return v


def _f_json(v, indent=None):
    return json.dumps(v, default=str, ensure_ascii=False,
                      indent=int(indent) if indent not in (None, "") else None)


def _f_log(v, *args):
    print("[liquid log]", v, *args)
    return v


FILTERS = {
    # strings
    "append": lambda v, s: to_str(v) + to_str(s),
    "prepend": lambda v, s: to_str(s) + to_str(v),
    "capitalize": lambda v: to_str(v)[:1].upper() + to_str(v)[1:],
    "upcase": lambda v: to_str(v).upper(),
    "downcase": lambda v: to_str(v).lower(),
    "strip": lambda v: to_str(v).strip(),
    "lstrip": lambda v: to_str(v).lstrip(),
    "rstrip": lambda v: to_str(v).rstrip(),
    "strip_html": lambda v: re.sub(r"<script.*?</script>|<style.*?</style>|<!--.*?-->|<[^>]*>", "", to_str(v), flags=re.S),
    "strip_newlines": lambda v: re.sub(r"\r?\n", "", to_str(v)),
    "newline_to_br": lambda v: re.sub(r"\r?\n", "<br />\n", to_str(v)),
    "replace": lambda v, a, b="": to_str(v).replace(to_str(a), to_str(b)),
    "replace_first": lambda v, a, b="": to_str(v).replace(to_str(a), to_str(b), 1),
    "replace_last": lambda v, a, b="": (lambda s, a, b: s[::-1].replace(a[::-1], b[::-1], 1)[::-1])(to_str(v), to_str(a), to_str(b)),
    "remove": lambda v, a: to_str(v).replace(to_str(a), ""),
    "remove_first": lambda v, a: to_str(v).replace(to_str(a), "", 1),
    "remove_last": lambda v, a: (lambda s, a: s[::-1].replace(a[::-1], "", 1)[::-1])(to_str(v), to_str(a)),
    "split": lambda v, sep=" ": to_str(v).split(to_str(sep)) if to_str(sep) else list(to_str(v)),
    "truncate": _f_truncate,
    "truncatewords": _f_truncatewords,
    "escape": lambda v: html.escape(to_str(v), quote=True).replace("&#x27;", "&#39;") if v is not None else None,
    "escape_once": lambda v: html.escape(html.unescape(to_str(v)), quote=True).replace("&#x27;", "&#39;"),
    "url_encode": lambda v: urllib.parse.quote_plus(to_str(v)),
    "url_decode": lambda v: urllib.parse.unquote_plus(to_str(v)),
    "url_escape": lambda v: urllib.parse.quote(to_str(v), safe="/:?#[]@!$&'()*+,;="),
    "slugify": _slugify,
    "slice": _f_slice,
    # numbers
    "plus": lambda a, b: _number(a) + _number(b),
    "minus": lambda a, b: _number(a) - _number(b),
    "times": lambda a, b: _number(a) * _number(b),
    "divided_by": _f_divided_by,
    "modulo": lambda a, b: _number(a) % _number(b),
    "abs": lambda v: abs(_number(v)),
    "ceil": lambda v: int(math.ceil(_number(v))),
    "floor": lambda v: int(math.floor(_number(v))),
    "round": _f_round,
    "at_least": lambda v, n: max(_number(v), _number(n)),
    "at_most": lambda v, n: min(_number(v), _number(n)),
    # arrays
    "size": lambda v: len(v) if isinstance(v, (str, list, tuple, dict)) else 0,
    "first": lambda v: (_as_list(v) or [None])[0] if not isinstance(v, str) else v[:1],
    "last": lambda v: (_as_list(v) or [None])[-1] if not isinstance(v, str) else v[-1:],
    "join": lambda v, sep=" ": to_str(sep).join(to_str(x) for x in _as_list(v)),
    "reverse": lambda v: list(reversed(_as_list(v))),
    "sort": lambda v, prop=None: sorted(_as_list(v), key=_sort_key(prop)),
    "sort_natural": lambda v, prop=None: sorted(_as_list(v), key=_sort_key(prop, natural=True)),
    "uniq": lambda v: list({json.dumps(x, sort_keys=True, default=str): x for x in _as_list(v)}.values()),
    "compact": lambda v: [x for x in _as_list(v) if x is not None],
    "concat": lambda v, other: _as_list(v) + _as_list(other),
    "map": lambda v, prop: [_prop(x, prop) for x in _as_list(v)],
    "where": _f_where,
    "push": lambda v, x: _as_list(v) + [x],
    # misc
    "default": _f_default,
    "date": _f_date,
    "date_to_rfc822": _date_filter("%a, %d %b %Y %H:%M:%S %z"),
    "date_to_xmlschema": _date_filter("xmlschema"),
    "date_to_string": _date_filter("{day} %b %Y"),
    "date_to_long_string": _date_filter("{day} %B %Y"),
    "xml_escape": _XML_ESCAPE,
    "cgi_escape": lambda v: urllib.parse.quote_plus(to_str(v)),
    "uri_escape": lambda v: urllib.parse.quote(to_str(v), safe="/:?#[]@!$&'()*+,;=%"),
    "number_of_words": lambda v: len(to_str(v).split()),
    "json": _f_json,
    "jsonify": _f_json,
    "log": _f_log,
}


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

class Environment:
    """Holds filters, global data and the partial (include) search path."""

    def __init__(self, partial_dirs=(), globals=None):
        self.partial_dirs = list(partial_dirs)
        self.filters = dict(FILTERS)
        self.globals = globals or {}
        self._cache = {}

    def add_filter(self, name, fn):
        self.filters[name] = fn

    def from_string(self, source, name="<string>"):
        return Template(source, self, name)

    def get_partial(self, name):
        if name in self._cache:
            return self._cache[name]
        candidates = [name] if os.path.splitext(name)[1] else [name + ".liquid", name + ".html", name]
        for directory in self.partial_dirs:
            for candidate in candidates:
                path = os.path.normpath(os.path.join(directory, candidate))
                if not os.path.abspath(path).startswith(os.path.abspath(directory)):
                    continue
                if os.path.isfile(path):
                    with open(path, encoding="utf-8") as fh:
                        tpl = Template(fh.read(), self, os.path.relpath(path))
                    self._cache[name] = tpl
                    return tpl
        raise LiquidError("Include not found: %r (searched %s)" % (name, ", ".join(self.partial_dirs)))

    def clear_cache(self):
        self._cache.clear()
