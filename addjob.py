"""Add one job from a posting URL (the "Add job" button in the tracker).

Flow (see server.py, POST /api/add_job):
  1. validate the URL and see whether the job is already tracked
  2. fetch the page with a browser User-Agent and read its schema.org JobPosting JSON-LD
     (or, only when title and company are both clear, og:title + meta description)
  3. add it through jobstore.merge_jobs, the same path add_jobs.py uses (this scores Fit and
     saves data/descriptions/<id>.txt). merge_jobs has no scan-only filters (pay, age,
     location), so a job added by hand is never filtered out.
  4. when the page can't be read here (blocked, timeout, no usable data) the server hands the
     URL to Ava through the signed webhook (coverletter.send_add_job).

Python standard library only.
"""
from __future__ import annotations

import gzip
import html
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.request
import zlib
from urllib.parse import urlsplit

import jobstore

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
FETCH_TIMEOUT = 15
MAX_BYTES = 4 * 1024 * 1024
MIN_DESCRIPTION_CHARS = 200   # a meta description alone is thin, but it is all the og fallback has


class AddJobError(Exception):
    """A problem with the request itself (bad URL, page gone). The message is safe to show."""


class CannotRead(Exception):
    """The page could not be read here (blocked, timeout, nothing usable). Hand it to Ava."""


# ---------------------------------------------------------------- URL checks

def validate_url(url) -> str:
    """Return the cleaned http(s) URL or raise AddJobError."""
    url = str(url or "").strip()
    if not url:
        raise AddJobError("Paste the link to a job posting.")
    if len(url) > 2000:
        raise AddJobError("That link is too long.")
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise AddJobError("That doesn't look like a web link. It must start with http:// or https://")
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        parts.port  # raises ValueError for a bad port
    except ValueError:
        raise AddJobError("That link isn't a valid web address.")
    if not host or ("." not in host and not _is_ip(host)):
        raise AddJobError("That link isn't a valid web address.")
    if parts.username or parts.password:
        raise AddJobError("Links with a username or password in them aren't supported.")
    if _is_private_host(host):
        raise AddJobError("That link points at this PC or a private network, not a job posting.")
    return url


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _is_private_host(host: str) -> bool:
    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local") or host.endswith(".internal"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast


# ---------------------------------------------------------------- already tracked?

def list_for(job_id: str, state: dict) -> str:
    m = (state.get("marks") or {}).get(job_id) or {}
    if m.get("ignored"):
        return "Ignored"
    if m.get("rejected"):
        return "Rejected"
    if m.get("applied"):
        return "Applied"
    return "Active"


def find_existing(url: str = "", company: str = "", title: str = ""):
    """The tracked job matching this URL (normalized) or company + title, else None."""
    jobs = jobstore.load_jobs().get("jobs", [])
    if url:
        want_id = jobstore.stable_job_id({"url": url})
        want_url = jobstore.normalize_url(url)
        for j in jobs:
            if j.get("id") == want_id:
                return j
            if j.get("url") and jobstore.normalize_url(j["url"]) == want_url:
                return j
    key = jobstore._ct_key({"company": company, "title": title})
    if key:
        for j in jobs:
            if jobstore._ct_key(j) == key:
                return j
    return None


# ---------------------------------------------------------------- fetching

class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Don't follow a redirect to a private or non-http(s) address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not re.match(r"^https?://", newurl, re.IGNORECASE) or _is_private_host(urlsplit(newurl).hostname or ""):
            raise CannotRead("redirected somewhere that isn't allowed")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _decode_body(data: bytes, encoding: str, charset: str | None) -> str:
    enc = (encoding or "").lower()
    try:
        if enc == "gzip":
            data = gzip.decompress(data)
        elif enc == "deflate":
            try:
                data = zlib.decompress(data)
            except zlib.error:
                data = zlib.decompress(data, -zlib.MAX_WBITS)
    except (OSError, zlib.error, EOFError):
        raise CannotRead("could not decode the page")
    for cs in (charset, "utf-8"):
        if cs:
            try:
                return data.decode(cs)
            except (LookupError, UnicodeDecodeError):
                continue
    return data.decode("latin-1", errors="replace")


