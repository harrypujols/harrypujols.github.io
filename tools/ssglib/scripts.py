"""Keep the JS entry file (dev/js/scripts.js) in sync with the js folders.

Every module matched by ``scripts.groups`` in site.config.json is imported
under a name taken from its file name and registered on ``APP.<group>``::

    "scripts": {
      "auto": true,
      "entry": "dev/js/scripts.js",
      "groups": {
        "directives": ["app/components.js", "directives/**/*.js"],
        "components": ["components/**/*.js"],
        "start":      ["app/**/*.js"]
      },
      "exclude": []
    }

Patterns are relative to the entry file's folder. A file belongs to the
first group (in order) that matches it. Within a group, files named
explicitly come first in the order listed, then glob matches alphabetically.

Only the text between the marker comments is rewritten, so everything else
in scripts.js stays hand-written::

    // ssg:imports:begin
    // ssg:imports:end
    ...
      // ssg:register:begin
      // ssg:register:end

Names: ``resize-stop.js`` -> ``resizeStop``. If two files share a name, the
import gets the group as a prefix (``import directivesTest from ...``) and is
registered as ``test: directivesTest``.
"""

import os
import re

__all__ = ["ScriptsError", "plan", "render_regions", "sync"]

# Off unless site.config.json turns it on (this boilerplate's config does).
DEFAULTS = {
    "auto": False,
    "entry": "dev/js/scripts.js",
    "groups": {
        "directives": ["app/components.js", "directives/**/*.js"],
        "components": ["components/**/*.js"],
        "start": ["app/**/*.js"],
    },
    "exclude": [],
}

MARKERS = {
    "imports": ("// ssg:imports:begin", "// ssg:imports:end"),
    "register": ("// ssg:register:begin", "// ssg:register:end"),
}

_IDENT = re.compile(r"^[A-Za-z_$][\w$]*$")
# names that would clash with the entry file's own variables or the JS language
_RESERVED = {
    "APP", "FRAMEWORK", "window", "document", "undefined", "globalThis", "self",
    "await", "break", "case", "catch", "class", "const", "continue", "debugger", "default",
    "delete", "do", "else", "enum", "export", "extends", "false", "finally", "for",
    "function", "if", "implements", "import", "in", "instanceof", "interface", "let", "new",
    "null", "package", "private", "protected", "public", "return", "static", "super",
    "switch", "this", "throw", "true", "try", "typeof", "var", "void", "while", "with",
    "yield", "arguments", "eval",
}


class ScriptsError(Exception):
    pass


def settings(config):
    s = dict(DEFAULTS)
    s.update(config.get("scripts") or {})
    return s


def _glob_to_regex(pattern):
    out = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def _is_glob(pattern):
    return any(ch in pattern for ch in "*?")


def _camel(stem):
    parts = [p for p in re.split(r"[^A-Za-z0-9_$]+", stem) if p]
    if not parts:
        return "_"
    name = parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:])
    if name[0].isdigit():
        name = "_" + name
    return name


def _js_files(js_dir, entry, hide_underscore=False):
    # with deploy.hideUnderscore, "_x.js" never reaches production, so it is never imported either
    hidden = (".", "_") if hide_underscore else (".",)
    found = []
    for dirpath, dirnames, filenames in os.walk(js_dir):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(hidden) and d != "node_modules")
        for name in sorted(filenames):
            if not name.endswith((".js", ".mjs")) or name.startswith(hidden):
                continue
            full = os.path.join(dirpath, name)
            if os.path.normcase(os.path.abspath(full)) == os.path.normcase(os.path.abspath(entry)):
                continue
            found.append(os.path.relpath(full, js_dir).replace(os.sep, "/"))
    return found


