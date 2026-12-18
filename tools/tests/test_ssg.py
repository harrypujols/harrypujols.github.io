"""Unit tests for the site tooling. Run with `make test`."""

import datetime
import os
import shutil
import tempfile
import unittest

from ssglib import liquid, markdown, scripts, site, yamlish


class YamlTests(unittest.TestCase):
    def load_mapping(self, text):
        """yamlish.load, checked to be a mapping (the YAML here is all key: value)."""
        data = yamlish.load(text)
        assert isinstance(data, dict), data
        return data

    def test_scalars_and_nesting(self):
        data = self.load_mapping(
            "title: Hello  # comment\n"
            "count: 3\nratio: 1.5\nflag: true\nnone: ~\n"
            "date: 2024-03-05\n"
            "quoted: \"a: b\"\n"
            "url: http://example.com:8080/x\n"
            "nested:\n  deep:\n    key: value\n"
        )
        self.assertEqual(data["title"], "Hello")
        self.assertEqual(data["count"], 3)
        self.assertEqual(data["ratio"], 1.5)
        self.assertIs(data["flag"], True)
        self.assertIsNone(data["none"])
        self.assertEqual(data["date"], datetime.date(2024, 3, 5))
        self.assertEqual(data["quoted"], "a: b")
        self.assertEqual(data["url"], "http://example.com:8080/x")
        self.assertEqual(data["nested"], {"deep": {"key": "value"}})

    def test_lists(self):
        data = self.load_mapping(
            "tags: [a, 'b', {c: 1}]\n"
            "nav:\n  - title: Home\n    url: /\n  - title: About\n    url: /about/\n"
            "flat:\n- x\n- y\n"
        )
        self.assertEqual(data["tags"], ["a", "b", {"c": 1}])
        self.assertEqual(data["nav"][1], {"title": "About", "url": "/about/"})
        self.assertEqual(data["flat"], ["x", "y"])

    def test_block_scalars(self):
        data = self.load_mapping("lit: |\n  one\n  two\nfold: >-\n  hello\n  world\n")
        self.assertEqual(data["lit"], "one\ntwo\n")
        self.assertEqual(data["fold"], "hello world")


class LiquidTests(unittest.TestCase):
    def render(self, src, **data):
        return liquid.Environment().from_string(src).render(data)

    def test_output_and_filters(self):
        self.assertEqual(self.render("{{ x | default: 'page' }}"), "page")
        self.assertEqual(self.render("{{ x | default: 'page' }}", x=""), "page")
        self.assertEqual(self.render("{{ a.b | upcase }}", a={"b": "hi"}), "HI")
        self.assertEqual(self.render("{{ 'Hello World!' | slugify }}"), "hello-world")
        self.assertEqual(self.render("{{ '<b>' | escape }}"), "&lt;b&gt;")
        self.assertEqual(self.render("{{ 10 | divided_by: 4 }} {{ 10.0 | divided_by: 4 }}"), "2 2.5")
        self.assertEqual(self.render("{{ '2024-01-05' | date: '%B %-d, %Y' }}"), "January 5, 2024")

    def test_jekyll_date_filters(self):
        d = datetime.datetime(2024, 1, 5, 9, 3, 7, tzinfo=datetime.timezone.utc)
        self.assertEqual(self.render("{{ d | date_to_rfc822 }}", d=d), "Fri, 05 Jan 2024 09:03:07 +0000")
        self.assertEqual(self.render("{{ d | date_to_xmlschema }}", d=d), "2024-01-05T09:03:07+00:00")
        self.assertEqual(self.render("{{ d | date_to_string }}", d=d), "5 Jan 2024")
        self.assertEqual(self.render("{{ d | date_to_long_string }}", d=d), "5 January 2024")
        self.assertRegex(self.render("{{ 'now' | date_to_rfc822 }}"), r"^\w{3}, \d\d \w{3} \d{4} \d\d:\d\d:\d\d [+-]\d{4}$")
        self.assertEqual(self.render("{{ 'a&b' | xml_escape }}"), "a&amp;b")

    def test_control_flow(self):
        src = "{% for x in xs %}{% if x > 1 and x < 4 %}{{ x }}{% elsif x == 4 %}!{% endif %}{% endfor %}"
        self.assertEqual(self.render(src, xs=[1, 2, 3, 4]), "23!")
        self.assertEqual(self.render("{% unless a %}no{% endunless %}"), "no")
        self.assertEqual(self.render("{% case n %}{% when 1, 2 %}low{% else %}hi{% endcase %}", n=2), "low")
        self.assertEqual(self.render("{% for i in (1..3) reversed %}{{ forloop.index }}{{ i }}{% endfor %}"), "132231")
        self.assertEqual(self.render("{% if s == empty %}e{% endif %}", s=""), "e")
        # only nil and false are falsy in Liquid
        self.assertEqual(self.render("{% if s %}t{% endif %}", s=""), "t")

    def test_assign_capture_raw_whitespace(self):
        src = "{%- assign a = 'x' -%}\n {% capture c %}[{{ a }}]{% endcapture %}{{ c }}{% raw %}{{ y }}{% endraw %}"
        self.assertEqual(self.render(src), "[x]{{ y }}")

    def test_include(self):
        tmp = tempfile.mkdtemp()
        try:
            with open(os.path.join(tmp, "greet.liquid"), "w") as fh:
                fh.write("Hi {{ name }}")
            env = liquid.Environment([tmp])
            self.assertEqual(env.from_string("{% include 'greet.liquid', name: 'Bo' %}").render({}), "Hi Bo")
            self.assertEqual(env.from_string("{% render 'greet', name: n %}").render({"n": "Al"}), "Hi Al")
        finally:
            shutil.rmtree(tmp)


