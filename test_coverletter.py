"""Tests for the cover-letter webhook plumbing. Uses a DUMMY secret and a local receiver only.

Run:  python test_coverletter.py
"""
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import coverletter

DUMMY_SECRET = "0" * 32 + "f" * 32


class Receiver(BaseHTTPRequestHandler):
    seen = []
    reply = 200

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Receiver.seen.append((dict(self.headers), body))
        self.send_response(Receiver.reply)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


class SigningTests(unittest.TestCase):
    def test_known_vector(self):
        import hashlib, hmac
        body = b'{"job_id":"abc"}'
        t = 1700000000
        expect = hmac.new(DUMMY_SECRET.encode(), b"1700000000." + body, hashlib.sha256).hexdigest()
        self.assertEqual(coverletter.sign(DUMMY_SECRET, body, t), f"t={t},v1={expect}")

    def test_verify_roundtrip_and_tamper(self):
        body = b'{"job_id":"abc"}'
        now = 1700000100
        header = coverletter.sign(DUMMY_SECRET, body, 1700000000)
        self.assertTrue(coverletter.verify(DUMMY_SECRET, body, header, now=now))
        self.assertFalse(coverletter.verify(DUMMY_SECRET, body + b" ", header, now=now))
        self.assertFalse(coverletter.verify("1" * 64, body, header, now=now))
        self.assertFalse(coverletter.verify(DUMMY_SECRET, body, header, now=1700009999))   # too old
        self.assertFalse(coverletter.verify(DUMMY_SECRET, body, "garbage", now=now))


class SendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = HTTPServer(("127.0.0.1", 0), Receiver)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.port = cls.httpd.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        Receiver.seen.clear()
        Receiver.reply = 200

    def test_signed_post_arrives(self):
        job = {"id": "job1", "title": "Sr Data Engineer", "company": "Acme & Co"}
        # The code requires https for the real webhook; the local receiver is http, so call
        # the lower-level pieces the same way send_webhook does.
        body = coverletter.build_body(job, "2026-12-09T13:00:00-08:00")
        import urllib.request
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/", data=body, method="POST", headers={
            "Content-Type": "application/json",
            coverletter.SIGNATURE_HEADER: coverletter.sign(DUMMY_SECRET, body, int(time.time())),
        })
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 200)
        headers, got = Receiver.seen[0]
        self.assertEqual(json.loads(got), {"job_id": "job1", "title": "Sr Data Engineer",
                                           "company": "Acme & Co",
                                           "requested_at": "2026-12-09T13:00:00-08:00"})
        self.assertTrue(coverletter.verify(DUMMY_SECRET, got, headers[coverletter.SIGNATURE_HEADER]))

    def test_https_required_and_errors_hide_secret(self):
        with self.assertRaises(coverletter.CoverLetterError) as cm:
            coverletter.send_webhook({"id": "x"}, "now", url="http://example.invalid/hook", secret=DUMMY_SECRET)
        self.assertNotIn(DUMMY_SECRET, str(cm.exception))
        url = "https://127.0.0.1:1/very/private/path"
        with self.assertRaises(coverletter.CoverLetterError) as cm:
            coverletter.send_webhook({"id": "x"}, "now", url=url, secret=DUMMY_SECRET, timeout=2)
        msg = str(cm.exception)
        self.assertNotIn(DUMMY_SECRET, msg)
        self.assertNotIn("very/private", msg)


class PathTests(unittest.TestCase):
    def test_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "Resumes"
            out.mkdir()
            good = out / "2026-12-09 Brandolini - Acme - Eng.docx"
            good.write_bytes(b"x")
            other = Path(tmp) / "elsewhere.docx"
            other.write_bytes(b"x")
            (out / "notes.txt").write_bytes(b"x")
            self.assertEqual(coverletter.valid_letter_path(str(good), str(out)), Path(os.path.realpath(good)))
            self.assertIsNone(coverletter.valid_letter_path(str(other), str(out)))
            self.assertIsNone(coverletter.valid_letter_path(str(out / ".." / "elsewhere.docx"), str(out)))
            self.assertIsNone(coverletter.valid_letter_path(str(out / "notes.txt"), str(out)))
            self.assertIsNone(coverletter.valid_letter_path(str(out / "missing.docx"), str(out)))
            self.assertIsNone(coverletter.valid_letter_path(str(out), str(out)))
            self.assertIsNone(coverletter.valid_letter_path(None, str(out)))
            self.assertIsNone(coverletter.valid_letter_path(str(good), None))
            # a sibling folder that merely starts with the same text is not "inside"
            sib = Path(tmp) / "Resumes-old"
            sib.mkdir()
            (sib / "a.docx").write_bytes(b"x")
            self.assertIsNone(coverletter.valid_letter_path(str(sib / "a.docx"), str(out)))


class ExplorerTargetTests(unittest.TestCase):
    def test_select_folder_and_refuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "Resumes"
            out.mkdir()
            good = out / "letter.docx"
            good.write_bytes(b"x")
            self.assertEqual(coverletter.explorer_target(str(good), str(out)),
                             ("select", Path(os.path.realpath(good))))
            # file gone, folder still there -> open the folder
            gone = out / "gone.docx"
            self.assertEqual(coverletter.explorer_target(str(gone), str(out)),
                             ("folder", Path(os.path.realpath(out))))
            # file gone and its subfolder gone -> nothing to show
            self.assertIsNone(coverletter.explorer_target(str(out / "old" / "x.docx"), str(out)))
            # outside the output folder -> refused, even if it exists
            other = Path(tmp) / "elsewhere.docx"
            other.write_bytes(b"x")
            self.assertIsNone(coverletter.explorer_target(str(other), str(out)))
            self.assertIsNone(coverletter.explorer_target(str(out / ".." / "elsewhere.docx"), str(out)))
            self.assertIsNone(coverletter.explorer_target(None, str(out)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
