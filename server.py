"""Local web server for the job tracker.

Serves the page from web/ and a small JSON API, all on 127.0.0.1 only.
  GET  /              -> web/index.html
  GET  /api/data      -> {"jobs": [...], "state": {...}, "config": {...}}
  POST /api/state     -> body {"id": "<job id>", "applied": bool?, "ignored": bool?}
  GET  /api/health    -> {"ok": true, "app": "job-tracker"}

Usage:
  python server.py            start the server
  python server.py --open     start and open the page in Brave (or the default browser)
  python server.py --port N   override the port in config.json
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import jobstore

WEB_DIR = jobstore.BASE_DIR / "web"
APP_NAME = "job-tracker"
MAX_BODY = 64 * 1024

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}


class Handler(BaseHTTPRequestHandler):
    server_version = "JobTracker/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.log_date_time_string(), fmt % args))

    # ---------------------------------------------------------- helpers
    def _send(self, status, body: bytes, ctype: str):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, obj):
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _local_host_ok(self) -> bool:
        # Only answer requests addressed to localhost (blocks DNS-rebinding tricks).
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        return host in ("127.0.0.1", "localhost")

    # ---------------------------------------------------------- GET
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._local_host_ok():
            return self._json(HTTPStatus.FORBIDDEN, {"error": "localhost only"})
        path = urlsplit(self.path).path
        if path in STATIC_FILES:
            name, ctype = STATIC_FILES[path]
            try:
                body = (WEB_DIR / name).read_bytes()
            except FileNotFoundError:
                return self._json(HTTPStatus.NOT_FOUND, {"error": f"missing web/{name}"})
            return self._send(HTTPStatus.OK, body, ctype)
        if path == "/api/data":
            try:
                jobs = jobstore.load_jobs()
                state = jobstore.load_state()
            except (OSError, ValueError) as e:
                return self._json(HTTPStatus.INTERNAL_SERVER_ERROR,
                                  {"error": f"could not read data files: {e}"})
            cfg = jobstore.load_config()
            return self._json(HTTPStatus.OK, {
                "jobs": jobs.get("jobs", []),
                "state": state,
                "config": {"port": getattr(self.server, "tracker_port", cfg["port"])},
                "server_time": jobstore.now_iso(),
            })
        if path == "/api/health":
            return self._json(HTTPStatus.OK, {"ok": True, "app": APP_NAME})
        if path == "/favicon.ico":
            return self._send(HTTPStatus.NO_CONTENT, b"", "image/x-icon")
        return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    # ---------------------------------------------------------- POST
    def do_POST(self):
        if not self._local_host_ok():
            return self._json(HTTPStatus.FORBIDDEN, {"error": "localhost only"})
        path = urlsplit(self.path).path
        if path != "/api/state":
            return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        # Only accept JSON from this same page (a form on another site can't send JSON).
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "send application/json"})
        origin = self.headers.get("Origin")
        if origin:
            o = urlsplit(origin)
            if o.hostname not in ("127.0.0.1", "localhost"):
                return self._json(HTTPStatus.FORBIDDEN, {"error": "cross-site request refused"})

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "missing or oversized body"})
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON"})
        if not isinstance(payload, dict):
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "body must be an object"})

        job_id = payload.get("id")
        applied = payload.get("applied")
        ignored = payload.get("ignored")
        if not isinstance(job_id, str) or not job_id:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "missing id"})
        for name, val in (("applied", applied), ("ignored", ignored)):
            if val is not None and not isinstance(val, bool):
                return self._json(HTTPStatus.BAD_REQUEST, {"error": f"{name} must be true or false"})
        if applied is None and ignored is None:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "nothing to update"})

        try:
            mark = jobstore.set_mark(job_id, applied=applied, ignored=ignored)
        except (OSError, ValueError) as e:
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e)})
        return self._json(HTTPStatus.OK, {"ok": True, "id": job_id, "mark": mark})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows this would let two servers share a port


# ---------------------------------------------------------------- browser

def brave_candidates():
    if sys.platform == "win32":
        roots = [os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 os.environ.get("LOCALAPPDATA")]
        return [Path(r) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe"
                for r in roots if r]
    if sys.platform == "darwin":
        return [Path("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser")]
    return [Path("/usr/bin/brave-browser"), Path("/usr/bin/brave"),
            Path("/opt/brave.com/brave/brave-browser")]


def open_in_browser(url: str, prefer: str = "brave") -> str:
    if prefer == "brave":
        for exe in brave_candidates():
            if exe.exists():
                try:
                    subprocess.Popen([str(exe), url], close_fds=True)
                    return f"Brave ({exe})"
                except OSError:
                    pass
    try:
        webbrowser.open(url)
        return "default browser"
    except Exception:
        return "none (open the URL yourself)"


def already_running(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "api/health", timeout=2) as r:
            return json.loads(r.read().decode("utf-8")).get("app") == APP_NAME
    except Exception:
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Job tracker local server")
    ap.add_argument("--open", action="store_true", help="open the page in the browser")
    ap.add_argument("--no-open", action="store_true", help="never open the browser")
    ap.add_argument("--port", type=int, help="override config.json port")
    args = ap.parse_args(argv)

    cfg = jobstore.load_config()
    host = cfg["host"]
    port = args.port or cfg["port"]
    url = f"http://{host}:{port}/"
    want_open = (args.open or cfg.get("open_browser", False)) and not args.no_open

    jobstore.ensure_data_files()

    # Try the configured port, then the next 10. Another program on this PC may be
    # using the configured port. Only ports that can't be bound are probed over HTTP,
    # because on Windows a probe of a free port can take ~1 second to fail.
    httpd = None
    candidates = list(range(port, port + 11))
    for cand in candidates:
        try:
            httpd = Server((host, cand), Handler)
        except OSError:
            # Something is listening there (in use, or access denied on Windows).
            if already_running(f"http://{host}:{cand}/"):
                url = f"http://{host}:{cand}/"
                print(f"Job tracker is already running at {url}")
                if want_open:
                    print("Opened in", open_in_browser(url, cfg.get("browser", "brave")))
                return 0
            continue
        if cand != port:
            print(f"Port {port} is in use by another program; using port {cand} instead.")
        port = cand
        url = f"http://{host}:{port}/"
        break
    if httpd is None:
        print(f"Could not start on port {candidates[0]} or the next 10 ports.")
        print("Change \"port\" in config.json to a free port.")
        return 1

    httpd.tracker_port = port
    print(f"Job tracker running at {url}")
    print("Close this window or press Ctrl+C to stop it.")
    if want_open:
        threading.Thread(target=lambda: (time.sleep(0.5),
                                         print("Opened in", open_in_browser(url, cfg.get("browser", "brave")))),
                         daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping job tracker.")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
