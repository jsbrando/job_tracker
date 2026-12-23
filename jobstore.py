"""Shared storage helpers for the local job tracker.

Files (all under this folder):
  data/jobs.json   - jobs written by the scanner (via add_jobs.py). The page never writes here.
  data/state.json  - Jason's Applied / Ignore marks, keyed by job id. Only the server writes here.
  config.json      - port and a few settings.

Python standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
JOBS_FILE = DATA_DIR / "jobs.json"
STATE_FILE = DATA_DIR / "state.json"
DESCRIPTIONS_DIR = DATA_DIR / "descriptions"
CONFIG_FILE = BASE_DIR / "config.json"

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 8765,
    "open_browser": True,
    "browser": "brave",
}

SCHEMA_VERSION = 1
SALARY_TYPES = ("hourly", "annual", "none")

# One lock per process. add_jobs.py and server.py are separate processes, but they
# write different files, so a thread lock inside each process is enough.
_lock = threading.RLock()


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


# ---------------------------------------------------------------- file I/O

def read_json(path: Path, default):
    """Read JSON; return `default` if the file is missing or empty."""
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except FileNotFoundError:
        return default
    if not text.strip():
        return default
    return json.loads(text)


def atomic_write_json(path: Path, data) -> None:
    """Write JSON to a temp file in the same folder, then replace the target."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
        # On Windows a reader may briefly hold the file open; retry the replace.
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.05)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- config

def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        user = read_json(CONFIG_FILE, {})
        if isinstance(user, dict):
            cfg.update({k: v for k, v in user.items() if not k.startswith("_")})
    except (OSError, ValueError):
        pass
    try:
        cfg["port"] = int(cfg.get("port", 8765))
    except (TypeError, ValueError):
        cfg["port"] = 8765
    if cfg.get("host") not in ("127.0.0.1", "localhost"):
        cfg["host"] = "127.0.0.1"
    return cfg


# ---------------------------------------------------------------- job ids

_TRACKING_PARAMS = {"fbclid", "gclid", "msclkid", "ref", "refid", "trackingid", "trk"}


def normalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url)
    # Treat http and https as the same posting.
    scheme = "https"
    netloc = parts.netloc.lower()
    if netloc.endswith(":80"):
        netloc = netloc[:-3]
    elif netloc.endswith(":443"):
        netloc = netloc[:-4]
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = parts.path
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    query.sort()
    return urlunsplit((scheme, netloc, path, urlencode(query), ""))


def _norm_text(s) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip().lower())


def stable_job_id(job: dict) -> str:
    """Hash of the normalized URL, or of company+title+location when there is no URL."""
    url = normalize_url(job.get("url") or "")
    if url:
        key = "url:" + url
    else:
        key = "ctl:" + "|".join(
            _norm_text(job.get(k)) for k in ("company", "title", "location")
        )
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- data files

def _empty_jobs() -> dict:
    return {"version": SCHEMA_VERSION, "jobs": []}


def _empty_state() -> dict:
    return {"version": SCHEMA_VERSION, "marks": {}}


def load_jobs() -> dict:
    data = read_json(JOBS_FILE, _empty_jobs())
    if isinstance(data, list):  # tolerate a bare list
        data = {"version": SCHEMA_VERSION, "jobs": data}
    data.setdefault("version", SCHEMA_VERSION)
    data.setdefault("jobs", [])
    return data


def load_state() -> dict:
    data = read_json(STATE_FILE, _empty_state())
    if not isinstance(data, dict):
        data = _empty_state()
    data.setdefault("version", SCHEMA_VERSION)
    data.setdefault("marks", {})
    return data


def save_jobs(data: dict) -> None:
    atomic_write_json(JOBS_FILE, data)


def save_state(data: dict) -> None:
    atomic_write_json(STATE_FILE, data)


def ensure_data_files() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not JOBS_FILE.exists():
        save_jobs(_empty_jobs())
    if not STATE_FILE.exists():
        save_state(_empty_state())


def _clean_date(value) -> str:
    s = str(value or "").strip()
    return s