def plan(root, config):
    """Work out the modules and groups. Returns (groups, unmatched).

    ``groups`` is an ordered list of (group_name, [entry, ...]) where each
    entry is a dict with ``path`` ("./directives/x.js"), ``key`` and ``ident``.
    """
    s = settings(config)
    entry = os.path.normpath(os.path.join(root, s["entry"]))
    js_dir = os.path.dirname(entry)
    if not os.path.isdir(js_dir):
        raise ScriptsError("scripts.entry folder %s does not exist" % os.path.relpath(js_dir, root))
    groups_cfg = s.get("groups") or {}
    if not isinstance(groups_cfg, dict):
        raise ScriptsError("scripts.groups must map a group name to a list of patterns")
    for name in groups_cfg:
        if not _IDENT.match(str(name)):
            raise ScriptsError("scripts.groups: %r is not a valid JavaScript property name" % name)

    files = _js_files(js_dir, entry, bool((config.get("deploy") or {}).get("hideUnderscore", True)))
    excluded = [_glob_to_regex(p.lstrip("./")) for p in s.get("exclude") or []]
    files = [f for f in files if not any(rx.match(f) for rx in excluded)]

    claimed = {}
    order = {}
    # explicit paths win over globs, whatever group they are listed in
    for group, patterns in groups_cfg.items():
        for idx, pattern in enumerate(_patterns(patterns, group)):
            path = pattern[2:] if pattern.startswith("./") else pattern
            if not _is_glob(path) and path in files and path not in claimed:
                claimed[path] = group
                order[path] = (0, idx, path)
    for group, patterns in groups_cfg.items():
        for pattern in _patterns(patterns, group):
            path = pattern[2:] if pattern.startswith("./") else pattern
            if not _is_glob(path):
                continue
            rx = _glob_to_regex(path)
            for f in files:
                if f not in claimed and rx.match(f):
                    claimed[f] = group
                    order[f] = (1, 0, f)

    unmatched = [f for f in files if f not in claimed]

    by_group = [(g, sorted((f for f, cg in claimed.items() if cg == g), key=lambda f: order[f])) for g in groups_cfg]

    # names: file stem in camelCase; prefix with the group on any clash
    keys = {}
    for group, members in by_group:
        seen = {}
        for f in members:
            key = _camel(os.path.splitext(os.path.basename(f))[0])
            if key in seen:
                raise ScriptsError(
                    "scripts: %s and %s would both be APP.%s.%s. Rename one, or add it to scripts.exclude"
                    % (seen[key], f, group, key))
            seen[key] = f
            keys[f] = key
    counts = {}
    for f, key in keys.items():
        counts[key] = counts.get(key, 0) + 1
    result = []
    used = set()
    for group, members in by_group:
        entries = []
        for f in members:
            key = keys[f]
            ident = key
            if counts[key] > 1 or key in _RESERVED or not _IDENT.match(key):
                ident = _camel(group + "-" + key)
            while ident in used or ident in _RESERVED:
                ident = "_" + ident
            used.add(ident)
            entries.append({"path": "./" + f, "key": key, "ident": ident})
        result.append((group, entries))
    return result, unmatched


def _patterns(patterns, group):
    if isinstance(patterns, str):
        return [patterns]
    if not isinstance(patterns, (list, tuple)):
        raise ScriptsError("scripts.groups.%s must be a list of patterns" % group)
    return [str(p) for p in patterns]


def render_regions(groups, indent):
    imports = []
    for _, entries in groups:
        for e in entries:
            imports.append('import %s from "%s";' % (e["ident"], e["path"]))
    blocks = []
    for group, entries in groups:
        if not entries:
            blocks.append("%sAPP.%s = {};" % (indent, group))
            continue
        lines = ["%sAPP.%s = {" % (indent, group)]
        for e in entries:
            key = e["key"] if _IDENT.match(e["key"]) else '"%s"' % e["key"]
            lines.append("%s  %s," % (indent, key if key == e["ident"] else "%s: %s" % (key, e["ident"])))
        lines.append("%s};" % indent)
        blocks.append("\n".join(lines))
    return "\n".join(imports), "\n\n".join(blocks)


def _marker_indent(text, name, path):
    begin, end = MARKERS[name]
    found = re.findall(r"^([ \t]*)%s" % re.escape(begin), text, re.M)
    if not found or not re.search(r"^[ \t]*%s" % re.escape(end), text, re.M):
        raise ScriptsError(
            "%s has no %r ... %r markers. Add them, or set scripts.auto to false in site.config.json"
            % (path, begin, end))
    if len(found) > 1:
        raise ScriptsError("%s has more than one %r region" % (path, begin))
    return found[0]


def _replace_region(text, name, body):
    """Replace everything between the begin and end markers with ``body`` (already indented)."""
    begin, end = MARKERS[name]
    pattern = re.compile(r"^([ \t]*)(%s[^\n]*)\n.*?^([ \t]*%s)" % (re.escape(begin), re.escape(end)), re.S | re.M)
    return pattern.sub(lambda m: m.group(1) + m.group(2) + "\n" + (body + "\n" if body else "") + m.group(3), text, count=1)


def sync(root, config, write=True):
    """Rewrite the generated regions of the entry file.

    Returns (changed, added, removed, unmatched, entry_path).
    """
    s = settings(config)
    entry = os.path.normpath(os.path.join(root, s["entry"]))
    if not os.path.isfile(entry):
        raise ScriptsError("scripts.entry %s does not exist" % os.path.relpath(entry, root))
    with open(entry, encoding="utf-8", newline="") as fh:
        original = fh.read()
    newline = "\r\n" if "\r\n" in original else "\n"
    text = original.replace("\r\n", "\n")

    rel = os.path.relpath(entry, root).replace(os.sep, "/")
    import_indent = _marker_indent(text, "imports", rel)
    register_indent = _marker_indent(text, "register", rel)
    groups, unmatched = plan(root, config)
    imports, register = render_regions(groups, register_indent)
    imports = "\n".join(import_indent + line for line in imports.split("\n")) if imports else ""
    before = _imported_paths(text)
    text = _replace_region(text, "imports", imports)
    text = _replace_region(text, "register", register)
    after = _imported_paths(text)
    text = text.replace("\n", newline)
    changed = text != original
    if changed and write:
        with open(entry, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    added = sorted(after - before)
    removed = sorted(before - after)
    return changed, added, removed, unmatched, entry


def _imported_paths(text):
    begin, end = MARKERS["imports"]
    m = re.search(r"%s(.*?)%s" % (re.escape(begin), re.escape(end)), text, re.S)
    region = m.group(1) if m else ""
    return set(re.findall(r'from\s+"([^"]+)"', region))