def fetch_page(url: str, timeout: int = FETCH_TIMEOUT) -> str:
    """Return the page HTML. Raises AddJobError (page gone) or CannotRead (blocked, timeout, ...)."""
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate",
    })
    opener = urllib.request.build_opener(_SafeRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_BYTES + 1)
            charset = resp.headers.get_content_charset()
            encoding = resp.headers.get("Content-Encoding", "")
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            raise AddJobError(f"That posting wasn't found (the site answered {e.code}). It may have been taken down.")
        raise CannotRead(f"HTTP {e.code}")
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as e:
        raise CannotRead(e.__class__.__name__)
    if len(raw) > MAX_BYTES:
        raw = raw[:MAX_BYTES]
    return _decode_body(raw, encoding, charset)


# ---------------------------------------------------------------- HTML -> text

_BLOCK_END = re.compile(r"</\s*(p|div|ul|ol|h[1-6]|tr|table|section|article)\s*>|<\s*br\s*/?\s*>", re.I)


def html_to_text(value) -> str:
    s = str(value or "")
    # JSON-LD descriptions are often HTML that was escaped once (&lt;p&gt;...) or twice.
    for _ in range(2):
        if "<" not in s and re.search(r"&lt;\s*/?\s*[a-z]", s, re.I):
            s = html.unescape(s)
    s = re.sub(r"<\s*(script|style)\b.*?</\s*\1\s*>", " ", s, flags=re.I | re.S)
    s = re.sub(r"<\s*li\b[^>]*>", "\n- ", s, flags=re.I)
    s = _BLOCK_END.sub("\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s).replace("\xa0", " ")
    s = re.sub(r"(?m)^[ \t]*\\n[ \t]*$", "", s)   # some boards leave a literal backslash-n on a line of its own
    lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in s.split("\n")]
    out, blank = [], 0
    for ln in lines:
        if ln:
            out.append(ln)
            blank = 0
        elif out and blank == 0:
            out.append("")
            blank = 1
    return "\n".join(out).strip()


def _clean_inline(value) -> str:
    return re.sub(r"\s+", " ", html_to_text(value).replace("\n", " ")).strip()


# ---------------------------------------------------------------- JSON-LD

_LD_RE = re.compile(r"<script\b[^>]*\btype\s*=\s*[\"']?application/ld\+json[\"']?[^>]*>(.*?)<\/script>", re.I | re.S)


def _ld_blocks(page: str):
    for m in _LD_RE.finditer(page):
        text = m.group(1).strip()
        text = re.sub(r"^\s*<!--|-->\s*$", "", text).strip()
        text = re.sub(r"^\s*//\s*<!\[CDATA\[|//\s*\]\]>\s*$", "", text).strip()
        if not text:
            continue
        try:
            yield json.loads(text, strict=False)
        except ValueError:
            continue


def _walk(node):
    if isinstance(node, list):
        for x in node:
            yield from _walk(x)
    elif isinstance(node, dict):
        yield node
        for key in ("@graph", "mainEntity", "itemListElement", "item"):
            if key in node:
                yield from _walk(node[key])


def _is_type(node: dict, name: str) -> bool:
    t = node.get("@type")
    ts = t if isinstance(t, list) else [t]
    return any(isinstance(x, str) and x.rsplit("/", 1)[-1].lower() == name.lower() for x in ts)


def find_job_postings(page: str) -> list:
    out = []
    for block in _ld_blocks(page):
        for node in _walk(block):
            if _is_type(node, "JobPosting"):
                out.append(node)
    return out


def _as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def _name_of(v) -> str:
    if isinstance(v, str):
        return _clean_inline(v)
    if isinstance(v, dict):
        return _clean_inline(v.get("name") or v.get("legalName") or "")
    return ""


_COUNTRY_SHORT = {"usa": "US", "us": "US", "u.s.": "US", "u.s.a.": "US", "united states": "US",
                  "united states of america": "US", "america": "US"}


def _short_country(name: str) -> str:
    return _COUNTRY_SHORT.get(name.strip().lower(), name.strip())


