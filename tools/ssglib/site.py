"""Site builder: data cascade, templates, layouts, permalinks, passthrough copy.

Behaves like the subset of Eleventy this boilerplate relies on:

* global data from ``<input>/<data>/*.{json,yml,yaml}`` (keyed by file name,
  sub-folders become nested keys)
* directory data files ``<dir>/<dir>.{json,yml,yaml}`` / ``<dir>.11tydata.*``
  and template data files ``<page>.11tydata.*`` / ``<page>.data.*``
* front matter (YAML between ``---`` lines)
* ``.liquid``, ``.html`` and ``.md`` templates (Liquid runs first, then Markdown)
* chained layouts with their own front matter
* ``permalink`` (Liquid-rendered, or ``false`` to skip writing)
* ``tags`` -> ``collections.<tag>``, plus ``collections.all``
* ``page`` variable: url, inputPath, outputPath, fileSlug, filePathStem, date
* passthrough copy of static folders
"""

import copy
import datetime
import json
import os
import re
import subprocess
import shutil
import time

from . import liquid, markdown, pagination, scripts, yamlish

DEFAULT_CONFIG = {
    "input": "dev",
    "output": "public",
    "includes": "templates/includes",
    "layouts": "templates/layouts",
    "data": "data",
    "templateFormats": ["liquid", "html", "md"],
    "passthrough": {},
    "ignore": [],
    "server": {"host": "localhost", "port": 8080},
    "deploy": {"output": "docs", "pathPrefix": "/", "nojekyll": True, "keep": ["CNAME"]},
}

def _git_date(path, created):
    """Date of the first (created) or last commit touching ``path``, like Eleventy.

    Returns None when git is missing or the file is not committed yet, so the
    caller falls back to the file system date.
    """
    args = ["git", "log", "--format=%at"]
    args += ["--diff-filter=A", "--follow"] if created else ["-1"]
    try:
        out = subprocess.run(args + ["--", os.path.basename(path)], cwd=os.path.dirname(path) or ".",
                             capture_output=True, text=True, check=True).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        return None
    if not out:
        return None
    return datetime.datetime.fromtimestamp(int(out[-1] if created else out[0]))


_FRONT_MATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)(?:\r?\n)?^---[ \t]*(?:\r?\n|\Z)", re.S | re.M)
DATA_EXTS = (".json", ".yml", ".yaml")


class BuildError(Exception):
    pass


def load_config(root, path=None):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    path = path or os.path.join(root, "site.config.json")
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            user = json.load(fh)
        for key, value in user.items():
            if isinstance(value, dict) and isinstance(config.get(key), dict):
                config[key].update(value)
            else:
                config[key] = value
    config["root"] = os.path.abspath(root)
    return config


