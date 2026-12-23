"""Local web server for the job tracker.

Serves the page from web/ and a small JSON API, all on 127.0.0.1 only.
  GET  /              -> web/index.html
  GET  /search_criteria.json -> web/search_criteria.json (job-search criteria shown by the "Search Criteria" button)
  GET  /api/data      -> {"jobs": [...], "state": {...}, "config": {...}}
  POST /api/state     -> body {"id": "<job id>", "applied": bool?, "ignored": bool?, "rejected": bool?}
  GET  /api/health    -> {"ok": true, "app": "job-tracker"}
  POST /api/cover_letter/request {job_id}        -> local Ollama generation, or the signed webhook
  POST /api/cover_letter/done {job_id, path}     -> the routine reports the finished .docx (127.0.0.1 only)
  GET  /api/cover_letter/status?job_id=          -> the job's cover-letter state
  GET  /api/cover_letter/open?job_id=            -> shows the saved .docx selected in Windows Explorer
  POST /api/add_job {url}                        -> reads a posting and adds it to Active (or hands it to Ava)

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
from urllib.parse import parse_qs, urlsplit

import addjob
import coverletter
import jobstore

WEB_DIR = jobstore.BASE_DIR / "web"
APP_NAME = "job-tracker"
MAX_BODY = 64 * 1024

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/search_criteria.json": ("search_criteria.json", "application/json; charset=utf-8"),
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
        if path == "/api/cover_letter/status":
            return self._cl_status(urlsplit(self.path).query)
        if path == "/api/cover_letter/open":
            return self._cl_open(urlsplit(self.path).query)
        if path == "/favicon.ico":
            return self._send(HTTPStatus.NO_CONTENT, b"", "image/x-icon")
        return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    # ---------------------------------------------------------- POST
    def do_POST(self):
        if not self._local_host_ok():
            return self._json(HTTPStatus.FORBIDDEN, {"error": "localhost only"})
        path = urlsplit(self.path).path
        if path not in ("/api/state", "/api/cover_letter/request", "/api/cover_letter/done", "/api/add_job"):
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

        if path == "/api/add_job":
            return self._add_job(payload)
        if path == "/api/cover_letter/request":
            return self._cl_request(payload)
        if path == "/api/cover_letter/done":
            return self._cl_done(payload)

        job_id = payload.get("id")
        applied = payload.get("applied")
        ignored = payload.get("ignored")
        rejected = payload.get("rejected")
        if not isinstance(job_id, str) or not job_id:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "missing id"})
        for name, val in (("applied", applied), ("ignored", ignored), ("rejected", rejected)):
            if val is not None and not isinstance(val, bool):
                return self._json(HTTPStatus.BAD_REQUEST, {"error": f"{name} must be true or false"})
        if applied is None and ignored is None and rejected is None:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "nothing to update"})

        try:
            mark = jobstore.set_mark(job_id, applied=applied, ignored=ignored, rejected=rejected)
        except (OSError, ValueError) as e:
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e)})
        return self._json(HTTPStatus.OK, {"ok": True, "id": job_id, "mark": mark})

    # ---------------------------------------------------------- add job
    QUEUED_MESSAGE = ("Couldn't read that page directly, so Ava is adding it. "
                      "It'll appear in Active in a few minutes.")

    def _add_job(self, payload):
        """POST /api/add_job {url}: read the posting here and add it, or hand it to Ava."""
        try:
            url = addjob.validate_url(payload.get("url"))
        except addjob.AddJobError as e:
            return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(e)})
        try:
            result = addjob.add_from_url(url)
        except addjob.AddJobError as e:
            return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(e)})
        except addjob.CannotRead:
            return self._add_job_queue(url)
        except (OSError, ValueError) as e:
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR,
                              {"ok": False, "error": f"could not add the job: {e}"})
        except Exception as e:  # keep the server answering whatever the page contained
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR,
                              {"ok": False, "error": f"could not add the job ({e.__class__.__name__})"})
        return self._json(HTTPStatus.OK, {"ok": True, **result})

    def _add_job_queue(self, url):
        try:
            coverletter.send_add_job(url)
        except coverletter.CoverLetterError as e:
            return self._json(HTTPStatus.BAD_GATEWAY, {
                "ok": False,
                "error": "Couldn't read that page directly, and Ava couldn't be reached to add it: " + str(e)})
        return self._json(HTTPStatus.OK, {"ok": True, "status": "queued", "message": self.QUEUED_MESSAGE,
                                          "id": jobstore.stable_job_id({"url": url}), "url": url})

    # ---------------------------------------------------------- cover letters
    def _cl_job_id(self, value):
        if not isinstance(value, str) or not value:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "missing job_id"})
            return None
        return value

    def _cl_request(self, payload):
        job_id = self._cl_job_id(payload.get("job_id"))
        if job_id is None:
            return
        try:
            job = jobstore.find_job(job_id)
        except (OSError, ValueError) as e:
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"could not read jobs: {e}"})
        if job is None:
            return self._json(HTTPStatus.NOT_FOUND, {"error": "unknown job_id"})
        requested_at = jobstore.now_iso()
        if coverletter.local_generation_enabled():
            try:
                jobstore.set_cl(job_id, cl_status="requested", cl_requested_at=requested_at,
                                cl_ready_at=None, cl_path=None)
            except (OSError, ValueError) as e:
                return self._json(HTTPStatus.INTERNAL_SERVER_ERROR,
                                  {"ok": False, "error": f"could not save cover-letter state: {e}"})
            threading.Thread(target=self._cl_generate_local, args=(job_id,), daemon=True).start()
            return self._json(HTTPStatus.OK, {"ok": True, "job_id": job_id, "cl_status": "requested",
                                              "cl_requested_at": requested_at, "mode": "local"})
        try:
            status = coverletter.send_webhook(job, requested_at)
        except coverletter.CoverLetterError as e:
            return self._json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": str(e)})
        try:
            jobstore.set_cl(job_id, cl_status="requested", cl_requested_at=requested_at,
                            cl_ready_at=None, cl_path=None)
        except (OSError, ValueError) as e:
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR,
                              {"ok": False, "error": f"webhook sent but state not saved: {e}"})
        return self._json(HTTPStatus.OK, {"ok": True, "job_id": job_id, "cl_status": "requested",
                                          "cl_requested_at": requested_at, "webhook_status": status})

    def _cl_generate_local(self, job_id):
        try:
            import lettergen
            lettergen.generate_for_job(job_id)
        except Exception as e:
            sys.stderr.write(f"local cover letter failed for {job_id}: {e}\n")

    def _cl_done(self, payload):
        # Called by the cover-letter routine from this PC; refuse anything not from 127.0.0.1.
        if self.client_address[0] not in ("127.0.0.1", "::1"):
            return self._json(HTTPStatus.FORBIDDEN, {"error": "local requests only"})
        job_id = self._cl_job_id(payload.get("job_id"))
        if job_id is None:
            return
        if jobstore.find_job(job_id) is None:
            return self._json(HTTPStatus.NOT_FOUND, {"error": "unknown job_id"})
        out_dir = coverletter.load_settings().get("output_dir")
        path = coverletter.valid_letter_path(payload.get("path"), out_dir)
        if path is None:
            return self._json(HTTPStatus.BAD_REQUEST, {
                "error": "path must be an existing .docx file inside the cover-letter output folder"})
        try:
            mark = jobstore.set_cl(job_id, cl_status="ready", cl_ready_at=jobstore.now_iso(),
                                   cl_path=str(path))
        except (OSError, ValueError) as e:
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e)})
        return self._json(HTTPStatus.OK, {"ok": True, "job_id": job_id, "cl_status": "ready",
                                          "cl_path": mark.get("cl_path")})

    def _cl_mark(self, query):
        job_id = (parse_qs(query).get("job_id") or [""])[0]
        if not job_id:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "missing job_id"})
            return None, None
        mark = jobstore.load_state().get("marks", {}).get(job_id) or {}
        return job_id, mark

    def _cl_status(self, query):
        job_id, mark = self._cl_mark(query)
        if job_id is None:
            return
        return self._json(HTTPStatus.OK, {"ok": True, "job_id": job_id,
                                          **{k: mark.get(k) for k in jobstore.CL_FIELDS}})

    def _cl_open(self, query):
        # Opens Explorer on this PC, so refuse requests that come from another site.
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            return self._json(HTTPStatus.FORBIDDEN, {"error": "cross-site request refused"})
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).hostname not in ("127.0.0.1", "localhost"):
            return self._json(HTTPStatus.FORBIDDEN, {"error": "cross-site request refused"})
        job_id, mark = self._cl_mark(query)
        if job_id is None:
            return
        out_dir = coverletter.load_settings().get("output_dir")
        target = (coverletter.explorer_target(mark.get("cl_path"), out_dir)
                  if mark.get("cl_status") == "ready" else None)
        if target is None:
            return self._json(HTTPStatus.NOT_FOUND, {"error": "no saved cover letter for this job (or the file and folder moved)"})
        if os.name != "nt":
            return self._json(HTTPStatus.NOT_IMPLEMENTED, {"error": "showing files in Explorer is only supported on Windows"})
        # Show the letter selected in its folder (or just the folder if the file is gone).
        kind, where = target
        args = ["explorer", "/select,", str(where)] if kind == "select" else ["explorer", str(where)]
        try:
            subprocess.Popen(args, close_fds=True)
        except OSError as e:
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"could not open Explorer: {e}"})
        return self._json(HTTPStatus.OK, {"ok": True, "shown": kind})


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