class MarkdownTests(unittest.TestCase):
    def test_matches_markdown_it(self):
        self.assertEqual(markdown.render("# Hello World\n"), "<h1>Hello World</h1>\n")
        self.assertEqual(
            markdown.render("Some *em*, **strong**, `code` & [a](/x \"T\")."),
            '<p>Some <em>em</em>, <strong>strong</strong>, <code>code</code> &amp; <a href="/x" title="T">a</a>.</p>\n',
        )
        self.assertEqual(
            markdown.render("- one\n- two\n  - nested\n"),
            "<ul>\n<li>one</li>\n<li>two\n<ul>\n<li>nested</li>\n</ul>\n</li>\n</ul>\n",
        )
        self.assertEqual(
            markdown.render("```js\na < b\n```\n"),
            '<pre><code class="language-js">a &lt; b\n</code></pre>\n',
        )
        self.assertEqual(markdown.render("<div>\n*raw*\n</div>\n"), "<div>\n*raw*\n</div>\n")
        self.assertEqual(
            markdown.render("| a | b |\n|---|--:|\n| 1 | 2 |\n"),
            "<table>\n<thead>\n<tr>\n<th>a</th>\n<th style=\"text-align:right\">b</th>\n</tr>\n</thead>\n"
            "<tbody>\n<tr>\n<td>1</td>\n<td style=\"text-align:right\">2</td>\n</tr>\n</tbody>\n</table>\n",
        )


class SiteTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.write("dev/data/global.yml", "title: Site\n")
        self.write("dev/templates/layouts/page.liquid", "<title>{{ title | default: global.title }}</title>{{ content }}")
        self.write("dev/index.md", "---\nlayout: page\n---\n# Hi\n")
        self.write("dev/about.md", "---\nlayout: page\ntitle: About\ntags: nav\n---\nAbout {{ page.url }}\n")
        self.write("dev/skip.md", "---\npermalink: false\n---\nx\n")
        self.write("dev/static/a.txt", "static")
        self.write("site.config.json", '{"passthrough": {"dev/static": "static"}}')

    def tearDown(self):
        shutil.rmtree(self.root)

    def write(self, rel, text):
        path = os.path.join(self.root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def read(self, rel):
        with open(os.path.join(self.root, *rel.split("/")), encoding="utf-8") as fh:
            return fh.read()

    def test_build(self):
        s = site.Site(site.load_config(self.root), log=lambda *a: None)
        pages, copied, _ = s.build()
        self.assertEqual((pages, copied), (2, 1))
        self.assertEqual(self.read("public/index.html"), "<title>Site</title><h1>Hi</h1>\n")
        self.assertEqual(self.read("public/about/index.html"), "<title>About</title><p>About /about/</p>\n")
        self.assertEqual(self.read("public/static/a.txt"), "static")
        self.assertFalse(os.path.exists(os.path.join(self.root, "public", "skip")))

    def test_git_created_date(self):
        import subprocess
        self.write("dev/post.md", "---\ndate: git Created\n---\n{{ page.date | date: '%Y-%m-%d' }}\n")
        env = dict(os.environ, GIT_AUTHOR_DATE="2020-03-04T12:00:00", GIT_COMMITTER_DATE="2020-03-04T12:00:00")
        try:
            for cmd in (["init", "-q"], ["add", "dev/post.md"],
                        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
                subprocess.run(["git"] + cmd, cwd=self.root, env=env, check=True, capture_output=True)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("git not available")
        s = site.Site(site.load_config(self.root), log=lambda *a: None)
        s.build()
        self.assertEqual(self.read("public/post/index.html"), "<p>2020-03-04</p>\n")

    def test_underscore_hidden_in_production_only(self):
        self.write("dev/_draft.md", "---\ntags: nav\n---\ndraft\n")
        self.write("dev/_wip/page.md", "wip\n")
        self.write("dev/list.md", "{% for p in collections.nav %}{{ p.url }} {% endfor %}\n")
        self.write("dev/static/_notes.txt", "n")
        self.write("dev/static/_private/a.txt", "p")
        hidden = ["_draft/index.html", "_wip/page/index.html", "static/_notes.txt", "static/_private/a.txt"]

        def exists(out, rel):
            return os.path.exists(os.path.join(self.root, out, *rel.split("/")))

        site.Site(site.load_config(self.root), log=lambda *a: None).build()
        self.assertTrue(all(exists("public", h) for h in hidden))
        self.assertEqual(sorted(self.read("public/list/index.html")[3:-5].split()), ["/_draft/", "/about/"])

        site.Site(site.load_config(self.root), log=lambda *a: None, mode="production").build()
        self.assertFalse(any(exists("docs", h) for h in hidden))
        self.assertTrue(exists("docs", "static/a.txt"))
        # hidden pages are left out of collections too, so nothing links to them
        self.assertEqual(self.read("docs/list/index.html"), "<p>/about/</p>\n")

        self.write("site.config.json", '{"passthrough": {"dev/static": "static"}, "deploy": {"hideUnderscore": false}}')
        site.Site(site.load_config(self.root), log=lambda *a: None, mode="production").build()
        self.assertTrue(all(exists("docs", h) for h in hidden))

    def test_underscore_template_folders_still_work_in_production(self):
        # Eleventy-style names: hideUnderscore must not hide the data / layouts folders
        for old in ("dev/data", "dev/templates"):
            os.rename(os.path.join(self.root, *old.split("/")),
                      os.path.join(self.root, *old.replace("dev/", "dev/_").split("/")))
        self.write("site.config.json", '{"passthrough": {"dev/static": "static"}, "data": "_data", '
                                       '"includes": "_templates/includes", "layouts": "_templates/layouts"}')
        logged = []
        site.Site(site.load_config(self.root), log=logged.append, mode="production").build()
        self.assertEqual(self.read("docs/index.html"), "<title>Site</title><h1>Hi</h1>\n")
        self.assertFalse([line for line in logged if "hide" in line])

    def test_prune_removes_stale_files(self):
        s = site.Site(site.load_config(self.root), log=lambda *a: None)
        s.build()
        os.remove(os.path.join(self.root, "dev", "about.md"))
        s.build(clean=False)
        self.assertFalse(os.path.exists(os.path.join(self.root, "public", "about")))
        self.assertTrue(os.path.exists(os.path.join(self.root, "public", "index.html")))


class PaginationTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        w = self.write
        w("site.config.json", '{"pagination": {"per_page": 2}, '
          '"autopages": {"tags": {"layout": "tag", "permalink": "/tag/:tag/", "exclude": ["post"]}}}')
        w("dev/templates/layouts/tag.liquid", "{{ title }}:{% for p in paginator.posts %}{{ p.title }},{% endfor %}")
        w("dev/data/items.json", '[{"slug": "a"}, {"slug": "b"}, {"slug": "c"}]')
        for i in range(1, 6):
            extra = "\n  - news" if i <= 3 else ""
            w("dev/posts/p%d.md" % i, "---\ntitle: P%d\ndate: 2024-01-0%d\ntags:\n  - post%s\n---\nOne.\n\nTwo.\n" % (i, i, extra))
        w("dev/index.html", "---\ntitle: Blog\npagination:\n  collection: post\n---\n"
          "{{ title }}|{% for p in paginator.posts %}{{ p.title }} {% endfor %}|{{ paginator.page }}/{{ paginator.total_pages }}"
          "|{{ paginator.previous_page_path }}|{{ paginator.next_page_path }}|{{ paginator.posts.first.excerpt }}")
        w("dev/item.liquid", "---\npagination:\n  data: items\n  size: 1\n  alias: item\npermalink: /items/{{ item.slug }}/\n---\n"
          "{{ item.slug }}|{{ pagination.pageNumber }}|{{ pagination.href.next }}")
        site.Site(site.load_config(self.root), log=lambda *a: None).build()

    def tearDown(self):
        shutil.rmtree(self.root)

    def write(self, rel, text):
        path = os.path.join(self.root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def read(self, rel):
        with open(os.path.join(self.root, "public", *rel.split("/")), encoding="utf-8") as fh:
            return fh.read()

    def test_jekyll_style_collection_pages(self):
        self.assertEqual(self.read("index.html"), "Blog|P5 P4 |1/3||/page/2/|<p>One.</p>")
        self.assertEqual(self.read("page/2/index.html"), "Blog - page 2|P3 P2 |2/3|/|/page/3/|<p>One.</p>")
        self.assertEqual(self.read("page/3/index.html"), "Blog - page 3|P1 |3/3|/page/2/||<p>One.</p>")

    def test_eleventy_style_data_pages(self):
        self.assertEqual(self.read("items/a/index.html"), "a|0|/items/b/")
        self.assertEqual(self.read("items/c/index.html"), "c|2|")

    def test_tag_autopages(self):
        self.assertEqual(self.read("tag/news/index.html"), "news:P3,P2,")
        self.assertEqual(self.read("tag/news/page/2/index.html"), "news - page 2:P1,")
        self.assertFalse(os.path.exists(os.path.join(self.root, "public", "tag", "post")))

    def test_trail_and_url_helpers(self):
        from ssglib import pagination
        spec = pagination.Spec({"enabled": True, "per_page": 1, "trail": {"before": 1, "after": 1}}, {})
        chunks = [[1], [2], [3], [4], [5]]
        urls = ["/", "/page/2/", "/page/3/", "/page/4/", "/page/5/"]
        ctx = pagination.build_contexts(spec, chunks, urls, [1, 2, 3, 4, 5], [None] * 5)
        self.assertEqual([t["num"] for t in ctx[0][0]["page_trail"]], [1, 2, 3])
        self.assertEqual([t["num"] for t in ctx[2][0]["page_trail"]], [2, 3, 4])
        self.assertEqual([t["num"] for t in ctx[4][0]["page_trail"]], [3, 4, 5])
        self.assertEqual(pagination.suffix_url("/blog/", "/page/:num/", 2), "/blog/page/2/")
        self.assertEqual(pagination.suffix_url("/blog.html", "p:num.html", 3), "/p3.html")


class PermalinkAndDeployTests(unittest.TestCase):
    """Output placement follows Eleventy 3's permalink rules."""

    CASES = [
        # (source, front matter, expected output file, expected page.url)
        ("index.md", "", "index.html", "/"),
        ("about.md", "", "about/index.html", "/about/"),
        ("blog/index.md", "", "blog/index.html", "/blog/"),
        ("blog/post.md", "", "blog/post/index.html", "/blog/post/"),
        ("trailing.md", "permalink: /custom/path/", "custom/path/index.html", "/custom/path/"),
        ("explicit.md", "permalink: /about-us.html", "about-us.html", "/about-us.html"),
        ("feed.md", "permalink: /feed.xml", "feed.xml", "/feed.xml"),
        ("noslash.md", "permalink: relative/dir/", "relative/dir/index.html", "/relative/dir/"),
        ("blog/deep/nested.md", "permalink: /top-level/", "top-level/index.html", "/top-level/"),
        ("withindex.md", "permalink: /resource/index.html", "resource/index.html", "/resource/"),
        ("templated.md", "title: Hello World\npermalink: /posts/{{ title | slugify }}/", "posts/hello-world/index.html", "/posts/hello-world/"),
        ("bare.md", "permalink: /raw\neleventyAllowMissingExtension: true", "raw", "/raw"),
    ]

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.write("site.config.json", '{"deploy": {"output": "docs", "pathPrefix": "/repo/"}}')
        self.write("dev/templates/layouts/page.liquid",
                   '<link href="/css/a.css"><a href="{{ page.url }}">x</a><a href="https://e.com/">e</a>'
                   '<img srcset="/a.png 1x, /b.png 2x"><script>var u = "/raw";</script>{{ content }}')
        for src, front, _, _ in self.CASES:
            self.write("dev/" + src, "---\nlayout: page\n%s\n---\n{{ page.url }}|{{ '/x/' | url }}\n" % front)
        self.write("dev/hidden.md", "---\npermalink: false\n---\nx\n")

    def tearDown(self):
        shutil.rmtree(self.root)

    def write(self, rel, text):
        path = os.path.join(self.root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def read(self, rel):
        with open(os.path.join(self.root, *rel.split("/")), encoding="utf-8") as fh:
            return fh.read()

    def build(self, mode="development"):
        s = site.Site(site.load_config(self.root), log=lambda *a: None, mode=mode)
        s.build(clean=(mode == "development"))
        return s

    def files(self, folder):
        found = set()
        for dirpath, _, names in os.walk(os.path.join(self.root, folder)):
            for n in names:
                found.add(os.path.relpath(os.path.join(dirpath, n), os.path.join(self.root, folder)).replace(os.sep, "/"))
        return found

    def test_output_placement(self):
        self.build()
        for src, _, out, url in self.CASES:
            self.assertIn(">%s|/x/" % url, self.read("public/" + out), src)
        self.assertEqual(self.files("public"), {c[2] for c in self.CASES})

    def test_missing_extension_is_an_error(self):
        self.write("dev/bad.md", "---\npermalink: /about-bare\n---\nx\n")
        with self.assertRaises(site.BuildError) as cm:
            self.build()
        self.assertIn("no file extension", str(cm.exception))

    def test_deploy_builds_docs_with_prefix(self):
        self.build()
        self.write("docs/CNAME", "example.com")
        self.write("docs/stale/old.html", "old")
        self.build("production")
        # same layout as development, plus .nojekyll and the kept CNAME; stale files removed
        self.assertEqual(self.files("docs"), self.files("public") | {".nojekyll", "CNAME"})
        html = self.read("docs/custom/path/index.html")
        self.assertIn('<link href="/repo/css/a.css">', html)
        self.assertIn('<a href="/repo/custom/path/">', html)
        self.assertIn('<a href="https://e.com/">', html)
        self.assertIn('srcset="/repo/a.png 1x, /repo/b.png 2x"', html)
        self.assertIn('var u = "/raw";', html)          # scripts untouched
        self.assertIn("/custom/path/|/repo/x/", html)     # page.url unprefixed, url filter prefixed
        self.assertNotIn("/repo/", self.read("public/custom/path/index.html"))


ENTRY = """const FRAMEWORK = {};
// ssg:imports:begin
// ssg:imports:end

((window, APP) => {
  // ssg:register:begin
  // ssg:register:end

  APP.start.run(APP);
})(window, FRAMEWORK, undefined);
"""


class ScriptsTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.write("dev/js/scripts.js", ENTRY)
        for f in ("app/components.js", "app/run.js", "directives/breakpoint.js",
                  "directives/resize-stop.js", "components/test.js"):
            self.write("dev/js/" + f, "export default 1;\n")
        self.write("dev/js/json/data.json", "{}")
        self.config = {"root": self.root}

    def tearDown(self):
        shutil.rmtree(self.root)

    def write(self, rel, text):
        path = os.path.join(self.root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def entry(self):
        with open(os.path.join(self.root, "dev", "js", "scripts.js"), encoding="utf-8") as fh:
            return fh.read()

    def test_generates_imports_and_groups(self):
        changed, added, removed, unmatched, _ = scripts.sync(self.root, self.config)
        self.assertTrue(changed)
        self.assertEqual(unmatched, [])
        text = self.entry()
        self.assertIn('import components from "./app/components.js";\nimport breakpoint from', text)
        self.assertIn('import resizeStop from "./directives/resize-stop.js";', text)
        self.assertIn("  APP.directives = {\n    components,\n    breakpoint,\n    resizeStop,\n  };", text)
        self.assertIn("  APP.components = {\n    test,\n  };", text)
        self.assertIn("  APP.start = {\n    run,\n  };", text)
        self.assertTrue(text.startswith("const FRAMEWORK = {};"))       # hand-written parts kept
        self.assertIn("  APP.start.run(APP);", text)
        self.assertFalse(scripts.sync(self.root, self.config)[0])         # second run: no change

    def test_add_remove_and_name_clash(self):
        scripts.sync(self.root, self.config)
        self.write("dev/js/components/breakpoint.js", "export default 1;\n")
        os.remove(os.path.join(self.root, "dev", "js", "directives", "resize-stop.js"))
        _, added, removed, _, _ = scripts.sync(self.root, self.config)
        self.assertEqual(added, ["./components/breakpoint.js"])
        self.assertEqual(removed, ["./directives/resize-stop.js"])
        text = self.entry()
        self.assertIn('import directivesBreakpoint from "./directives/breakpoint.js";', text)
        self.assertIn("breakpoint: componentsBreakpoint,", text)
        self.assertNotIn("resize", text)

    def test_unmatched_excluded_and_errors(self):
        self.write("dev/js/utils/helper.js", "export default 1;\n")
        self.write("dev/js/components/skip.test.js", "export default 1;\n")
        cfg = {"root": self.root, "scripts": {"exclude": ["**/*.test.js"]}}
        _, _, _, unmatched, _ = scripts.sync(self.root, cfg)
        self.assertEqual(unmatched, ["utils/helper.js"])
        self.assertNotIn("skip", self.entry())
        self.write("dev/js/components/sub/test.js", "export default 1;\n")
        with self.assertRaises(scripts.ScriptsError):
            scripts.sync(self.root, cfg)
        self.write("dev/js/scripts.js", "console.log(1);\n")
        os.remove(os.path.join(self.root, "dev", "js", "components", "sub", "test.js"))
        with self.assertRaises(scripts.ScriptsError) as cm:
            scripts.sync(self.root, cfg)
        self.assertIn("markers", str(cm.exception))

    def test_underscore_files_not_imported(self):
        self.write("dev/js/components/_wip.js", "export default 1;\n")
        self.write("dev/js/_lab/thing.js", "export default 1;\n")
        _, _, _, unmatched, _ = scripts.sync(self.root, self.config)
        self.assertEqual(unmatched, [])
        self.assertNotIn("wip", self.entry())
        self.assertNotIn("_lab", self.entry())
        cfg = {"root": self.root, "deploy": {"hideUnderscore": False}}
        _, added, _, _, _ = scripts.sync(self.root, cfg)
        self.assertEqual(added, ["./components/_wip.js"])

    def test_auto_off_leaves_file_alone_on_build(self):
        self.write("dev/index.md", "# Hi\n")
        self.write("site.config.json", '{"scripts": {"auto": false}}')
        s = site.Site(site.load_config(self.root), log=lambda *a: None)
        s.build()
        self.assertEqual(self.entry(), ENTRY)
        self.assertTrue(s.sync_scripts(force=True))                       # `make scripts` still works
        self.assertIn("APP.components = {", self.entry())


if __name__ == "__main__":
    unittest.main()