def normalize_job(raw: dict, scan_date: str | None = None) -> dict:
    """Return a job record with exactly the known fields, cleaned up."""
    if not isinstance(raw, dict):
        raise ValueError("each job must be an object")
    job = {
        "date_scanned": _clean_date(raw.get("date_scanned")) or (scan_date or today_str()),
        # The date the company posted the job. Stays empty when unknown (don't guess it).
        # "date_found" is the old name of this field and is still accepted on input.
        "date_posted": _clean_date(raw.get("date_posted")) or _clean_date(raw.get("date_found")),
        "title": str(raw.get("title") or "").strip(),
        "company": str(raw.get("company") or "").strip(),
        "location": str(raw.get("location") or "").strip(),
        # e.g. "Full Time", "Part Time", "Contract", "Contract, 6 months", "Contract-to-hire".
        "job_type": str(raw.get("job_type") or "").strip(),
        "salary_text": str(raw.get("salary_text") or "").strip(),
        "salary_type": str(raw.get("salary_type") or "").strip().lower(),
        "url": str(raw.get("url") or "").strip(),
        "source": str(raw.get("source") or "").strip(),
        "fit": raw.get("fit"),
    }
    # Written by fit.py. Kept when a record that already has them is normalized again.
    for extra in ("fit_score", "fit_breakdown"):
        if raw.get(extra) is not None:
            job[extra] = raw[extra]
    if not job["title"]:
        raise ValueError("job is missing a title")
    if job["salary_type"] not in SALARY_TYPES:
        text = job["salary_text"].lower()
        if not text:
            job["salary_type"] = "none"
        elif re.search(r"/\s*h(ou)?r|per hour|hourly|an hour", text):
            job["salary_type"] = "hourly"
        elif re.search(r"/\s*y(ea)?r|per year|annual|yearly|a year|k\b", text):
            job["salary_type"] = "annual"
        else:
            job["salary_type"] = "none"
    if not job["salary_text"]:
        job["salary_type"] = "none"
    fit = job["fit"]
    if fit is None or fit == "":
        job["fit"] = None
    else:
        try:
            fit = float(fit)
            if not 0 <= fit <= 100:
                raise ValueError
            job["fit"] = int(fit) if fit == int(fit) else round(fit, 1)
        except (TypeError, ValueError):
            raise ValueError(f"fit must be a number 0-100 or null, got {raw.get('fit')!r}")
    job["id"] = stable_job_id(job)
    # put id first for readability
    return {"id": job.pop("id"), **job}


def has_posting_link(url) -> bool:
    """True when url is an http(s) link to a posting (a scheme and a host)."""
    url = str(url or "").strip()
    if not re.match(r"^https?://", url, re.IGNORECASE):
        return False
    try:
        host = urlsplit(url).netloc
    except ValueError:
        return False
    return bool(host) and "." in host


def _ct_key(job: dict) -> str:
    c, t = _norm_text(job.get("company")), _norm_text(job.get("title"))
    return f"{c}|{t}" if (c and t) else ""


def _score_new_job(job: dict, raw: dict) -> None:
    """Save the job's description (if given) and compute its Fit. Never blocks adding the job."""
    text = raw.get("description")
    if not text and raw.get("description_file"):
        try:
            text = Path(str(raw["description_file"])).read_text(encoding="utf-8-sig")
        except OSError:
            text = None
    try:
        import fit  # local import: fit.py imports this module
        if text and str(text).strip():
            DESCRIPTIONS_DIR.mkdir(parents=True, exist_ok=True)
            (DESCRIPTIONS_DIR / f"{job['id']}.txt").write_text(str(text), encoding="utf-8", newline="\n")
        score, breakdown = fit.score_job(job, str(text) if text else None)
        fit.apply_score(job, score, breakdown)
    except Exception as e:  # scoring problems must not stop a job from being added
        print(f"  (could not score {job.get('title')!r}: {e})")