def _address_text(loc) -> str:
    """'City, ST' (country added when it is not the US) from a Place / PostalAddress."""
    if isinstance(loc, str):
        return _clean_inline(loc)
    if not isinstance(loc, dict):
        return ""
    addr = loc.get("address", loc)
    if isinstance(addr, str):
        return _clean_inline(addr)
    if not isinstance(addr, dict):
        return _name_of(loc)
    city = _clean_inline(addr.get("addressLocality") or "")
    region = _clean_inline(addr.get("addressRegion") or "")
    country = addr.get("addressCountry")
    country = _name_of(country) if not isinstance(country, str) else _clean_inline(country)
    parts = [p for p in (city, region) if p]
    if country and _short_country(country) != "US":
        parts.append(_short_country(country))
    if not parts and country:
        parts.append(_short_country(country))
    return ", ".join(parts) or _name_of(loc)


def _location_text(node: dict) -> str:
    jlt = " ".join(str(x) for x in _as_list(node.get("jobLocationType"))).upper()
    remote = "TELECOMMUTE" in jlt
    places = []
    for loc in _as_list(node.get("jobLocation")):
        t = _address_text(loc)
        if t and t not in places:
            places.append(t)
    applicant = []
    for a in _as_list(node.get("applicantLocationRequirements")):
        t = _short_country(_name_of(a)) if a else ""
        if t and t not in applicant:
            applicant.append(t)
    if remote:
        where = applicant or places
        if not where:
            return "Remote"
        return "Remote (" + ", ".join(where[:4]) + ")"
    if places:
        text = "; ".join(places[:3]) + ("; and more" if len(places) > 3 else "")
        return text
    if applicant:
        return ", ".join(applicant[:4])
    return ""


_TYPE_NAMES = {
    "FULL_TIME": "Full Time", "FULLTIME": "Full Time", "PART_TIME": "Part Time", "PARTTIME": "Part Time",
    "CONTRACTOR": "Contract", "CONTRACT": "Contract", "TEMPORARY": "Contract", "TEMP": "Contract",
    "INTERN": "Internship", "INTERNSHIP": "Internship", "VOLUNTEER": "Volunteer",
    "PER_DIEM": "Per Diem", "OTHER": "",
}


def _job_type_text(node: dict) -> str:
    out = []
    for v in _as_list(node.get("employmentType")):
        key = re.sub(r"[\s-]+", "_", str(v).strip()).upper()
        name = _TYPE_NAMES.get(key)
        if name is None:  # already readable text, e.g. "Contract-to-hire"
            name = _clean_inline(v).title() if str(v).strip() else ""
        if name and name not in out:
            out.append(name)
    return ", ".join(out)


def _num(v):
    try:
        if isinstance(v, bool):
            return None
        if isinstance(v, str):
            v = v.replace(",", "").replace("$", "").strip()
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _money(n: float, symbol: str, hourly: bool) -> str:
    if hourly:
        txt = f"{n:,.2f}".rstrip("0").rstrip(".") if n != int(n) else f"{int(n):,}"
        if "." in txt and len(txt.split(".")[1]) == 1:
            txt += "0"
    else:
        txt = f"{int(round(n)):,}"
    return f"{symbol}{txt}"


def _salary_text(node: dict) -> str:
    """Format baseSalary like the tracker's existing text: '$70 - $80 / hr', '$120,000 - $150,000 / yr'."""
    for base in _as_list(node.get("baseSalary")):
        if not isinstance(base, dict):
            continue
        cur = str(base.get("currency") or "").strip().upper()
        val = base.get("value", base)
        if not isinstance(val, dict):
            val = {"value": val}
        lo = _num(val.get("minValue"))
        hi = _num(val.get("maxValue"))
        single = _num(val.get("value"))
        if lo is None and hi is None:
            lo = single
        if lo is None and hi is None:
            continue
        lo = lo if lo is not None else hi
        hi = hi if hi is not None else lo
        if hi < lo:
            lo, hi = hi, lo
        unit = str(val.get("unitText") or base.get("unitText") or "").strip().upper()
        unit = {"HOUR": "hr", "HOURLY": "hr", "YEAR": "yr", "YEARLY": "yr", "ANNUAL": "yr",
                "MONTH": "mo", "MONTHLY": "mo", "WEEK": "wk", "WEEKLY": "wk", "DAY": "day", "DAILY": "day"}.get(unit, "")
        if not unit:  # no unit given: guess from the size of the number
            unit = "hr" if hi < 1000 else "yr"
        symbol = "$" if cur in ("", "USD") else cur + " "
        hourly = unit == "hr"
        a, b = _money(lo, symbol, hourly), _money(hi, symbol, hourly)
        return f"{a} / {unit}" if lo == hi else f"{a} - {b} / {unit}"
    return ""


