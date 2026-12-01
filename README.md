# Super Default Boilerplate

A boilerplate for new HTML / CSS / JS projects, built with a tiny local
static site generator. **No npm, no `node_modules`, no third-party packages.**
The tooling is plain Python 3 that uses only the standard library, and it
lives in this repo under [`tools/`](tools/). You can read every line that runs.

## Requirements

- **Python 3.8+**
- **Make** (optional, for convenience)

| OS      | Python                                                     | Make                                                    |
| ------- | ---------------------------------------------------------- | ------------------------------------------------------- |
| macOS   | included with Xcode Command Line Tools (`xcode-select --install`) | included with the same tools                     |
| Linux   | preinstalled on most distros (`python3`)                   | preinstalled, or `build-essential` / `make`             |
| Windows | [python.org](https://www.python.org/downloads/) or `winget install Python.Python.3.12` | `winget install GnuWin32.Make`, Git Bash, or WSL; or skip Make (see below) |

Run `make check` to confirm Python is suitable.

## Usage

```sh
make start   # build, serve on http://localhost:8080, live-reload on change
make build   # clean ./public and build the site (development)
make deploy  # production build into ./docs (PREFIX=/my-repo/ for a sub-path)
make clean   # delete ./public
make scripts # update the imports in dev/js/scripts.js now (works with auto off too)
make test    # run the tooling's unit tests
make help    # list targets
```

`make start PORT=3000` picks another port. If the port is taken, the next free
one is used.

### Without Make

Every target is a one-line call to the same script:

```sh
python3 tools/ssg.py build
python3 tools/ssg.py deploy --path-prefix /my-repo/
python3 tools/ssg.py serve --port 8080
python3 tools/ssg.py clean
python3 tools/ssg.py scripts [--check]
```

On Windows use `python` (or `py`) instead of `python3`.

## Project layout

```
dev/                      source
  _data/                  global data: *.json, *.yml, *.yaml  (global.yml -> {{ global.title }})
  _templates/includes/    partials for {% include %} / {% render %}
  _templates/layouts/     layouts, referenced with `layout: page` in front matter
  assets/ css/ js/        copied to ./public unchanged
  index.md                pages: .md, .html, .liquid
public/                   development build (git-ignored)
docs/                     production build from `make deploy` (commit it for GitHub Pages)
site.config.json          folders, passthrough copies, deploy settings, dev server port
tools/ssg.py              command-line entry point
tools/ssglib/             the generator (YAML, Liquid, Markdown, builder, server, scripts.js sync)
tools/tests/              unit tests
```

## How pages are built

The behaviour matches Eleventy, which this project used before. The current
output is byte-for-byte identical.

- **Front matter** is YAML between `---` lines at the top of a page.
- **Data cascade**, lowest to highest priority: global data, layout front
  matter, directory data (`blog/blog.json`, `blog/blog.11tydata.yml`),
  template data (`post.11tydata.json`), page front matter.
- **Templates**: `.md`, `.html` and `.liquid` go through Liquid first.
  Markdown is then converted to HTML (CommonMark plus GFM tables and
  strikethrough, raw HTML allowed).
- **Layouts** wrap the page as `{{ content }}` and can have their own
  `layout:` to chain.
- **URLs** follow Eleventy's rules. A permalink is always relative to the
  output folder, never to the page's own folder:

  | Source / front matter                  | Output file                    | `page.url`        |
  | -------------------------------------- | ------------------------------ | ----------------- |
  | `about.md`                             | `about/index.html`             | `/about/`         |
  | `blog/index.md`                        | `blog/index.html`              | `/blog/`          |
  | `permalink: /custom/path/`             | `custom/path/index.html`       | `/custom/path/`   |
  | `permalink: relative/dir/`             | `relative/dir/index.html`      | `/relative/dir/`  |
  | `permalink: /about-us.html`            | `about-us.html`                | `/about-us.html`  |
  | `permalink: /feed.xml`                 | `feed.xml`                     | `/feed.xml`       |
  | `permalink: /resource/index.html`      | `resource/index.html`          | `/resource/`      |
  | `permalink: /posts/{{ title \| slugify }}/` | `posts/hello-world/index.html` | `/posts/hello-world/` |
  | `permalink: false`                     | not written (still in collections) | `false`       |
  | `permalink: /resource`                 | **error**: no file extension   |                   |

  As in Eleventy 3, a permalink with no extension and no trailing slash stops
  the build. Add `eleventyAllowMissingExtension: true` to the front matter to
  write such a file anyway, or set `"allowMissingExtensions": true` in
  `site.config.json` to allow it everywhere.
- **Collections**: `tags: post` puts a page in `collections.post`. Every page
  is in `collections.all`, sorted by `date`. Items expose `url`, `data`,
  `date`, `fileSlug`, `inputPath` and `templateContent`.
- **`page`** variable: `url`, `inputPath`, `outputPath`, `fileSlug`,
  `filePathStem`, `date`.

### Liquid support

Output `{{ x | filter: arg }}` and tags `if/elsif/else`, `unless`,
`case/when`, `for` (with `limit`, `offset`, `reversed`, ranges, `forloop`, and
`else`), `break`, `continue`, `assign`, `capture`, `increment`, `decrement`,
`cycle`, `comment`, `raw`, `include`, `render`, `echo` and `liquid`. Use
`{{-` / `-%}` to trim whitespace.

Filters: the standard Liquid set (`default`, `upcase`, `downcase`,
`capitalize`, `append`, `prepend`, `replace`, `remove`, `split`, `join`,
`size`, `first`, `last`, `sort`, `where`, `map`, `uniq`, `reverse`, `slice`,
`truncate`, `truncatewords`, `escape`, `strip_html`, `date`, `plus`, `minus`,
`times`, `divided_by`, `modulo`, `round`, and more). It also has Eleventy's
`slugify`, `url` and `log`, plus `json`.

Not supported: Nunjucks and JavaScript data files.

## Development vs. production

| Command       | Output    | Mode          | Notes                                                    |
| ------------- | --------- | ------------- | -------------------------------------------------------- |
| `make start`  | `public/` | development   | live reload injected                                     |
| `make build`  | `public/` | development   | wiped and rebuilt each time                              |
| `make deploy` | `docs/`   | production    | `pathPrefix` applied, `.nojekyll` added, `CNAME` kept     |

Configure the production build in the `deploy` block of `site.config.json`:

```json
"deploy": {
  "output": "docs",
  "pathPrefix": "/",
  "nojekyll": true,
  "keep": ["CNAME"]
}
```

- **`pathPrefix`**: set this when the site is served from a sub-path, such
  as a GitHub Pages project site at `https://user.github.io/my-repo/`. Use
  `"/my-repo/"`, or pass it once with `make deploy PREFIX=/my-repo/`.
  - Files are written to the same places as in development. Only URLs change,
    the same way Eleventy's HTML base plugin works.
  - Root-relative URLs in HTML attributes (`href`, `src`, `srcset`, `action`,
    `poster`, ...) get the prefix, so `/css/styles.css` becomes
    `/my-repo/css/styles.css`.
  - Full URLs, `//cdn` links, relative paths, and anything inside `<script>`,
    `<style>`, `<pre>` and `<textarea>` are left alone.
  - The `url` filter also adds the prefix (`{{ "/about/" | url }}`).
    `page.url` stays unprefixed, as in Eleventy.
  - URLs inside CSS and JavaScript files are not rewritten. Use relative
    URLs in CSS. In JS modules, resolve paths against the module itself, as
    `dev/js/app/run.js` does:
    `new URL("../json/data.json", import.meta.url)`. A plain relative
    `fetch("js/...")` resolves against the page instead, so it breaks on
    nested pages.
- **`nojekyll`** writes an empty `docs/.nojekyll`, so GitHub Pages serves the
  files as they are. Without it, Pages runs Jekyll and drops anything whose
  name starts with `_`.
- **`keep`** lists files in `docs/` that a deploy never deletes, such as the
  `CNAME` file for a custom domain. Everything else in `docs/` that the build
  did not produce is removed.

Templates can check the mode:
`{% if env.production %}<script src="/analytics.js"></script>{% endif %}`.
`env` has `mode`, `production`, `development` and `pathPrefix`.

To publish with GitHub Pages: run `make deploy`, commit `docs/`, then in the
repository settings choose **Pages > Deploy from a branch > `main` / `/docs`**.

## JavaScript entry file (scripts.js)

`dev/js/scripts.js` imports every module in the js folders and registers it
on `APP`. When you add or remove a `.js` file, the build updates the imports
and the `APP.*` lists for you. This happens on `make build`, `make deploy`,
and live while `make start` is running.

The tool only rewrites the text between two pairs of marker comments. The
rest of the file is yours to edit:

```js
// ssg:imports:begin
import breakpoint from "./directives/breakpoint.js";
// ...
// ssg:imports:end

((window, APP) => {
  // ssg:register:begin
  APP.directives = { breakpoint, /* ... */ };
  // ...
  // ssg:register:end

  APP.start.run(APP);   // hand-written, never touched
})(window, FRAMEWORK, undefined);
```

**Which group a file joins** is set in `site.config.json`. Paths are
relative to `dev/js/`:

```json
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
```

- Each group becomes `APP.<group>`. A file joins the first group whose
  pattern matches it. Exact paths beat globs, which is why
  `app/components.js` is a directive while the rest of `app/` goes to
  `APP.start`.
- Within a group, files named exactly come first in the order listed, then
  glob matches in alphabetical order.
- `**` matches subfolders, so `components/forms/input.js` is registered as
  `APP.components.input`.
- **Names** come from the file name in camelCase: `scroll-spy.js` becomes
  `scrollSpy`. For components this is also the `data-js` value that activates
  them (`data-js="scrollSpy"`).
- If the same name appears in two groups, the imports get the group as a
  prefix (`import componentsBreakpoint ...`) and are registered as
  `breakpoint: componentsBreakpoint`. Two files with the same name in one
  group stop the build with an error.
- A `.js` file that no group covers, such as a new `utils/` folder, is not
  registered. The build prints a warning naming it. Add a group for it, or
  add it to `exclude` (e.g. `"**/*.test.js"`) to silence the warning.
- Files in `json/` and other non-JS files are ignored.

**To manage scripts.js by hand**, set `"auto": false`. Builds then leave
the file alone, and the markers become optional. While auto is off:

- `make scripts` still updates the file once, on demand.
- `python3 tools/ssg.py scripts --check` only reports whether the file is out
  of date, exiting 1 if so, which is handy in CI.

## Pagination

Add a `pagination` block to a page's front matter. It works the way
Jekyll's [paginate-v2](https://github.com/sverrirs/jekyll-paginate-v2) does,
and it also understands Eleventy's `data` / `size` / `alias` style.

### Paginating a collection (Jekyll style)

```liquid
---
title: Blog
pagination:
  collection: post        # a tag name, or "all"
  per_page: 5
---
{% for post in paginator.posts %}
  <h2><a href="{{ post.url }}">{{ post.title }}</a></h2>
  {{ post.excerpt }}
{% endfor %}

{% if paginator.previous_page %}<a href="{{ paginator.previous_page_path }}">Newer</a>{% endif %}
{% for p in paginator.page_trail %}
  <a href="{{ p.path }}"{% if p.num == paginator.page %} aria-current="page"{% endif %}>{{ p.num }}</a>
{% endfor %}
{% if paginator.next_page %}<a href="{{ paginator.next_page_path }}">Older</a>{% endif %}
```

Page 1 keeps the template's own URL. Later pages add the pagination permalink
to it, so `/blog/` is followed by `/blog/page/2/`, `/blog/page/3/` and so on.

| Option                    | Default                | Meaning                                                    |
| ------------------------- | ---------------------- | ---------------------------------------------------------- |
| `collection`              | `all`                  | which collection (tag) to paginate                          |
| `per_page` (or `size`)    | `10`                   | items per page                                              |
| `permalink`               | `/page/:num/`          | URL of pages 2+, relative to the first page                 |
| `title`                   | `:title - page :num`   | title of pages 2+ (`:title` is the original title)          |
| `sort_field`              | `date`                 | any field, e.g. `title` or `data.order`                     |
| `sort_reverse`            | `true`                 | newest first                                                |
| `tag` / `tags`            |                        | only items with this tag (or all of these tags)             |
| `category` / `categories` |                        | only items whose `category` / `categories` match            |
| `where`                   |                        | field filters, e.g. `where: {draft: false}`                 |
| `offset`, `limit`         |                        | skip the first N items / stop after N items                 |
| `trail`                   | `{before: 2, after: 2}`| how many page links `paginator.page_trail` holds            |

The defaults can be changed for the whole site in the `pagination` block of
`site.config.json`.

**`paginator`** has `page`, `per_page`, `posts` (also `items`),
`total_posts`, `total_pages`, `previous_page`, `previous_page_path`,
`next_page`, `next_page_path`, `first_page`, `first_page_path`, `last_page`,
`last_page_path`, `page_trail` and `pages`. Each entry in `page_trail` and
`pages` has `num`, `path` and `title`.

Collection items can be read Jekyll style or Eleventy style: `post.title` and
`post.data.title` both work. Items also have `post.excerpt`. That is the
`excerpt` front matter value if there is one, otherwise the content before
`<!--more-->`, otherwise the first paragraph.

### Paginating any data (Eleventy style)

```liquid
---
pagination:
  data: products          # a dot path into the data cascade, e.g. global.products, or a list
  size: 1
  alias: product
permalink: /products/{{ product.slug }}/
---
<h1>{{ product.name }}</h1>
<a href="{{ pagination.href.next }}">Next</a>
```

When the page's `permalink` uses Liquid and no `pagination.permalink` is set,
the permalink is rendered once for every page.

The **`pagination`** object has `items`, `pageNumber` (starts at 0), `pages`,
`hrefs`, `href.previous`, `href.next`, `href.first`, `href.last`, `size`
and `alias`.

More options:

- `reverse: true` reverses the order.
- `resolve: values` paginates a mapping's values instead of its keys.
- `exclude: [...]` drops items.
- `addAllPagesToCollections: true` puts every page in collections, not only
  the first one.
- `generatePageOnEmptyData: true` still writes a page when there is no data.

`paginator` is set here too, so the same navigation markup works in both
styles.

### Tag and category pages (autopages)

To generate a paginated listing for every tag and/or category, add them to
`site.config.json`:

```json
"autopages": {
  "tags":       { "layout": "tag", "permalink": "/tag/:tag/", "title": "Posts tagged :tag", "per_page": 10, "exclude": ["post"] },
  "categories": { "layout": "category", "permalink": "/category/:cat/", "title": "Category :cat" }
}
```

The layout (`dev/_templates/layouts/tag.liquid`) uses `paginator` just like
the blog example above. In the `permalink`, `:tag` / `:cat` is replaced with
the slugified name. `{{ tag }}` / `{{ category }}` holds the raw name. All
categories are also available as `{{ categories.<name> }}`.

## Updating

```sh
git pull
```

There are no dependencies to update.
