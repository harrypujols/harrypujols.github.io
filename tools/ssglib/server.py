"""Development server: static files + file watching + live reload.

The watcher polls modification times (portable, no native dependencies).
HTML pages get a tiny script injected that listens on a Server-Sent Events
endpoint and reloads the page after every successful rebuild.
"""

import functools
import http.server
import os
import socketserver
import threading
import time
import traceback

RELOAD_PATH = "/__ssg/reload"

RELOAD_SNIPPET = (
    "<script>(function(){var s=new EventSource(%r);"
    "s.addEventListener('reload',function(){location.reload()});"
    "s.addEventListener('error-build',function(e){console.error('[ssg] build failed:\\n'+e.data)});"
    "})();</script>" % RELOAD_PATH
)


def inject_reload(html):
    idx = html.lower().rfind("</body>")
    if idx < 0:
        return html + RELOAD_SNIPPET
    return html[:idx] + RELOAD_SNIPPET + html[idx:]


class _Broadcaster:
    def __init__(self):
        self.cond = threading.Condition()
        self.version = 0
        self.event = ("reload", "")

    def notify(self, event="reload", data=""):
        with self.cond:
            self.version += 1
            self.event = (event, data)
            self.cond.notify_all()

    def wait(self, seen, timeout):
        with self.cond:
            self.cond.wait_for(lambda: self.version != seen, timeout=timeout)
            return self.version, self.event


class _Handler(http.server.SimpleHTTPRequestHandler):
    broadcaster: _Broadcaster  # set by serve() before the server starts
    quiet = True

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        if self.path.split("?")[0] == RELOAD_PATH:
            return self.events()
        path = self.translate_path(self.path)
        if not os.path.exists(path) and not self.path.endswith("/"):
            # /about -> /about/ is handled by the base class; a real 404:
            not_found = os.path.join(self.directory, "404.html")
            if os.path.isfile(not_found) and not os.path.exists(path + ".html"):
                with open(not_found, "rb") as fh:
                    body = fh.read()
                self.send_response(404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return None
        return super().do_GET()

    def events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        seen = self.broadcaster.version
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                version, (event, data) = self.broadcaster.wait(seen, timeout=15)
                if version == seen:
                    self.wfile.write(b": ping\n\n")  # keep-alive, detects closed tabs
                else:
                    seen = version
                    payload = "".join("data: %s\n" % line for line in (data or "").splitlines() or [""])
                    self.wfile.write(("event: %s\n%s\n" % (event, payload)).encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

    def log_message(self, format, *args):  # same parameter name as the base class
        if not self.quiet:
            super().log_message(format, *args)


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _snapshot(paths):
    state = {}
    for base in paths:
        if os.path.isfile(base):
            try:
                state[base] = os.stat(base).st_mtime_ns
            except OSError:
                pass
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "node_modules"]
            for name in filenames:
                full = os.path.join(dirpath, name)
                try:
                    state[full] = os.stat(full).st_mtime_ns
                except OSError:
                    pass
    return state


def serve(make_site, watch_paths, host="localhost", port=8080, verbose=False):
    """Build, serve the output folder, rebuild + reload on change."""
    broadcaster = _Broadcaster()

    def rebuild(first=False):
        try:
            site = make_site()
            pages, copied, secs = site.build(clean=first, dev_inject=inject_reload)
            print("[ssg] built %d page(s), copied %d file(s) in %.2fs" % (pages, copied, secs))
            return site, True
        except Exception as e:  # keep serving; report the error
            if type(e).__name__ in ("BuildError", "LiquidError", "YAMLError"):
                msg = str(e)
            else:
                msg = "".join(traceback.format_exception_only(type(e), e)).strip()
            print("[ssg] build failed: %s" % msg)
            if verbose:
                traceback.print_exc()
            broadcaster.notify("error-build", msg)
            return None, False

    site, _ = rebuild(first=True)
    if site is None:
        site = make_site()
    output = site.output
    os.makedirs(output, exist_ok=True)

    handler = functools.partial(_Handler, directory=output)
    _Handler.broadcaster = broadcaster
    _Handler.quiet = not verbose

    httpd = None
    for candidate in range(port, port + 20):
        try:
            httpd = _Server((host, candidate), handler)
            port = candidate
            break
        except OSError:
            continue
    if httpd is None:
        raise SystemExit("[ssg] no free port found from %d" % port)

    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    print("[ssg] serving %s at http://%s:%d/" % (os.path.relpath(output), host, port))
    print("[ssg] watching %s  (Ctrl+C to stop)" % ", ".join(os.path.relpath(p) for p in watch_paths))

    state = _snapshot(watch_paths)
    try:
        while True:
            time.sleep(0.3)
            current = _snapshot(watch_paths)
            if current != state:
                changed = sorted(set(current) ^ set(state) | {k for k in current if k in state and current[k] != state[k]})
                time.sleep(0.1)  # let editors finish writing
                state = _snapshot(watch_paths)
                print("[ssg] change: %s" % ", ".join(os.path.relpath(c) for c in changed[:5]) + (" …" if len(changed) > 5 else ""))
                _, ok = rebuild()
                # the build may rewrite dev/js/scripts.js; don't treat that as a new change
                state = _snapshot(watch_paths)
                if ok:
                    broadcaster.notify("reload")
    except KeyboardInterrupt:
        print("\n[ssg] stopped")
    finally:
        httpd.shutdown()
        httpd.server_close()
