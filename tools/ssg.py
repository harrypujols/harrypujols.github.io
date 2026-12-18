#!/usr/bin/env python3
"""ssg - the boilerplate's static site generator (Python 3.8+, standard library only).

Usage:
    python3 tools/ssg.py build   [--config FILE] [--quiet]
    python3 tools/ssg.py deploy  [--config FILE] [--quiet] [--path-prefix /repo/]
    python3 tools/ssg.py serve   [--config FILE] [--port N] [--host H] [--verbose]
    python3 tools/ssg.py clean   [--config FILE]
    python3 tools/ssg.py scripts [--config FILE] [--check]

Settings live in site.config.json at the project root.
"""

import argparse
import os
import sys

if sys.version_info < (3, 8):
    sys.exit("ssg needs Python 3.8 or newer (found %s)" % sys.version.split()[0])

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from ssglib import site as sitelib  # noqa: E402


def main(argv=None):
    # show progress immediately even when output is piped or logged (e.g. `make start | tee`)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(line_buffering=True)
    parser = argparse.ArgumentParser(prog="ssg", description="Build and serve the site.")
    parser.add_argument("--config", help="path to the config file (default: site.config.json)")
    sub = parser.add_subparsers(dest="command")
    b = sub.add_parser("build", help="clean the output folder and build the site")
    b.add_argument("--quiet", "-q", action="store_true", help="only print the summary")
    d = sub.add_parser("deploy", help="production build into the deploy folder (default: docs)")
    d.add_argument("--quiet", "-q", action="store_true", help="only print the summary")
    d.add_argument("--path-prefix", help="URL prefix for the hosted site, e.g. /my-repo/ (default from config)")
    s = sub.add_parser("serve", help="build, serve with live reload, rebuild on change")
    s.add_argument("--port", "-p", type=int, help="port (default from config, 8080)")
    s.add_argument("--host", help="host (default from config, localhost)")
    s.add_argument("--verbose", "-v", action="store_true", help="log requests and tracebacks")
    sub.add_parser("clean", help="delete the output folder")
    sc = sub.add_parser("scripts", help="update the imports in the JS entry file (works even when scripts.auto is off)")
    sc.add_argument("--check", action="store_true", help="only report; exit 1 if the file is out of date")
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 1

    root = ROOT
    config_path = os.path.abspath(args.config) if args.config else None
    if config_path:
        root = os.path.dirname(config_path)
    os.chdir(root)

    def make_site(log=print, mode="development", path_prefix=None):
        config = sitelib.load_config(root, config_path)
        if path_prefix is not None:
            config.setdefault("deploy", {})["pathPrefix"] = path_prefix
        return sitelib.Site(config, log=log, mode=mode)

    try:
        if args.command == "clean":
            site = make_site()
            removed = site.clean()
            print("[ssg] removed %s" % os.path.relpath(site.output) if removed else "[ssg] nothing to clean")
            return 0

        if args.command == "scripts":
            site = make_site()
            changed = site.sync_scripts(force=True, check=args.check)
            if not changed:
                print("[ssg] %s is up to date" % sitelib.scripts.settings(site.config)["entry"])
            return 1 if (changed and args.check) else 0

        if args.command == "build":
            site = make_site(log=(lambda *a: None) if args.quiet else print)
            pages, copied, secs = site.build(clean=True)
            print("[ssg] built %d page(s), copied %d file(s) to %s in %.2fs"
                  % (pages, copied, os.path.relpath(site.output), secs))
            return 0

        if args.command == "deploy":
            site = make_site(log=(lambda *a: None) if args.quiet else print, mode="production",
                             path_prefix=args.path_prefix)
            # prune instead of wiping, so files listed in deploy.keep (e.g. CNAME) survive
            pages, copied, secs = site.build(clean=False)
            print("[ssg] deployed %d page(s), copied %d file(s) to %s in %.2fs (production, pathPrefix %s)"
                  % (pages, copied, os.path.relpath(site.output), secs, site.path_prefix))
            return 0

        if args.command == "serve":
            from ssglib import server
            config = sitelib.load_config(root, config_path)
            srv = config.get("server", {})
            watch = [os.path.join(root, p) for p in config.get("watch", [config["input"]])]
            if config_path or os.path.isfile(os.path.join(root, "site.config.json")):
                watch.append(config_path or os.path.join(root, "site.config.json"))
            server.serve(
                lambda: make_site(log=lambda *a: None),
                watch,
                host=args.host or srv.get("host", "localhost"),
                port=args.port or int(srv.get("port", 8080)),
                verbose=args.verbose,
            )
            return 0
    except sitelib.BuildError as e:
        print("[ssg] error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
