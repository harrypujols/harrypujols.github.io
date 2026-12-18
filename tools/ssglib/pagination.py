"""Pagination, modelled on jekyll-paginate-v2 with Eleventy compatibility.

A template turns on pagination with a ``pagination`` block in its front
matter. Two flavours share one implementation:

Jekyll style (paginate a collection)::

    pagination:
      collection: post        # tag name, or "all" (default from site.config.json)
      per_page: 5
      permalink: /page/:num/  # appended to the template's own URL for pages 2+
      sort_field: date
      sort_reverse: true
      tag: featured           # optional filters: tag(s), category(ies), where
      title: ":title - page :num"
      trail: {before: 2, after: 2}

    -> {{ paginator.posts }}, paginator.next_page_path, paginator.page_trail ...

Eleventy style (paginate any data)::

    pagination:
      data: global.products   # dot path into the data cascade, or a list
      size: 1
      alias: product
    permalink: /products/{{ product.slug }}/

    -> {{ pagination.items }}, pagination.href.next, {{ product }} ...

Both ``paginator`` and ``pagination`` are available whichever style is used.
"""

import copy

from . import liquid

DEFAULTS = {
    "collection": "all",
    "per_page": 10,
    "permalink": "/page/:num/",
    "title": ":title - page :num",
    "sort_field": "date",
    "sort_reverse": True,
    "trail": {"before": 2, "after": 2},
}

_KNOWN = {
    "enabled", "collection", "collections", "data", "size", "per_page", "permalink", "title",
    "sort_field", "sort_reverse", "reverse", "tag", "tags", "category", "categories", "where",
    "exclude", "filter", "offset", "limit", "alias", "resolve", "trail", "before", "after",
    "addAllPagesToCollections", "add_all_pages_to_collections", "generatePageOnEmptyData",
    "generate_page_on_empty", "debug",
}


class PaginationError(Exception):
    pass


class Spec:
    """Normalised pagination settings for one template."""

    def __init__(self, raw, defaults, where=""):
        if raw is True:
            raw = {"enabled": True}
        unknown = sorted(set(raw) - _KNOWN)
        if unknown:
            raise PaginationError("%s: unknown pagination option(s): %s" % (where, ", ".join(unknown)))
        self.raw = raw
        self.where = where
        self.data_path = raw.get("data")
        self.mode = "data" if self.data_path is not None else "collection"
        d = dict(DEFAULTS)
        d.update(defaults or {})

        self.collection = raw.get("collection", raw.get("collections", d["collection"]))
        size = raw.get("size", raw.get("per_page"))
        if size is None:
            size = 1 if self.mode == "data" else d["per_page"]
        try:
            self.size = int(size)
        except (TypeError, ValueError):
            raise PaginationError("%s: pagination size must be a number" % where)
        if self.size < 1:
            raise PaginationError("%s: pagination size must be at least 1" % where)

        # URL strategy: explicit Jekyll-style suffix, else Eleventy-style permalink template
        self.suffix = raw.get("permalink")
        self.default_suffix = d["permalink"]

        if "title" in raw:
            self.title = raw["title"]
        else:
            self.title = d["title"] if self.mode == "collection" else None

        if self.mode == "collection":
            self.sort_field = raw.get("sort_field", d["sort_field"])
            self.sort_reverse = bool(raw.get("sort_reverse", raw.get("reverse", d["sort_reverse"])))
        else:
            self.sort_field = raw.get("sort_field")
            self.sort_reverse = bool(raw.get("sort_reverse", raw.get("reverse", False)))

        self.tags = _as_list(raw.get("tags", raw.get("tag")))
        self.categories = _as_list(raw.get("categories", raw.get("category")))
        self.where_clause = raw.get("where") or {}
        if not isinstance(self.where_clause, dict):
            raise PaginationError("%s: pagination.where must be a mapping of field: value" % where)
        self.exclude = _as_list(raw.get("exclude", raw.get("filter")))
        self.offset = int(raw.get("offset", 0) or 0)
        self.limit = raw.get("limit")
        self.alias = raw.get("alias")
        self.resolve = raw.get("resolve", "keys")
        trail = raw.get("trail", d["trail"])
        if not isinstance(trail, dict):
            trail = {}
        self.trail_before = int(trail.get("before", raw.get("before", 2)))
        self.trail_after = int(trail.get("after", raw.get("after", 2)))
        self.add_all = bool(raw.get("addAllPagesToCollections", raw.get("add_all_pages_to_collections", False)))
        empty_default = self.mode == "collection"
        self.page_on_empty = bool(raw.get("generatePageOnEmptyData", raw.get("generate_page_on_empty", empty_default)))

    @property
    def needs_collections(self):
        if self.mode == "collection":
            return True
        return isinstance(self.data_path, str) and self.data_path.split(".")[0] == "collections"


def parse(raw, defaults, where=""):
    """Return a Spec, or None if the template does not paginate."""
    if raw is None or raw is False:
        return None
    if raw is True:
        return Spec(raw, defaults, where)
    if not isinstance(raw, dict):
        raise PaginationError("%s: pagination must be a mapping" % where)
    if raw.get("enabled") is False:
        return None
    if "data" not in raw and not raw.get("enabled") and "collection" not in raw and "collections" not in raw:
        return None
    return Spec(raw, defaults, where)


def _as_list(v):
    if v is None or v == "":
        return []
    if isinstance(v, (list, tuple)):
        return list(v)
    return [v]


def _lookup(obj, path):
    for part in str(path).split("."):
        obj = liquid._prop(obj, part)
        if obj is None:
            return None
    return obj


def _field(item, name):
    v = _lookup(item, name)
    if v is None and isinstance(item, dict) and isinstance(item.get("data"), dict):
        v = _lookup(item["data"], name)
    return v