def read_data_file(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    try:
        if path.endswith(".json"):
            return json.loads(text) if text.strip() else {}
        return yamlish.load(text) or {}
    except (ValueError, yamlish.YAMLError) as e:
        raise BuildError("%s: %s" % (os.path.relpath(path), e))


def split_front_matter(text, path=""):
    if text.startswith("﻿"):
        text = text[1:]
    m = _FRONT_MATTER.match(text)
    if not m:
        return {}, text
    try:
        data = yamlish.load(m.group(1)) or {}
    except yamlish.YAMLError as e:
        raise BuildError("%s: front matter: %s" % (path, e))
    if not isinstance(data, dict):
        raise BuildError("%s: front matter must be a mapping" % path)
    return data, text[m.end():]


def deep_merge(base, extra):
    """Merge `extra` over `base` (Eleventy's deep data merge for plain objects)."""
    result = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _to_posix(path):
    return path.replace(os.sep, "/")


class Page:
    def __init__(self, path, rel, ext):
        self.path = path            # absolute source path
        self.rel = rel              # path relative to input dir (posix)
        self.ext = ext              # "md" | "html" | "liquid"
        self.front = {}
        self.body = ""
        self.data = {}
        self.url = None
        self.output_path = None
        self.content = None
        self.rendering = False
        self.virtual = False
        self.in_collections = True
        self.late = False
        self.page_number = None
        self.input_path: "str | None" = None
        self.slug = ""
        self.stem = ""


class Item(dict):
    """A collection item. Missing keys fall back to the page's data, so
    Jekyll-style ``post.title`` works as well as Eleventy's ``post.data.title``."""

    def __contains__(self, key):
        return dict.__contains__(self, key) or (isinstance(self.get("data"), dict) and key in self["data"])

    def __missing__(self, key):
        data = self.get("data")
        if isinstance(data, dict) and key in data:
            return data[key]
        raise KeyError(key)


def _sort_key(item):
    d = item["date"]
    if not isinstance(d, datetime.datetime):
        d = datetime.datetime(d.year, d.month, d.day)
    if d.tzinfo is not None:
        d = d.astimezone().replace(tzinfo=None)
    return (d, item["inputPath"])


def _url_from_path(target, allow_missing_extension=False, where=""):
    """Map a permalink to (url, output path) using Eleventy's rules.

    ``/about/`` -> /about/index.html, ``/feed.xml`` -> /feed.xml. A permalink with
    no extension and no trailing slash (``/about``) is an error, as in Eleventy 3,
    unless ``eleventyAllowMissingExtension: true`` is set.
    """
    out = "/" + target.lstrip("/")
    if out.endswith("/"):
        out += "index.html"
    elif not os.path.splitext(out.rsplit("/", 1)[-1])[1] and not allow_missing_extension:
        raise BuildError(
            "%s: permalink %r has no file extension. Use %r for a folder URL, add an extension "
            "such as %r, or set eleventyAllowMissingExtension: true" % (where or "page", target, out + "/", out + ".html"))
    url = out[: -len("index.html")] if out.endswith("/index.html") else out
    return url, out


def _normalize_prefix(prefix):
    prefix = "/" + str(prefix or "/").strip().strip("/")
    return prefix if prefix == "/" else prefix + "/"


_URL_ATTR = re.compile(
    r"""(<[a-zA-Z][^>]*?\s(?:href|src|poster|action|formaction|cite|data|background)\s*=\s*)(["'])(/(?!/)[^"']*)\2""", re.S)
_SRCSET_ATTR = re.compile(r"""(<[a-zA-Z][^>]*?\s(?:srcset|imagesrcset)\s*=\s*)(["'])([^"']*)\2""", re.S)
_RAW_TEXT = re.compile(r"(<(script|style|textarea|pre)\b[^>]*>)(.*?)(</\2\s*>)", re.S | re.I)


def apply_path_prefix(html_text, prefix):
    """Prefix root-relative URLs in HTML attributes (like Eleventy's HTML base plugin).

    ``href="/css/a.css"`` -> ``href="/repo/css/a.css"``. Full URLs (``https://``),
    protocol-relative (``//cdn``), relative paths and ``#anchors`` are left alone,
    as is anything inside <script>, <style>, <textarea> and <pre>.
    """
    prefix = _normalize_prefix(prefix)
    if prefix == "/":
        return html_text
    base = prefix.rstrip("/")
    stash = []

    def hide(m):
        stash.append(m.group(3))
        return m.group(1) + "\x00RAW%d\x00" % (len(stash) - 1) + m.group(4)

    def add(url):
        return url if url.startswith(prefix) else base + url

    def srcset(m):
        parts = []
        for candidate in m.group(3).split(","):
            bits = candidate.strip().split(None, 1)
            if bits and bits[0].startswith("/") and not bits[0].startswith("//"):
                bits[0] = add(bits[0])
            parts.append(" ".join(bits))
        return m.group(1) + m.group(2) + ", ".join(parts) + m.group(2)

    text = _RAW_TEXT.sub(hide, html_text)
    text = _URL_ATTR.sub(lambda m: m.group(1) + m.group(2) + add(m.group(3)) + m.group(2), text)
    text = _SRCSET_ATTR.sub(srcset, text)
    return re.sub(r"\x00RAW(\d+)\x00", lambda m: stash[int(m.group(1))], text)


class Site:
    def __init__(self, config, log=print, mode="development"):
        """``mode`` is "development" (builds to ``output``) or "production"
        (builds to ``deploy.output`` and applies ``deploy.pathPrefix``)."""
        if mode not in ("development", "production"):
            raise BuildError("Unknown build mode %r" % mode)
        self.config = config
        self.log = log
        self.mode = mode
        root = config["root"]
        deploy = config.get("deploy", {})
        self.input = os.path.normpath(os.path.join(root, config["input"]))
        self.dev_output = os.path.normpath(os.path.join(root, config["output"]))
        self.prod_output = os.path.normpath(os.path.join(root, deploy.get("output", "docs")))
        self.output = self.prod_output if mode == "production" else self.dev_output
        self.path_prefix = _normalize_prefix(deploy.get("pathPrefix", "/")) if mode == "production" else "/"
        self.allow_missing_ext = bool(config.get("allowMissingExtensions", False))
        self.includes = os.path.normpath(os.path.join(self.input, config["includes"]))
        self.layouts = os.path.normpath(os.path.join(self.input, config["layouts"]))
        self.data_dir = os.path.normpath(os.path.join(self.input, config["data"]))
        self.formats = set(config["templateFormats"])
        self.passthrough = [
            (os.path.normpath(os.path.join(root, src)), dest.strip("/"))
            for src, dest in config.get("passthrough", {}).items()
        ]
        self.ignore = [os.path.normpath(os.path.join(root, p)) for p in config.get("ignore", [])]
        # "_draft.md", "_wip/": built in development, left out of production
        self.hide_underscore = mode == "production" and bool(deploy.get("hideUnderscore", True))
        unsafe = {os.path.normcase(p) for p in (self.input, root, os.path.dirname(root), os.path.join(root, "tools"))}
        if os.path.normcase(self.output) in unsafe or os.path.normcase(self.input).startswith(os.path.normcase(self.output) + os.sep):
            raise BuildError("Refusing to build: output folder %r is not safe" % self.output)
        if os.path.normcase(self.dev_output) == os.path.normcase(self.prod_output):
            raise BuildError("deploy.output must differ from output (both are %r)" % self.output)

    # -- discovery -----------------------------------------------------------
    def _hidden(self, name, path):
        """True for a production build of a file or folder named "_something"."""
        if self.hide_underscore and name.startswith("_"):
            self.log("  hide  %s" % _to_posix(os.path.relpath(path, self.config["root"])))
            return True
        return False

    def _skip_dir(self, path):
        norm = os.path.normcase(path)
        special = [self.includes, self.layouts, self.data_dir, self.dev_output, self.prod_output] + [s for s, _ in self.passthrough] + self.ignore
        if any(norm == os.path.normcase(p) for p in special):
            return True
        name = os.path.basename(path)
        if name.startswith(".") or name == "node_modules":
            return True
        if self.hide_underscore and name.startswith("_") and any(os.path.normcase(p).startswith(norm + os.sep)
                                                                 for p in (self.includes, self.layouts, self.data_dir)):
            return True  # e.g. a "_templates" folder: holds layouts / includes, never pages
        return self._hidden(name, path)

    def discover(self):
        pages = []
        for dirpath, dirnames, filenames in os.walk(self.input):
            dirnames[:] = sorted(d for d in dirnames if not self._skip_dir(os.path.join(dirpath, d)))
            for name in sorted(filenames):
                full = os.path.join(dirpath, name)
                if name.startswith("."):
                    continue
                ext = os.path.splitext(name)[1].lstrip(".").lower()
                if ext in self.formats and self._hidden(name, full):
                    continue
                if any(os.path.normcase(full) == os.path.normcase(p) for p in self.ignore):
                    continue
                ext = os.path.splitext(name)[1].lstrip(".").lower()
                if ext in self.formats:
                    rel = _to_posix(os.path.relpath(full, self.input))
                    page = Page(full, rel, ext)
                    page.input_path = "./" + _to_posix(os.path.relpath(full, self.config["root"]))
                    pages.append(page)
        return pages

    # -- data ------------------------------------------------------------------
    def global_data(self):
        data = {}
        if not os.path.isdir(self.data_dir):
            return data
        for dirpath, dirnames, filenames in os.walk(self.data_dir):
            dirnames.sort()
            rel = os.path.relpath(dirpath, self.data_dir)
            keys = [] if rel == "." else rel.replace(os.sep, "/").split("/")
            for name in sorted(filenames):
                stem, ext = os.path.splitext(name)
                if ext.lower() not in DATA_EXTS:
                    continue
                target = data
                for k in keys:
                    target = target.setdefault(k, {})
                value = read_data_file(os.path.join(dirpath, name))
                if isinstance(target.get(stem), dict) and isinstance(value, dict):
                    target[stem] = deep_merge(target[stem], value)
                else:
                    target[stem] = value
        return data

    def _data_files(self, base):
        found = {}
        for suffix in ("", ".11tydata", ".data"):
            for ext in DATA_EXTS:
                path = base + suffix + ext
                if os.path.isfile(path):
                    found = deep_merge(found, read_data_file(path) or {})
        return found

    def directory_data(self, page):
        merged = {}
        rel_dir = os.path.dirname(os.path.relpath(page.path, self.input))
        parts = [] if rel_dir in ("", ".") else rel_dir.split(os.sep)
        current = self.input
        chain = [current] + [os.path.join(self.input, *parts[: i + 1]) for i in range(len(parts))]
        for directory in chain:
            merged = deep_merge(merged, self._data_files(os.path.join(directory, os.path.basename(directory))))
        stem = os.path.splitext(page.path)[0]
        # template data file (skip if it is the same file as the directory data)
        if os.path.basename(stem) != os.path.basename(os.path.dirname(page.path)):
            merged = deep_merge(merged, self._data_files(stem))
        return merged

    # -- layouts ---------------------------------------------------------------
    def find_layout(self, name):
        name = str(name)
        candidates = [name] if os.path.splitext(name)[1] else [name + "." + e for e in ("liquid", "html", "md")]
        for candidate in candidates:
            for base in (self.layouts, self.includes):
                path = os.path.join(base, candidate)
                if os.path.isfile(path):
                    return path
        raise BuildError("Layout %r not found in %s" % (name, os.path.relpath(self.layouts)))

    def layout_chain(self, name, seen=None):
        """Return [(path, front_matter, body), ...] from innermost to outermost."""
        chain = []
        seen = seen or set()
        while name:
            path = self.find_layout(name)
            if path in seen:
                raise BuildError("Circular layout chain at %s" % os.path.relpath(path))
            seen.add(path)
            if path not in self._layout_cache:
                with open(path, encoding="utf-8") as fh:
                    self._layout_cache[path] = split_front_matter(fh.read(), os.path.relpath(path))
            front, body = self._layout_cache[path]
            chain.append((path, front, body))
            name = front.get("layout")
        return chain

    # -- urls ------------------------------------------------------------------
    def default_permalink(self, page):
        stem = os.path.splitext(page.rel)[0]
        if stem == "index":
            return "/index.html"
        if stem.endswith("/index"):
            return "/" + stem + ".html"
        return "/" + stem + "/index.html"

    def resolve_url(self, page, env):
        permalink = page.data.get("permalink")
        if permalink is False:
            return None, None
        if permalink is None or permalink is True:
            out = self.default_permalink(page)
        else:
            text = str(permalink)
            if "{" in text:
                text = env.from_string(text, page.rel + " (permalink)").render(dict(page.data))
            allow = bool(page.data.get("eleventyAllowMissingExtension", self.allow_missing_ext))
            return _url_from_path(text.strip(), allow, page.rel)
        return _url_from_path(out)

    # -- build ----------------------------------------------------------------
    def build(self, clean=True, dev_inject=None):
        """Build the whole site. Returns (pages_written, files_copied, seconds)."""
        start = time.time()
        self._layout_cache = {}
        written = set()

        if clean and os.path.isdir(self.output):
            shutil.rmtree(self.output)
        os.makedirs(self.output, exist_ok=True)

        self.sync_scripts()
        copied = self.copy_passthrough(written)

        gdata = self.global_data()
        env = liquid.Environment([self.includes])
        prefix = self.path_prefix
        env.add_filter("url", lambda v: self.url_filter(v))
        env.add_filter("htmlBaseUrl", lambda v, base=None: self.url_filter(v, base))
        env.add_filter("absolute_url", lambda v, base="": liquid.to_str(base).rstrip("/") + "/" + liquid.to_str(v).lstrip("/"))
        defaults = self.config.get("pagination", {})

        # 1. read every template and compute its data
        sources = self.discover()
        for page in sources:
            with open(page.path, encoding="utf-8") as fh:
                page.front, page.body = split_front_matter(fh.read(), page.rel)
            self.prepare(page, gdata)

        # 2. plain pages, and pagination over data that does not need collections
        pages, deferred = [], []
        for page in sources:
            spec = self.pagination_spec(page, defaults)
            if spec is None:
                self.finalize(page, env)
                pages.append(page)
            elif spec.needs_collections:
                deferred.append((page, spec))
            else:
                pages.extend(self.expand(page, spec, env, None))

        # 3. collections from everything known so far
        collections = {"all": []}
        for page in pages:
            self.add_to_collections(page, collections)

        # 4. pagination over collections (listings join collections after)
        for page, spec in deferred:
            pages.extend(self.expand(page, spec, env, collections))
        for page in pages:
            if getattr(page, "late", False):
                self.add_to_collections(page, collections)
        for items in collections.values():
            items.sort(key=_sort_key)

        # 5. tag / category auto-pages
        pages.extend(self.autopages(collections, env, defaults, gdata))

        env.globals = {
            "collections": collections,
            "categories": self.categories(collections),
            "eleventy": {"generator": "ssg (Python)",
                         "env": {"runMode": "serve" if dev_inject else "build"}},
            "env": {"mode": self.mode, "production": self.mode == "production",
                    "development": self.mode == "development", "pathPrefix": prefix},
        }

        # 6. render
        targets = {}
        count = 0
        for page in pages:
            if page.output_path is None:
                continue
            if page.output_path in targets:
                if targets[page.output_path] == page.rel and page.page_number:
                    raise BuildError(
                        "%s: paginated pages all write %s. Make the permalink use the pagination "
                        "(e.g. {{ pagination.pageNumber }} or an alias), or set pagination.permalink: /page/:num/"
                        % (page.rel, page.output_path))
                raise BuildError("Output conflict: %s and %s both write %s" % (targets[page.output_path], page.rel, page.output_path))
            targets[page.output_path] = page.rel
            html_out = self.render_page(page, env)
            if prefix != "/" and page.output_path.endswith((".html", ".htm")):
                html_out = apply_path_prefix(html_out, prefix)
            if dev_inject and page.output_path.endswith(".html"):
                html_out = dev_inject(html_out)
            dest = os.path.join(self.output, *page.output_path.strip("/").split("/"))
            try:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "w", encoding="utf-8", newline="") as fh:
                    fh.write(html_out)
            except (FileExistsError, NotADirectoryError, IsADirectoryError):
                raise BuildError(
                    "%s: cannot write %s because a file and a folder would share a name there "
                    "(check permalinks without an extension)" % (page.rel, page.output_path))
            written.add(os.path.normcase(dest))
            count += 1
            self.log("  write %s  (from %s)" % (_to_posix(os.path.relpath(dest, self.config["root"])), page.rel))

        if self.mode == "production" and self.config.get("deploy", {}).get("nojekyll", True):
            # GitHub Pages runs Jekyll otherwise, which drops files and folders starting with "_"
            marker = os.path.join(self.output, ".nojekyll")
            open(marker, "w").close()
            written.add(os.path.normcase(marker))
        if not clean:
            self.prune(written)
        return count, copied, time.time() - start

    def prepare(self, page, gdata):
        """Merge the data cascade for a template and work out its date / slug."""
        layout_front = {}
        dir_data = self.directory_data(page) if os.path.isfile(page.path) and not page.virtual else {}
        layout_name = page.front.get("layout", dir_data.get("layout"))
        if layout_name:
            for _, front, _ in reversed(self.layout_chain(layout_name)):
                layout_front = deep_merge(layout_front, front)
        data = deep_merge(gdata, layout_front)
        data = deep_merge(data, dir_data)
        data = deep_merge(data, page.front)
        stem = os.path.splitext(page.rel)[0]
        slug = os.path.basename(stem)
        if slug == "index":
            slug = os.path.basename(os.path.dirname(stem))
        date = data.get("date")
        if isinstance(date, str) and date not in ("Created", "Last Modified", "git Created", "git Last Modified"):
            date = liquid.to_date(date) or date
        if date in ("git Created", "git Last Modified"):
            date = _git_date(page.path, created=(date == "git Created")) or date
        if not isinstance(date, (datetime.date, datetime.datetime)):
            stat = os.stat(page.path)
            ts = stat.st_mtime if date in ("Last Modified", "git Last Modified") else getattr(stat, "st_birthtime", stat.st_mtime)
            date = datetime.datetime.fromtimestamp(ts)
        page.data = data
        page.date = date
        page.stem = stem
        page.slug = slug

    def finalize(self, page, env, url=None, output_path=None):
        """Attach URL, the ``page`` variable and the collection item."""
        if output_path is None and url is None:
            page.url, page.output_path = self.resolve_url(page, env)
        else:
            page.url, page.output_path = url, output_path
        data = page.data
        page_var = {
            "url": page.url if page.url is not None else False,
            "inputPath": page.input_path,
            "outputPath": ("./" + _to_posix(os.path.relpath(self.output, self.config["root"])) + page.output_path)
            if page.output_path else False,
            "fileSlug": page.slug,
            "filePathStem": "/" + page.stem,
            "outputFileExtension": "html",
            "templateSyntax": page.ext,
            "date": page.date,
        }
        data["page"] = page_var
        item = Item({
            "url": page_var["url"],
            "inputPath": page_var["inputPath"],
            "outputPath": page_var["outputPath"],
            "fileSlug": page.slug,
            "filePathStem": page_var["filePathStem"],
            "date": page.date,
            "data": data,
            "page": page_var,
            "templateContent": liquid.Lazy((lambda p, e: lambda: self.render_content(p, e))(page, env)),
        })
        item["content"] = item["templateContent"]
        item["excerpt"] = liquid.Lazy((lambda p, e: lambda: self.excerpt(p, e))(page, env))
        page.item = item

    def add_to_collections(self, page, collections):
        data = page.data
        if data.get("eleventyExcludeFromCollections") or not page.in_collections:
            return
        collections["all"].append(page.item)
        tags = data.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        for tag in tags:
            collections.setdefault(str(tag), []).append(page.item)

    @staticmethod
    def categories(collections):
        """``{{ categories.<name> }}``: items grouped by ``category`` / ``categories``."""
        groups = {}
        for item in collections.get("all", []):
            cats = item["data"].get("categories", item["data"].get("category")) or []
            for cat in [cats] if isinstance(cats, str) else cats:
                groups.setdefault(str(cat), []).append(item)
        return groups

    # -- pagination ------------------------------------------------------------
    def pagination_spec(self, page, defaults):
        try:
            return pagination.parse(page.data.get("pagination"), defaults, page.rel)
        except pagination.PaginationError as e:
            raise BuildError(str(e))

    def expand(self, page, spec, env, collections):
        """Turn one paginated template into one Page per chunk."""
        try:
            items = pagination.select_items(spec, page.data, collections, page.input_path)
        except pagination.PaginationError as e:
            raise BuildError(str(e))
        chunks = pagination.chunk(items, spec.size, spec.page_on_empty)
        if not chunks:
            return []
        original_title = page.data.get("title")
        permalink = page.data.get("permalink")
        templated = isinstance(permalink, str) and ("{{" in permalink or "{%" in permalink)
        use_suffix = spec.suffix is not None or not templated

        clones = []
        urls = []
        for idx, page_items in enumerate(chunks):
            clone = copy.copy(page)
            clone.content = None
            clone.rendering = False
            clone.data = pagination.page_data(page.data, spec, page_items, idx)
            clone.data["title"] = pagination.page_title(spec, original_title, idx + 1)
            if clone.data["title"] is None:
                clone.data.pop("title")
            if use_suffix and idx > 0:
                first_url = clones[0].url
                if first_url is None:
                    url, out = None, None
                else:
                    target = pagination.suffix_url(first_url, spec.suffix or spec.default_suffix, idx + 1)
                    url, out = _url_from_path(target, self.allow_missing_ext, page.rel + " (pagination.permalink)")
            else:
                url, out = self.resolve_url(clone, env)
            clone.url, clone.output_path = url, out
            clone.page_number = idx + 1
            clone.in_collections = idx == 0 or spec.add_all
            clone.late = spec.needs_collections
            clones.append(clone)
            urls.append(url)

        titles = [c.data.get("title") for c in clones]
        for clone, (paginator, pag) in zip(clones, pagination.build_contexts(spec, chunks, urls, items, titles)):
            clone.data["paginator"] = paginator
            clone.data["pagination"] = pag
            self.finalize(clone, env, clone.url, clone.output_path)
        return clones

    def autopages(self, collections, env, defaults, gdata):
        """Generate paginated listing pages for every tag and/or category."""
        config = self.config.get("autopages") or {}
        groups = {
            "tags": {k: v for k, v in collections.items() if k != "all"},
            "categories": self.categories(collections),
        }
        generated = []
        for kind in ("tags", "categories"):
            opts = config.get(kind)
            if not opts or not opts.get("enabled", True):
                continue
            layout = opts.get("layout")
            if not layout:
                raise BuildError("autopages.%s needs a layout" % kind)
            layout_path = self.find_layout(layout)
            skip = set(str(x) for x in opts.get("exclude", []))
            for name in sorted(groups[kind]):
                if name in skip:
                    continue
                slug = liquid.FILTERS["slugify"](name)
                placeholders = {":tag": slug, ":cat": slug, ":category": slug, ":name": slug}
                link = opts.get("permalink", "/%s/:name/" % ("tag" if kind == "tags" else "category"))
                title = opts.get("title", ":name")
                for key, val in placeholders.items():
                    link = link.replace(key, val)
                for key in placeholders:
                    title = title.replace(key, name)
                spec_raw = {"enabled": True, "collection": "all", "per_page": opts.get("per_page", defaults.get("per_page", 10))}
                spec_raw["tag" if kind == "tags" else "category"] = name
                for key in ("sort_field", "sort_reverse", "permalink_suffix", "trail"):
                    if key in opts:
                        spec_raw[key if key != "permalink_suffix" else "permalink"] = opts[key]
                if "title_suffix" in opts:
                    spec_raw["title"] = opts["title_suffix"]
                page = Page(layout_path, "%s/%s (autopage)" % (kind, name), "liquid")
                page.virtual = True
                page.input_path = "./" + _to_posix(os.path.relpath(layout_path, self.config["root"]))
                page.front = {"permalink": link, "title": title, "pagination": spec_raw,
                              ("tag" if kind == "tags" else "category"): name}
                page.body = ""
                self.prepare(page, gdata)
                page.slug, page.stem = slug, "%s/%s" % (kind, slug)
                page.data["layout"] = layout
                spec = self.pagination_spec(page, defaults)
                for clone in self.expand(page, spec, env, collections):
                    clone.in_collections = False
                    generated.append(clone)
        return generated

    def excerpt(self, page, env):
        if page.data.get("excerpt") is not None:
            return page.data["excerpt"]
        html_text = self.render_content(page, env)
        separator = page.data.get("excerpt_separator", self.config.get("excerpt_separator", "<!--more-->"))
        if separator and separator in html_text:
            return html_text.split(separator, 1)[0].strip()
        m = re.search(r"<p\b.*?</p>", html_text, re.S)
        return m.group(0) if m else html_text.strip()

    def render_content(self, page, env):
        if page.content is not None:
            return page.content
        if page.rendering:
            raise BuildError("%s: content references itself" % page.rel)
        page.rendering = True
        try:
            data = dict(page.data)
            body = page.body
            if page.ext in ("liquid", "html", "md") and page.data.get("templateEngineOverride") not in ("md", "html", "false", False):
                body = env.from_string(body, page.rel).render(data)
            if page.ext == "md":
                body = markdown.render(body)
            page.content = body
            return body
        except liquid.LiquidError as e:
            raise BuildError(str(e))
        finally:
            page.rendering = False

    def render_page(self, page, env):
        content = self.render_content(page, env)
        layout_name = page.data.get("layout")
        if not layout_name:
            return content
        for path, front, body in self.layout_chain(layout_name):
            data = deep_merge(page.data, {})
            data.update({"content": content, "layoutContent": content})
            try:
                rendered = env.from_string(body, os.path.relpath(path)).render(data)
            except liquid.LiquidError as e:
                raise BuildError("%s (layout for %s): %s" % (os.path.relpath(path), page.rel, e))
            if path.endswith(".md"):
                rendered = markdown.render(rendered)
            content = rendered
        return content

    # -- static files --------------------------------------------------------
    def copy_passthrough(self, written):
        copied = 0
        for src, dest in self.passthrough:
            if os.path.isfile(src):
                pairs = [(src, os.path.join(self.output, *dest.split("/")))]
            elif os.path.isdir(src):
                pairs = []
                for dirpath, dirnames, filenames in os.walk(src):
                    dirnames[:] = [d for d in dirnames if not d.startswith(".")
                                   and not self._hidden(d, os.path.join(dirpath, d))]
                    for name in filenames:
                        full = os.path.join(dirpath, name)
                        if name.startswith(".") or self._hidden(name, full):
                            continue
                        rel = os.path.relpath(full, src)
                        pairs.append((full, os.path.join(self.output, *([p for p in dest.split("/") if p] + [rel]))))
            else:
                self.log("  warn  passthrough source %s does not exist" % os.path.relpath(src, self.config["root"]))
                continue
            for s, d in pairs:
                written.add(os.path.normcase(d))
                if os.path.isfile(d):
                    st, dt = os.stat(s), os.stat(d)
                    if st.st_size == dt.st_size and int(st.st_mtime) == int(dt.st_mtime):
                        continue
                os.makedirs(os.path.dirname(d), exist_ok=True)
                shutil.copy2(s, d)
                copied += 1
        return copied

    def sync_scripts(self, force=False, check=False):
        """Regenerate the import/register regions of the JS entry file.

        Runs on every build when ``scripts.auto`` is true; ``force`` runs it
        even when auto is off (the ``scripts`` command). Returns True if the
        file is (or, with ``check``, would be) changed.
        """
        cfg = scripts.settings(self.config)
        if not (cfg.get("auto") or force):
            return False
        try:
            changed, added, removed, unmatched, entry = scripts.sync(self.config["root"], self.config, write=not check)
        except scripts.ScriptsError as e:
            raise BuildError(str(e))
        rel = _to_posix(os.path.relpath(entry, self.config["root"]))
        for f in unmatched:
            print("[ssg] warn  %s is not in any scripts group, so it is not registered "
                  "(add a pattern to scripts.groups or scripts.exclude)" % f)
        if changed:
            detail = ", ".join(["+ " + a for a in added] + ["- " + r for r in removed]) or "regenerated"
            print("[ssg] %s %s  (%s)" % ("outdated" if check else "update", rel, detail))
        return changed

    def url_filter(self, value, base=None):
        """Eleventy's ``url`` filter: prefix root-relative URLs with pathPrefix."""
        url = liquid.to_str(value)
        prefix = _normalize_prefix(base) if base else self.path_prefix
        if prefix == "/" or not url.startswith("/") or url.startswith("//") or url.startswith(prefix):
            return url
        return prefix.rstrip("/") + url

    def keep_paths(self):
        """Top-level files in the production folder that a deploy never deletes (e.g. CNAME)."""
        if self.mode != "production":
            return set()
        keep = self.config.get("deploy", {}).get("keep", [])
        return {os.path.normcase(os.path.join(self.output, *str(k).strip("/").split("/"))) for k in keep}

    def prune(self, written):
        """Remove files in the output folder that this build did not produce."""
        keep = self.keep_paths()
        for dirpath, dirnames, filenames in os.walk(self.output, topdown=False):
            for name in filenames:
                full = os.path.join(dirpath, name)
                if os.path.normcase(full) not in written and os.path.normcase(full) not in keep:
                    os.remove(full)
            if dirpath != self.output and not os.listdir(dirpath):
                os.rmdir(dirpath)

    def clean(self):
        if os.path.isdir(self.output):
            shutil.rmtree(self.output)
            return True
        return False
