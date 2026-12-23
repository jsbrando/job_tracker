"""Cover-letter webhook support for the local job tracker.

The "Generate CL" button asks the server to send a signed request to a private webhook.
Everything private lives outside the committed code:
  config/profile.json          -> "cover_letters": {"webhook_url", "output_dir", "words", "tone"}
  config/webhook_secret.txt    -> the signing secret (64 hex characters, no newline)

Signing is Stripe-style. The request carries
  X-Tracker-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">
keyed with the secret text. The secret and the URL are never printed, logged or returned.

Python standard library only.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

import jobstore

PROFILE_FILE = jobstore.BASE_DIR / "config" / "profile.json"
SECRET_FILE = jobstore.BASE_DIR / "config" / "webhook_secret.txt"
TIMEOUT_SECONDS = 15
SIGNATURE_HEADER = "X-Tracker-Signature"
STALE_SECONDS = 5 * 60


class CoverLetterError(Exception):
    """An error whose message is safe to show (no URL, no secret)."""


# ---------------------------------------------------------------- settings

def load_settings() -> dict:
    """The "cover_letters" section of config/profile.json ({} when missing)."""
    try:
        profile = jobstore.read_json(PROFILE_FILE, {})
    except (OSError, ValueError):
        return {}
    section = profile.get("cover_letters") if isinstance(profile, dict) else None
    return section if isinstance(section, dict) else {}


def local_generation_enabled() -> bool:
    """True when Generate CL should write the letter on this PC (Ollama / template).

    Local mode is on when config/pipeline.json has local_mode true, when
    cover_letters.local_mode is true in profile.json, or when no webhook_url is set.
    """
    settings = load_settings()
    if settings.get("local_mode") is True:
        return True
    if settings.get("local_mode") is False:
        return False
    try:
        pipeline = jobstore.read_json(jobstore.BASE_DIR / "config" / "pipeline.json", {}) or {}
    except (OSError, ValueError):
        pipeline = {}
    if isinstance(pipeline, dict) and pipeline.get("local_mode") is True:
        return True
    return not str(settings.get("webhook_url") or "").strip()


def read_secret() -> str:
    try:
        with open(SECRET_FILE, "r", encoding="ascii") as f:
            secret = f.read().strip()
    except (OSError, UnicodeDecodeError):
        raise CoverLetterError("webhook secret file is missing or unreadable (config/webhook_secret.txt)")
    if not secret:
        raise CoverLetterError("webhook secret file is empty (config/webhook_secret.txt)")
    return secret


# ---------------------------------------------------------------- signing

def sign(secret: str, body: bytes, timestamp: int) -> str:
    """Value for the X-Tracker-Signature header."""
    signed = str(int(timestamp)).encode("ascii") + b"." + body
    digest = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={int(timestamp)},v1={digest}"


def verify(secret: str, body: bytes, header: str, tolerance: int = 300, now: float | None = None) -> bool:
    """Check a signature header (used by the unit test and handy for a receiver)."""
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        t = int(parts["t"])
        given = parts["v1"]
    except (KeyError, ValueError):
        return False
    if abs((now if now is not None else time.time()) - t) > tolerance:
        return False
    expected = sign(secret, body, t).split("v1=", 1)[1]
    return hmac.compare_digest(expected, given)


def build_body(job: dict, requested_at: str) -> bytes:
    payload = {
        "job_id": job.get("id"),
        "title": job.get("title", ""),
        "company": job.get("company", ""),
        "requested_at": requested_at,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _scrub(text: str, *secrets: str) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "[hidden]")
    return text


def build_add_job_body(page_url: str) -> bytes:
    """Body that asks Ava to read a job posting and add it to the tracker."""
    return json.dumps({"kind": "add_job", "url": page_url}, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def build_request(body: bytes, url: str | None = None, secret: str | None = None):
    """The signed webhook POST for body, not sent yet. Returns (request, url, secret).

    The one place that decides the webhook URL (config/profile.json), reads the secret
    (config/webhook_secret.txt), signs the body and sets the headers, for every kind of request.
    """
    if url is None:
        url = str(load_settings().get("webhook_url") or "").strip()
    if not url:
        raise CoverLetterError('no webhook_url set under "cover_letters" in config/profile.json')
    if not url.lower().startswith("https://"):
        raise CoverLetterError("webhook_url must start with https://")
    if secret is None:
        secret = read_secret()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "User-Agent": "job-tracker/1.0",
        SIGNATURE_HEADER: sign(secret, body, int(time.time())),
    })
    return req, url, secret


def post_signed(body: bytes, url: str | None = None, secret: str | None = None,
                timeout: int = TIMEOUT_SECONDS) -> int:
    """Sign and POST body to the webhook. Returns the HTTP status; raises CoverLetterError otherwise."""
    req, url, secret = build_request(body, url, secret)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        raise CoverLetterError(f"webhook answered HTTP {e.code}")
    except urllib.error.URLError as e:
        raise CoverLetterError(_scrub("could not reach the webhook: " + str(e.reason), url, secret))
    except TimeoutError:
        raise CoverLetterError(f"webhook did not answer within {timeout} seconds")
    except OSError as e:
        raise CoverLetterError(_scrub("could not reach the webhook: " + e.__class__.__name__, url, secret))


def send_webhook(job: dict, requested_at: str, url: str | None = None, secret: str | None = None,
                 timeout: int = TIMEOUT_SECONDS) -> int:
    """Sign and POST a cover-letter request. Returns the HTTP status; raises CoverLetterError otherwise."""
    return post_signed(build_body(job, requested_at), url=url, secret=secret, timeout=timeout)


def send_add_job(page_url: str, url: str | None = None, secret: str | None = None,
                 timeout: int = TIMEOUT_SECONDS) -> int:
    """Sign and POST an "add this job posting" request ({"kind":"add_job","url":...}) for Ava."""
    return post_signed(build_add_job_body(page_url), url=url, secret=secret, timeout=timeout)


# ---------------------------------------------------------------- paths

def inside_dir(path, directory) -> bool:
    """True when `path` is a file path strictly inside `directory` (symlinks resolved)."""
    try:
        p = os.path.normcase(os.path.realpath(str(path)))
        d = os.path.normcase(os.path.realpath(str(directory)))
        return p != d and os.path.commonpath([p, d]) == d
    except (ValueError, OSError):
        return False


def valid_letter_path(path, out_dir) -> Path | None:
    """The resolved path if it is an existing .docx inside out_dir, else None."""
    if not isinstance(path, str) or not path.strip() or not out_dir:
        return None
    if not path.lower().endswith(".docx"):
        return None
    if not inside_dir(path, out_dir):
        return None
    p = Path(os.path.realpath(path))
    return p if p.is_file() else None


def explorer_target(path, out_dir):
    """What "Open CL" should show in Windows Explorer for the stored cl_path.

    Returns ("select", file) when the .docx exists inside out_dir (Explorer opens the folder with
    the file selected), ("folder", folder) when the file is gone but its folder exists and is
    out_dir or inside it, or None when the stored path is not a .docx inside out_dir.
    """
    if not isinstance(path, str) or not path.strip() or not out_dir:
        return None
    if not path.lower().endswith(".docx"):
        return None
    if not inside_dir(path, out_dir):
        return None
    p = Path(os.path.realpath(path))
    if p.is_file():
        return ("select", p)
    folder = p.parent
    out = os.path.normcase(os.path.realpath(str(out_dir)))
    f = os.path.normcase(str(folder))
    if folder.is_dir() and (f == out or inside_dir(str(folder), str(out_dir))):
        return ("folder", folder)
    return None


def is_stale(requested_at: str | None, now=None) -> bool:
    from datetime import datetime
    try:
        t = datetime.fromisoformat(requested_at)
    except (TypeError, ValueError):
        return True
    now = now or datetime.now().astimezone()
    if t.tzinfo is None:
        t = t.astimezone()
    return (now - t).total_seconds() > STALE_SECONDS