def _matches(value, expected):
    value = liquid._unlazy(value)
    if isinstance(expected, (list, tuple)):
        return any(_matches(value, e) for e in expected)
    if isinstance(value, (list, tuple)):
        return expected in value
    return value == expected


def select_items(spec, data, collections, self_input_path=None):
    """Resolve the item list for a spec (filtered, sorted, sliced)."""
    if spec.mode == "data":
        if isinstance(spec.data_path, (list, tuple)):
            source = list(spec.data_path)
        else:
            scope = dict(data)
            scope["collections"] = collections or {}
            source = _lookup(scope, spec.data_path)
            if source is None:
                raise PaginationError("%s: pagination data %r not found" % (spec.where, spec.data_path))
        source = liquid._unlazy(source)
        if isinstance(source, dict):
            items = list(source.values()) if spec.resolve == "values" else list(source.keys())
        elif isinstance(source, (list, tuple)):
            items = list(source)
        else:
            raise PaginationError("%s: pagination data %r is not a list or mapping" % (spec.where, spec.data_path))
    else:
        name = str(spec.collection)
        items = list((collections or {}).get(name, []))
        # never list the paginating template (or other paginated listings) in itself
        items = [i for i in items if not (isinstance(i, dict) and (
            i.get("inputPath") == self_input_path or (isinstance(i.get("data"), dict) and i["data"].get("pagination"))))]

    for tag in spec.tags:
        items = [i for i in items if _matches(_field(i, "tags"), tag)]
    for cat in spec.categories:
        items = [i for i in items if _matches(_field(i, "categories"), cat) or _matches(_field(i, "category"), cat)]
    for key, expected in spec.where_clause.items():
        items = [i for i in items if _matches(_field(i, key), expected)]
    if spec.exclude:
        items = [i for i in items if i not in spec.exclude]

    if spec.sort_field:
        key = liquid._sort_key()
        items = sorted(items, key=lambda i: key(_field(i, spec.sort_field)))
    if spec.sort_reverse:
        items = list(reversed(items))
    if spec.offset:
        items = items[spec.offset:]
    if spec.limit not in (None, "", 0):
        items = items[: int(spec.limit)]
    return items


def chunk(items, size, page_on_empty):
    chunks = [items[i:i + size] for i in range(0, len(items), size)]
    if not chunks and page_on_empty:
        chunks = [[]]
    return chunks


def suffix_url(base_url, suffix, num):
    """Jekyll-style: append ``/page/:num/`` to the first page's URL."""
    base = base_url if base_url.endswith("/") else base_url.rsplit("/", 1)[0] + "/"
    tail = str(suffix).replace(":num", str(num)).lstrip("/")
    return base + tail


def build_contexts(spec, chunks, urls, items, titles):
    """Return per-page (paginator, pagination) dicts. ``urls`` is 1-based-by-index list."""
    total_pages = len(chunks)
    out = []

    def path(n):
        return urls[n - 1] if 1 <= n <= total_pages else None

    all_pages = [{"num": n, "path": path(n), "title": titles[n - 1]} for n in range(1, total_pages + 1)]

    for idx, page_items in enumerate(chunks):
        n = idx + 1
        prev_n = n - 1 if n > 1 else None
        next_n = n + 1 if n < total_pages else None

        span = spec.trail_before + spec.trail_after + 1
        if total_pages <= span:
            start, end = 1, total_pages
        else:
            start = max(1, n - spec.trail_before)
            end = start + span - 1
            if end > total_pages:
                end = total_pages
                start = end - span + 1
        trail = all_pages[start - 1:end]

        paginator = {
            "page": n,
            "per_page": spec.size,
            "posts": page_items,
            "items": page_items,
            "total_posts": len(items),
            "total_items": len(items),
            "total_pages": total_pages,
            "previous_page": prev_n,
            "previous_page_path": path(prev_n) if prev_n else None,
            "next_page": next_n,
            "next_page_path": path(next_n) if next_n else None,
            "first_page": 1,
            "first_page_path": path(1),
            "last_page": total_pages,
            "last_page_path": path(total_pages),
            "page_trail": trail,
            "pages": all_pages,
        }
        href = {
            "previous": path(prev_n) if prev_n else None,
            "next": path(next_n) if next_n else None,
            "first": path(1),
            "last": path(total_pages),
        }
        pagination = {
            "items": page_items,
            "pageNumber": idx,
            "pages": chunks,
            "hrefs": list(urls),
            "href": href,
            "size": spec.size,
            "data": spec.data_path if isinstance(spec.data_path, str) else None,
            "alias": spec.alias,
            "previous": chunks[idx - 1] if idx > 0 else None,
            "next": chunks[idx + 1] if idx + 1 < total_pages else None,
            "first": chunks[0],
            "last": chunks[-1],
            "previousPageHref": href["previous"],
            "nextPageHref": href["next"],
            "firstPageHref": href["first"],
            "lastPageHref": href["last"],
            "pageLinks": [p["path"] for p in trail],
        }
        out.append((paginator, pagination))
    return out


def page_title(spec, original, num):
    if num == 1 or not spec.title or not original:
        return original
    return str(spec.title).replace(":title", str(original)).replace(":num", str(num))


def page_data(base, spec, page_items, idx):
    """Data for one generated page before URLs are known (for permalinks)."""
    data = copy.copy(base)
    data["pagination"] = {"items": page_items, "pageNumber": idx, "size": spec.size, "alias": spec.alias}
    if spec.alias:
        data[spec.alias] = page_items[0] if spec.size == 1 and page_items else (None if spec.size == 1 else page_items)
    return data