def merge_jobs(batch, scan_date: str | None = None) -> dict:
    """Add new jobs to data/jobs.json.

    Skips any job whose id is already in jobs.json (dedupe) and any job that
    Jason has marked Ignored in state.json. Rejects any job without an http(s) posting
    link (reported under "rejected_no_link"). Existing records are never changed.
    A job may carry a "description" (text) or "description_file" (path to a text file).
    It is saved to data/descriptions/<id>.txt and used to score the job's Fit.
    Returns a summary dict.
    """
    if isinstance(batch, dict):
        batch = batch.get("jobs", [])
    if not isinstance(batch, list):
        raise ValueError("batch must be a list of jobs or {\"jobs\": [...]}")

    with _lock:
        jobs_data = load_jobs()
        state = load_state()
        existing = {j.get("id") for j in jobs_data["jobs"]}
        # Secondary match on company + title, so a job that is already tracked without a
        # URL isn't added again later with a URL (or the other way round). This keeps the
        # stored id, and so Jason's Applied / Ignore marks, attached to the same job.
        existing_ct = {_ct_key(j) for j in jobs_data["jobs"] if _ct_key(j)}
        ignored = {jid for jid, m in state["marks"].items() if m.get("ignored")}

        added, skipped_existing, skipped_ignored, rejected_no_link, errors = [], [], [], [], []
        seen_in_batch = set()
        for i, raw in enumerate(batch):
            try:
                job = normalize_job(raw, scan_date)
            except ValueError as e:
                errors.append({"index": i, "error": str(e)})
                continue
            jid = job["id"]
            label = {"id": jid, "title": job["title"], "company": job["company"]}
            if not has_posting_link(job.get("url")):
                # Jason: "If we don't have a link, we don't need it listed."
                rejected_no_link.append({**label, "url": job.get("url", "")})
                continue
            ct = _ct_key(job)
            if jid in ignored:
                skipped_ignored.append(label)
            elif jid in existing or jid in seen_in_batch or (ct and ct in existing_ct):
                skipped_existing.append(label)
            else:
                _score_new_job(job, raw)
                jobs_data["jobs"].append(job)
                seen_in_batch.add(jid)
                if ct:
                    existing_ct.add(ct)
                added.append(label)

        if added:
            save_jobs(jobs_data)

    return {
        "added": added,
        "skipped_existing": skipped_existing,
        "skipped_ignored": skipped_ignored,
        "rejected_no_link": rejected_no_link,
        "errors": errors,
        "total_jobs": len(jobs_data["jobs"]),
    }


def set_mark(job_id: str, applied=None, ignored=None, rejected=None) -> dict:
    """Update Jason's marks for one job in state.json. Only given fields change."""
    if not isinstance(job_id, str) or not job_id:
        raise ValueError("missing job id")
    with _lock:
        state = load_state()
        mark = dict(state["marks"].get(job_id) or {"applied": False, "ignored": False})
        if applied is not None:
            mark["applied"] = bool(applied)
        if ignored is not None:
            mark["ignored"] = bool(ignored)
        if rejected is not None:
            mark["rejected"] = bool(rejected)
        mark["updated_at"] = now_iso()
        state["marks"][job_id] = mark
        save_state(state)
    return mark


CL_FIELDS = ("cl_status", "cl_requested_at", "cl_ready_at", "cl_path")


def set_cl(job_id: str, **fields) -> dict:
    """Update the cover-letter fields of one job's entry in state.json.

    Allowed fields: cl_status ("pending" | "requested" | "ready"), cl_requested_at, cl_ready_at, cl_path.
    A value of None removes the field. Applied/Ignore marks are left alone.
    """
    if not isinstance(job_id, str) or not job_id:
        raise ValueError("missing job id")
    bad = [k for k in fields if k not in CL_FIELDS]
    if bad:
        raise ValueError("unknown field: " + ", ".join(bad))
    with _lock:
        state = load_state()
        mark = dict(state["marks"].get(job_id) or {"applied": False, "ignored": False,
                                                    "updated_at": now_iso()})
        for k, v in fields.items():
            if v is None:
                mark.pop(k, None)
            else:
                mark[k] = v
        state["marks"][job_id] = mark
        save_state(state)
    return mark


def find_job(job_id: str):
    for job in load_jobs().get("jobs", []):
        if job.get("id") == job_id:
            return job
    return None