def _date_text(v) -> str:
    m = re.match(r"\s*(\d{4}-\d{2}-\d{2})", str(v or ""))
    return m.group(1) if m else ""


def _meta(page: str, key: str) -> str:
    for m in re.finditer(r"<meta\b[^>]*>", page, re.I):
        tag = m.group(0)
        k = re.search(r"\b(?:property|name)\s*=\s*[\"']([^\"']+)[\"']", tag, re.I)
        if k and k.group(1).lower() == key.lower():
            c = re.search(r"\bcontent\s*=\s*(\"([^\"]*)\"|'([^']*)')", tag, re.I | re.S)
            if c:
                return _clean_inline(c.group(2) if c.group(2) is not None else c.group(3))
    return ""


def source_name(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    for frag, name in (("dice.com", "Dice"), ("greenhouse.io", "Greenhouse"), ("lever.co", "Lever"),
                       ("ashbyhq.com", "Ashby"), ("myworkdayjobs.com", "Workday"),
                       ("linkedin.com", "LinkedIn"), ("indeed.com", "Indeed"),
                       ("smartrecruiters.com", "SmartRecruiters"), ("workable.com", "Workable"),
                       ("icims.com", "iCIMS"), ("jobvite.com", "Jobvite")):
        if host == frag or host.endswith("." + frag):
            return name
    return host


def parse_posting(node: dict, page: str, url: str) -> dict:
    """A tracker job dict (with description) from one JobPosting node."""
    title = _clean_inline(node.get("title") or node.get("name") or "")
    org = node.get("hiringOrganization")
    company = _name_of(_as_list(org)[0]) if org else ""
    if not company:
        company = _meta(page, "og:site_name")
    if not title or not company:
        raise CannotRead("the posting data has no title or company")
    return {
        "title": title,
        "company": company,
        "date_posted": _date_text(node.get("datePosted")),
        "location": _location_text(node),
        "job_type": _job_type_text(node),
        "salary_text": _salary_text(node),
        "description": html_to_text(node.get("description") or ""),
        "url": url,
        "source": source_name(url),
    }


# ---------------------------------------------------------------- og: fallback

_SEPS = (" | ", " - ", " – ", " — ", " · ", " at ", " @ ")


def _norm_words(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def parse_og(page: str, url: str) -> dict:
    """Title + company from og:title only when both are clear; else raise CannotRead."""
    og_title = _meta(page, "og:title")
    site = _meta(page, "og:site_name")
    desc = _meta(page, "og:description") or _meta(page, "description")
    if not og_title or len(desc) < MIN_DESCRIPTION_CHARS:
        raise CannotRead("no job data found")
    t = re.sub(r"^(job application for|apply for|apply to)\s+", "", og_title, flags=re.I).strip()
    title = company = ""
    host_word = _norm_words((urlsplit(url).hostname or "").replace("www.", "").split(".")[0])
    for sep in _SEPS:
        if sep in t:
            left, right = (p.strip() for p in t.rsplit(sep, 1))
            if not left or not right:
                continue
            known = [_norm_words(x) for x in (site, host_word) if x]
            if sep.strip() in ("at", "@") and len(t.split(sep)) == 2:
                title, company = left, right
            elif any(k and (k in _norm_words(right) or _norm_words(right) in k) for k in known):
                title, company = left, right
            elif any(k and (k in _norm_words(left) or _norm_words(left) in k) for k in known):
                title, company = right, left
            break
    if not title or not company or len(title) > 150 or len(company) > 100:
        raise CannotRead("could not tell the title and company apart")
    return {"title": title, "company": company, "date_posted": "", "location": "", "job_type": "",
            "salary_text": "", "description": desc, "url": url, "source": source_name(url)}


_GH_HOSTS = {"boards.greenhouse.io": "boards-api.greenhouse.io",
             "job-boards.greenhouse.io": "boards-api.greenhouse.io",
             "boards.eu.greenhouse.io": "boards-api.eu.greenhouse.io",
             "job-boards.eu.greenhouse.io": "boards-api.eu.greenhouse.io"}


def read_greenhouse_api(url: str, fetcher) -> dict:
    """Greenhouse's newer job pages have no JSON-LD, but their public job API has the same data."""
    p = urlsplit(url)
    api_host = _GH_HOSTS.get((p.hostname or "").lower())
    m = re.match(r"^/([^/]+)/jobs/(\d+)", p.path)
    if not api_host or not m:
        raise CannotRead("not a Greenhouse posting")
    api = f"https://{api_host}/v1/boards/{m.group(1)}/jobs/{m.group(2)}?pay_transparency=true"
    try:
        data = json.loads(fetcher(api))
    except ValueError:
        raise CannotRead("the Greenhouse job API gave an unreadable answer")
    if not isinstance(data, dict):
        raise CannotRead("the Greenhouse job API gave an unexpected answer")
    title = _clean_inline(data.get("title") or "")
    company = _clean_inline(data.get("company_name") or "") or m.group(1)
    if not title:
        raise CannotRead("the Greenhouse job API has no title")
    loc = data.get("location")
    location = _clean_inline(loc.get("name") if isinstance(loc, dict) else loc or "")
    salary = ""
    ranges = [r for r in (data.get("pay_input_ranges") or []) if isinstance(r, dict)]
    if len(ranges) == 1:
        r = ranges[0]
        lo, hi = _num(r.get("min_cents")), _num(r.get("max_cents"))
        if lo and hi:
            cur = str(r.get("currency_type") or "USD").upper()
            symbol = "$" if cur == "USD" else cur + " "
            lo, hi = lo / 100, hi / 100
            salary = f"{_money(lo, symbol, False)} - {_money(hi, symbol, False)} / yr" if lo != hi \
                else f"{_money(lo, symbol, False)} / yr"
    return {"title": title, "company": company,
            "date_posted": _date_text(data.get("first_published") or data.get("updated_at")),
            "location": location, "job_type": "", "salary_text": salary,
            "description": html_to_text(data.get("content") or ""), "url": url, "source": "Greenhouse"}


def read_job(url: str, page: str) -> dict:
    """Parse a fetched page into a job dict, or raise CannotRead."""
    postings = find_job_postings(page)
    last = None
    for node in postings:
        try:
            return parse_posting(node, page, url)
        except CannotRead as e:
            last = e
    if postings and last:
        raise last
    return parse_og(page, url)


# ---------------------------------------------------------------- add

def job_summary(job: dict) -> dict:
    keep = ("id", "title", "company", "fit", "location", "job_type", "salary_text", "url", "source",
            "date_scanned", "date_posted")
    return {k: job.get(k) for k in keep}


def add_from_url(url: str, fetcher=None) -> dict:
    """Process one posting URL. Returns {"status": "exists"|"added", "job": {...}, ...}.

    Raises AddJobError (bad link, page gone) or CannotRead (the caller then hands it to Ava).
    """
    url = validate_url(url)
    fetcher = fetcher or fetch_page
    state = jobstore.load_state()

    job = find_existing(url=url)
    if job:
        return {"status": "exists", "list": list_for(job["id"], state), "job": job_summary(job)}

    try:
        raw = read_job(url, fetcher(url))
    except CannotRead:
        raw = read_greenhouse_api(url, fetcher)   # raises CannotRead again for anything else

    # Company + title is the second way a job can already be tracked.
    job = find_existing(company=raw["company"], title=raw["title"])
    if job:
        return {"status": "exists", "list": list_for(job["id"], state), "job": job_summary(job)}

    raw["date_scanned"] = jobstore.today_str()
    summary = jobstore.merge_jobs([raw])
    if summary["skipped_ignored"] or summary["skipped_existing"]:
        label = (summary["skipped_ignored"] or summary["skipped_existing"])[0]
        job = jobstore.find_job(label["id"]) or label
        state = jobstore.load_state()
        return {"status": "exists", "list": list_for(label["id"], state), "job": job_summary(job)}
    if not summary["added"]:
        reason = (summary["errors"] or [{"error": "the job was not added"}])[0]["error"]
        raise AddJobError(f"Could not add the job: {reason}")
    job = jobstore.find_job(summary["added"][0]["id"])
    if job is None:
        raise AddJobError("The job was added but could not be read back. Press Refresh.")
    return {"status": "added", "list": "Active", "job": job_summary(job)}
