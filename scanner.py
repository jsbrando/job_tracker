"""Local multi-source job scanner for the job tracker.

Queries public, unauthenticated job feeds and ATS boards, applies the filters in
web/search_criteria.json, and returns tracker-shaped job dicts (with descriptions).
One flaky source never stops the rest of the run.

Python standard library only.
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import addjob
import fit
import jobstore

BASE_DIR = jobstore.BASE_DIR
PIPELINE_FILE = BASE_DIR / "config" / "pipeline.json"
ATS_FILE = BASE_DIR / "config" / "ats_boards.json"
CRITERIA_FILE = BASE_DIR / "web" / "search_criteria.json"
SKILLS_FILE = BASE_DIR / "config" / "skills.json"

USER_AGENT = addjob.USER_AGENT
FETCH_TIMEOUT = 20

TITLE_RE = re.compile(
    r"\b(data engineer(?:ing)?|analytics engineer(?:ing)?|fabric engineer|"
    r"data platform|azure devops|site reliability|\bsre\b|data architect|"
    r"databricks|platform engineer|data reliability|observability|telemetry|"
    r"cloud data)\b",
    re.I,
)
SKIP_TITLE_RE = re.compile(
    r"\b(intern|internship|junior|jr\.?|entry[- ]level|principal|"
    r"director|head of|\bvp\b|sales|recruiter|account executive)\b",
    re.I,
)
NON_US_RE = re.compile(
    r"\b(india|canada|united kingdom|\buk\b|england|ireland|germany|france|"
    r"netherlands|poland|spain|italy|brazil|mexico|australia|singapore|"
    r"philippines|emea|apac|latam|europe|ontario|toronto|vancouver|"
    r"london|berlin|dublin|bangalore|bengaluru|hyderabad)\b",
    re.I,
)
US_HINT_RE = re.compile(
    r"\b(united states|\busa\b|\bu\.s\.a?\.?\b|\bus\b|remote[- ]us|"
    r"alabama|alaska|arizona|arkansas|california|colorado|connecticut|"
    r"delaware|florida|georgia|hawaii|idaho|illinois|indiana|iowa|kansas|"
    r"kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|"
    r"mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|"
    r"new mexico|new york|north carolina|north dakota|ohio|oklahoma|oregon|"
    r"pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|"
    r"utah|vermont|virginia|washington|west virginia|wisconsin|wyoming|"
    r"district of columbia|\bdc\b)\b",
    re.I,
)
EXPIRED_RE = re.compile(
    r"(no longer accepting applications|this job is no longer available|"
    r"job (?:posting )?(?:has )?expired|position has been filled|"
    r"this posting is closed|job not found|posting not found|"
    r"sorry, this job has expired)",
    re.I,
)
HYBRID_RE = re.compile(r"\bhybrid\b", re.I)
REMOTE_RE = re.compile(
    r"\b(remote|telecommut|work from home|work from anywhere|fully distributed)\b",
    re.I,
)
ONSITE_RE = re.compile(r"\b(on-?site|in[- ]office|in[- ]person)\b", re.I)
PART_TIME_RE = re.compile(r"\bpart[- ]time\b", re.I)
SEATTLE_CITY_RE = re.compile(r"\b(seattle|bellevue|redmond)\b", re.I)


def load_pipeline_config() -> dict:
    cfg = jobstore.read_json(PIPELINE_FILE, {}) or {}
    return cfg if isinstance(cfg, dict) else {}


def load_ats_boards() -> dict:
    data = jobstore.read_json(ATS_FILE, {}) or {}
    return data if isinstance(data, dict) else {}


def load_criteria() -> dict:
    data = jobstore.read_json(CRITERIA_FILE, {}) or {}
    return data if isinstance(data, dict) else {}


def _clean(value) -> str:
    return re.sub(r"\s+", " ", html.unescape(str(value or "")).replace("\xa0", " ")).strip()


def _date_only(value) -> str:
    s = str(value or "").strip()
    if not s:
        return ""
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        return m.group(1)
    try:
        n = float(s)
        if n > 10_000_000_000:  # milliseconds
            n = n / 1000.0
        if n > 1_000_000_000:
            return datetime.fromtimestamp(n, tz=timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError, OverflowError):
        pass
    return ""


def _today():
    return datetime.now().date()


def fetch_url(url: str, timeout: int = FETCH_TIMEOUT, headers: dict | None = None) -> tuple[int, str, str]:
    """GET url. Returns (status, final_url, body text). Raises on network failure."""
    hdrs = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/json,application/xhtml+xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate",
    }
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    opener = urllib.request.build_opener(addjob._SafeRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:
            # Read the full compressed body. Truncating gzip before inflate breaks JSON APIs.
            raw = resp.read(20 * 1024 * 1024)
            charset = resp.headers.get_content_charset()
            encoding = resp.headers.get("Content-Encoding", "")
            status = getattr(resp, "status", 200)
            final = resp.geturl()
    except urllib.error.HTTPError as e:
        raw = e.read(addjob.MAX_BYTES) if e.fp else b""
        charset = None
        encoding = e.headers.get("Content-Encoding", "") if e.headers else ""
        text = addjob._decode_body(raw, encoding, charset) if raw else ""
        return e.code, url, text
    text = addjob._decode_body(raw, encoding, charset)
    if len(text) > addjob.MAX_BYTES:
        text = text[: addjob.MAX_BYTES]
    return status, final, text


def fetch_json(url: str, timeout: int = FETCH_TIMEOUT, headers: dict | None = None):
    status, _, body = fetch_url(url, timeout=timeout, headers=headers)
    if status >= 400:
        raise RuntimeError(f"HTTP {status}")
    return json.loads(body)


def _call_fetch_json(fetcher, url, headers=None):
    if headers:
        try:
            return fetcher(url, headers=headers)
        except TypeError:
            return fetcher(url)
    return fetcher(url)


# ---------------------------------------------------------------- job shaping

def make_job(**kwargs) -> dict:
    job = {
        "title": _clean(kwargs.get("title")),
        "company": _clean(kwargs.get("company")),
        "location": _clean(kwargs.get("location")),
        "job_type": _clean(kwargs.get("job_type")),
        "salary_text": _clean(kwargs.get("salary_text")),
        "url": str(kwargs.get("url") or "").strip(),
        "source": _clean(kwargs.get("source")),
        "date_posted": _date_only(kwargs.get("date_posted")),
        "description": str(kwargs.get("description") or "").strip(),
    }
    if job["salary_text"] and not job.get("salary_type"):
        low = job["salary_text"].lower()
        if re.search(r"/\s*h(ou)?r|per hour|hourly", low):
            job["salary_type"] = "hourly"
        elif re.search(r"/\s*y(ea)?r|per year|annual|yearly|\d\s*k\b", low):
            job["salary_type"] = "annual"
        else:
            job["salary_type"] = "none"
    return job


def existing_keys():
    jobs = jobstore.load_jobs().get("jobs", [])
    ids = {j.get("id") for j in jobs}
    urls = {jobstore.normalize_url(j.get("url") or "") for j in jobs if j.get("url")}
    cts = {jobstore._ct_key(j) for j in jobs if jobstore._ct_key(j)}
    ignored = {jid for jid, m in jobstore.load_state().get("marks", {}).items() if m.get("ignored")}
    return ids, urls, cts, ignored


def already_tracked(job: dict, keys=None) -> bool:
    ids, urls, cts, ignored = keys or existing_keys()
    jid = jobstore.stable_job_id(job)
    if jid in ids or jid in ignored:
        return True
    url = jobstore.normalize_url(job.get("url") or "")
    if url and url in urls:
        return True
    ct = jobstore._ct_key(job)
    return bool(ct and ct in cts)


# ---------------------------------------------------------------- filters

def _banned(url: str, cfg: dict) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    blob = (url or "").lower()
    for d in cfg.get("banned_domains") or ["remotenex"]:
        d = str(d).lower()
        if d and (d in host or d in blob):
            return True
    return False


def _arrangement(job: dict) -> str | None:
    loc = job.get("location") or ""
    desc = job.get("description") or ""
    blob = loc + "\n" + desc[:4000]
    if HYBRID_RE.search(loc) or HYBRID_RE.search(desc[:2500]):
        return "hybrid"
    if REMOTE_RE.search(loc):
        return "remote"
    if ONSITE_RE.search(loc) and not REMOTE_RE.search(blob):
        return "onsite"
    if REMOTE_RE.search(desc[:2500]):
        return "remote"
    return None


def _is_us(job: dict) -> bool:
    loc = job.get("location") or ""
    desc_head = (job.get("description") or "")[:1500]
    blob = loc + " " + desc_head
    if NON_US_RE.search(loc) and not US_HINT_RE.search(loc):
        return False
    if US_HINT_RE.search(blob) or REMOTE_RE.search(loc) or not loc:
        if NON_US_RE.search(loc) and not US_HINT_RE.search(loc):
            return False
        return True
    return not NON_US_RE.search(blob)


def _seattle_block(job: dict, cfg: dict) -> bool:
    loc = job.get("location") or ""
    company = job.get("company") or ""
    arr = _arrangement(job)
    seattle_cities = [c.lower() for c in (cfg.get("seattle_area") or ["seattle", "bellevue", "redmond"])]
    seattle_employers = [c.lower() for c in (cfg.get("seattle_employers") or [])]
    in_city = any(c in loc.lower() for c in seattle_cities) or bool(SEATTLE_CITY_RE.search(loc))
    is_seattle_employer = any(e and e in company.lower() for e in seattle_employers)
    fully_remote = arr == "remote" and not HYBRID_RE.search(loc)
    if in_city and arr == "hybrid":
        return True
    if in_city and not fully_remote:
        return True
    if is_seattle_employer and not fully_remote and arr in ("hybrid", "onsite"):
        return True
    return False


def _posted_ok(job: dict, days: int) -> bool:
    posted = job.get("date_posted") or ""
    if not posted:
        return True
    try:
        d = datetime.strptime(posted[:10], "%Y-%m-%d").date()
    except ValueError:
        return True
    return d >= (_today() - timedelta(days=days))


def _job_type_ok(job: dict) -> bool:
    jt = (job.get("job_type") or "") + " " + (job.get("title") or "")
    if PART_TIME_RE.search(jt) or re.search(r"\bintern(ship)?\b", jt, re.I):
        return False
    return True


def _title_ok(job: dict) -> bool:
    title = job.get("title") or ""
    if SKIP_TITLE_RE.search(title):
        return False
    if re.search(r"\bstaff\b", title, re.I) and not re.search(r"staff\s+data\s+engineer", title, re.I):
        return False
    if re.search(r"software engineer", title, re.I) and not re.search(
            r"data engineer|analytics engineer", title, re.I):
        return False
    return bool(TITLE_RE.search(title))


def _strong_fit(job: dict) -> bool:
    if not _title_ok(job):
        return False
    blob = ((job.get("title") or "") + "\n" + (job.get("description") or "")).lower()
    keys = ("azure", "data engineer", "python", "sql", "fabric", "synapse", "adf",
            "databricks", "etl", "pipeline", "analytics")
    return any(k in blob for k in keys)


def _pay_ok(job: dict, cfg: dict) -> bool:
    floor = float(cfg.get("pay_floor_hourly") or 65)
    hours = int(cfg.get("hours_per_year") or 2080)
    hourly = fit.top_of_range_hourly(job, hours)
    if hourly is None:
        return _strong_fit(job)
    return hourly >= floor


def passes_filters(job: dict, cfg: dict | None = None) -> tuple[bool, str]:
    cfg = cfg or load_pipeline_config()
    if not job.get("title") or not job.get("company"):
        return False, "missing title or company"
    if not jobstore.has_posting_link(job.get("url")):
        return False, "no posting link"
    if _banned(job.get("url") or "", cfg):
        return False, "banned domain"
    if not _title_ok(job):
        return False, "title not in target roles"
    if not _job_type_ok(job):
        return False, "job type"
    if not _is_us(job):
        return False, "not US"
    if _seattle_block(job, cfg):
        return False, "Seattle-area hybrid/on-site"
    days = int(cfg.get("posted_within_days") or 14)
    if not _posted_ok(job, days):
        return False, "older than posted window"
    if not _pay_ok(job, cfg):
        return False, "below pay floor or weak fit without salary"
    arr = _arrangement(job)
    if arr == "onsite":
        return False, "on-site"
    return True, "ok"


def url_looks_expired(status: int, body: str) -> bool:
    if status in (404, 410):
        return True
    if status >= 400:
        return False
    return bool(EXPIRED_RE.search(body or ""))


def verify_job_url(job: dict, fetcher=None) -> tuple[bool, str]:
    url = job.get("url") or ""
    fetcher = fetcher or fetch_url
    try:
        status, final, body = fetcher(url)
    except Exception as e:
        # Blocked or timed-out pages stay in: the listing source already returned them.
        return True, f"unverified ({e.__class__.__name__})"
    if _banned(final, load_pipeline_config()):
        return False, "banned domain after redirect"
    if url_looks_expired(status, body):
        return False, "expired or missing"
    if not job.get("description") and body:
        try:
            parsed = addjob.read_job(final or url, body)
            if parsed.get("description"):
                job["description"] = parsed["description"]
            if parsed.get("salary_text") and not job.get("salary_text"):
                job["salary_text"] = parsed["salary_text"]
            if parsed.get("job_type") and not job.get("job_type"):
                job["job_type"] = parsed["job_type"]
            if parsed.get("location") and not job.get("location"):
                job["location"] = parsed["location"]
            if parsed.get("date_posted") and not job.get("date_posted"):
                job["date_posted"] = parsed["date_posted"]
        except Exception:
            text = addjob.html_to_text(body)
            if len(text) > 400:
                job["description"] = text[:20000]
    return True, "ok"


# ---------------------------------------------------------------- sources

def scan_greenhouse(fetcher=None, boards=None) -> list:
    fetcher = fetcher or fetch_json
    boards = boards if boards is not None else (load_ats_boards().get("greenhouse") or {})
    out = []
    for company, token in boards.items():
        url = f"https://boards-api.greenhouse.io/v1/boards/{urllib.parse.quote(str(token))}/jobs?content=true"
        try:
            data = fetcher(url)
        except Exception:
            continue
        for row in data.get("jobs") or []:
            loc = row.get("location") or {}
            location = loc.get("name") if isinstance(loc, dict) else loc
            desc = addjob.html_to_text(row.get("content") or "")
            out.append(make_job(
                title=row.get("title"),
                company=row.get("company_name") or company,
                location=location,
                url=row.get("absolute_url"),
                source="Greenhouse",
                date_posted=row.get("first_published") or row.get("updated_at"),
                description=desc,
            ))
    return out


def scan_lever(fetcher=None, boards=None) -> list:
    fetcher = fetcher or fetch_json
    boards = boards if boards is not None else (load_ats_boards().get("lever") or {})
    out = []
    for company, token in boards.items():
        url = f"https://api.lever.co/v0/postings/{urllib.parse.quote(str(token))}?mode=json"
        try:
            data = fetcher(url)
        except Exception:
            continue
        rows = data if isinstance(data, list) else []
        for row in rows:
            cats = row.get("categories") or {}
            loc = cats.get("location") or row.get("workplaceType") or ""
            if str(row.get("workplaceType") or "").lower() == "remote" and "remote" not in str(loc).lower():
                loc = ("Remote, " + loc).strip(", ")
            salary = ""
            sr = row.get("salaryRange") or {}
            if isinstance(sr, dict) and (sr.get("min") or sr.get("max")):
                lo, hi = sr.get("min"), sr.get("max") or sr.get("min")
                interval = str(sr.get("interval") or "year").lower()
                unit = "hr" if "hour" in interval else "yr"
                salary = f"${lo:,.0f} - ${hi:,.0f} / {unit}" if lo and hi else ""
            out.append(make_job(
                title=row.get("text"),
                company=company,
                location=loc,
                job_type=cats.get("commitment") or "",
                salary_text=salary,
                url=row.get("hostedUrl") or row.get("applyUrl"),
                source="Lever",
                date_posted=row.get("createdAt"),
                description=row.get("descriptionPlain") or addjob.html_to_text(row.get("description") or ""),
            ))
    return out


def scan_ashby(fetcher=None, boards=None) -> list:
    fetcher = fetcher or fetch_json
    boards = boards if boards is not None else (load_ats_boards().get("ashby") or {})
    out = []
    type_map = {"FullTime": "Full Time", "PartTime": "Part Time", "Contract": "Contract",
                "Intern": "Internship", "Temporary": "Contract"}
    for company, token in boards.items():
        url = (f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(str(token))}"
               "?includeCompensation=true")
        try:
            data = fetcher(url)
        except Exception:
            continue
        for row in data.get("jobs") or []:
            if row.get("isListed") is False:
                continue
            loc = row.get("location") or ""
            wt = str(row.get("workplaceType") or "")
            if wt.lower() == "remote" and "remote" not in loc.lower():
                loc = ("Remote, " + loc).strip(", ")
            elif wt.lower() == "hybrid" and "hybrid" not in loc.lower():
                loc = (loc + " (Hybrid)").strip()
            salary = ""
            comp = row.get("compensation") or {}
            if isinstance(comp, dict):
                salary = _clean(comp.get("compensationTierSummary") or comp.get("scrapeableCompensationSalarySummary") or "")
            out.append(make_job(
                title=row.get("title"),
                company=company,
                location=loc,
                job_type=type_map.get(row.get("employmentType") or "", row.get("employmentType") or ""),
                salary_text=salary,
                url=row.get("jobUrl") or row.get("applyUrl"),
                source="Ashby",
                date_posted=row.get("publishedAt"),
                description=row.get("descriptionPlain") or addjob.html_to_text(row.get("descriptionHtml") or ""),
            ))
    return out


def _linkedin_job_id(url: str) -> str:
    m = re.search(r"(\d{8,})", url or "")
    return m.group(1) if m else ""


def parse_linkedin_cards(page: str) -> list:
    jobs = []
    for card in re.split(r"<li>", page)[1:]:
        href = re.search(r'href="(https://www\.linkedin\.com/jobs/view/[^"]+)"', card)
        title = re.search(r'base-search-card__title[^>]*>(.*?)</h3>', card, re.S)
        company = re.search(r'base-search-card__subtitle[\s\S]*?<a[^>]*>(.*?)</a>', card)
        loc = re.search(r'job-search-card__location[^>]*>(.*?)</span>', card, re.S)
        posted = re.search(r'<time[^>]*datetime="([^"]+)"', card)
        if not href or not title:
            continue
        url = html.unescape(href.group(1)).split("?")[0]
        jobs.append(make_job(
            title=addjob.html_to_text(title.group(1)),
            company=addjob.html_to_text(company.group(1) if company else ""),
            location=addjob.html_to_text(loc.group(1) if loc else ""),
            url=url,
            source="LinkedIn",
            date_posted=posted.group(1) if posted else "",
        ))
    return jobs


def fetch_linkedin_description(job: dict, fetcher=None) -> None:
    jid = _linkedin_job_id(job.get("url") or "")
    if not jid:
        return
    fetcher = fetcher or fetch_url
    try:
        status, _, body = fetcher(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{jid}")
    except Exception:
        return
    if status >= 400 or not body:
        return
    text = addjob.html_to_text(body)
    if len(text) > 200:
        job["description"] = text[:20000]
    if not job.get("salary_text"):
        m = re.search(r"\$\s*\d[\d,]*(?:\.\d+)?\s*(?:-|–|to)\s*\$?\s*\d[\d,]*(?:\.\d+)?\s*(?:/\s*(?:hr|hour|yr|year))?", text, re.I)
        if m:
            job["salary_text"] = _clean(m.group(0))


def scan_linkedin(fetcher=None, queries=None, pages: int = 2) -> list:
    fetcher = fetcher or fetch_url
    cfg = load_pipeline_config()
    queries = queries or cfg.get("search_queries") or ["Azure Data Engineer"]
    out, seen = [], set()
    for q in queries:
        for page in range(pages):
            params = urllib.parse.urlencode({
                "keywords": q,
                "location": "United States",
                "f_WT": "2",
                "f_TPR": "r1209600",
                "start": str(page * 10),
            })
            url = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?" + params
            status, _, body = fetcher(url)
            if status == 429:
                time.sleep(2.5)
                status, _, body = fetcher(url)
            if status >= 400:
                raise RuntimeError(f"LinkedIn HTTP {status}")
            cards = parse_linkedin_cards(body)
            if not cards:
                break
            for job in cards:
                key = jobstore.normalize_url(job["url"])
                if key in seen:
                    continue
                seen.add(key)
                out.append(job)
            time.sleep(0.8)
    return out


def parse_dice_page(page: str) -> list:
    jobs = []
    # Dice embeds jobList JSON in the Next.js payload with escaped quotes.
    text = page.replace('\\"', '"')
    for m in re.finditer(
        r'\{"id":"[^"]+","guid":"([^"]+)","detailsPageUrl":"(https://www\.dice\.com/job-detail/[^"]+)"'
        r'.*?"companyName":"(.*?)".*?"employmentType":"(.*?)".*?"postedDate":"(.*?)".*?"salary":"(.*?)".*?"summary":"(.*?)".*?"title":"(.*?)".*?"isRemote":(true|false)',
        text,
    ):
        guid, url, company, emp, posted, salary, summary, title, remote = m.groups()
        loc = "Remote" if remote == "true" else ""
        if salary.lower() in ("depends on experience", "none", "n/a"):
            salary = ""
        jobs.append(make_job(
            title=title.encode("utf-8").decode("unicode_escape") if "\\" in title else title,
            company=company,
            location=loc,
            job_type=emp,
            salary_text=salary,
            url=url,
            source="Dice",
            date_posted=posted,
            description=summary,
        ))
    if jobs:
        return jobs
    # Fallback: collect job-detail links and nearby aria-labels.
    for m in re.finditer(r'aria-label="View Details for ([^"]+)"[^>]*href="(/job-detail/[^"]+)"', page):
        title, path = m.group(1), m.group(2)
        title = re.sub(r"\s*\([0-9a-f]{8,}\)\s*$", "", title)
        jobs.append(make_job(
            title=title,
            company="",
            location="Remote",
            url="https://www.dice.com" + path,
            source="Dice",
        ))
    return jobs


def scan_dice(fetcher=None, queries=None) -> list:
    fetcher = fetcher or fetch_url
    cfg = load_pipeline_config()
    queries = queries or cfg.get("search_queries") or ["Azure Data Engineer"]
    out, seen = [], set()
    for q in queries:
        params = urllib.parse.urlencode({
            "q": q,
            "filters.workplaceTypes": "Remote",
            "filters.postedDate": "FOURTEEN",
        })
        url = "https://www.dice.com/jobs?" + params
        status, _, body = fetcher(url)
        if status >= 400:
            raise RuntimeError(f"Dice HTTP {status}")
        for job in parse_dice_page(body):
            key = jobstore.normalize_url(job["url"])
            if key in seen:
                continue
            seen.add(key)
            out.append(job)
        time.sleep(0.3)
    return out


def scan_remotive(fetcher=None) -> list:
    fetcher = fetcher or fetch_json
    data = fetcher("https://remotive.com/api/remote-jobs?category=software-dev")
    out = []
    for row in data.get("jobs") or []:
        out.append(make_job(
            title=row.get("title"),
            company=row.get("company_name"),
            location=row.get("candidate_required_location") or "Remote",
            job_type=row.get("job_type") or "",
            salary_text=row.get("salary") or "",
            url=row.get("url"),
            source="Remotive",
            date_posted=row.get("publication_date"),
            description=addjob.html_to_text(row.get("description") or ""),
        ))
    return out


def scan_remoteok(fetcher=None) -> list:
    fetcher = fetcher or fetch_json
    data = fetcher("https://remoteok.com/api")
    rows = data[1:] if isinstance(data, list) and data else []
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        salary = ""
        lo, hi = row.get("salary_min"), row.get("salary_max")
        try:
            if hi:
                salary = f"${int(lo or hi):,} - ${int(hi):,} / yr"
        except (TypeError, ValueError):
            salary = ""
        loc = row.get("location") or "Remote"
        if loc and "remote" not in loc.lower():
            loc = "Remote, " + loc
        out.append(make_job(
            title=row.get("position") or row.get("title"),
            company=row.get("company"),
            location=loc,
            salary_text=salary,
            url=row.get("url") or (f"https://remoteok.com/remote-jobs/{row.get('id')}" if row.get("id") else ""),
            source="Remote OK",
            date_posted=row.get("date"),
            description=addjob.html_to_text(row.get("description") or ""),
        ))
    return out


def scan_usajobs(fetcher=None) -> list:
    import os
    key = os.environ.get("USAJOBS_API_KEY", "").strip()
    email = os.environ.get("USAJOBS_USER_AGENT", "").strip() or "job-tracker@localhost"
    if not key:
        return []
    fetcher = fetcher or fetch_json
    headers = {
        "Host": "data.usajobs.gov",
        "User-Agent": email,
        "Authorization-Key": key,
    }
    url = "https://data.usajobs.gov/api/search?" + urllib.parse.urlencode({
        "Keyword": "Data Engineer",
        "ResultsPerPage": "50",
        "RemoteIndicator": "True",
    })
    data = _call_fetch_json(fetcher, url, headers)
    items = (((data or {}).get("SearchResult") or {}).get("SearchResultItems") or [])
    out = []
    for item in items:
        d = item.get("MatchedObjectDescriptor") or {}
        locs = d.get("PositionLocation") or []
        loc = ", ".join(_clean(x.get("LocationName")) for x in locs if isinstance(x, dict)) or "Remote"
        pay = ""
        rem = (d.get("PositionRemuneration") or [{}])[0]
        if rem.get("MinimumRange") or rem.get("MaximumRange"):
            pay = f"${rem.get('MinimumRange')} - ${rem.get('MaximumRange')} / yr"
        out.append(make_job(
            title=d.get("PositionTitle"),
            company=d.get("OrganizationName") or "USAJOBS",
            location=loc,
            job_type="Full Time",
            salary_text=pay,
            url=d.get("PositionURI"),
            source="USAJOBS",
            date_posted=d.get("PublicationStartDate"),
            description=d.get("QualificationSummary") or "",
        ))
    return out


SOURCES = (
    ("Greenhouse", scan_greenhouse),
    ("Lever", scan_lever),
    ("Ashby", scan_ashby),
    ("LinkedIn", scan_linkedin),
    ("Dice", scan_dice),
    ("Remotive", scan_remotive),
    ("Remote OK", scan_remoteok),
    ("USAJOBS", scan_usajobs),
)


def score_job_fit(job: dict) -> int:
    """Score Fit for a scanned job and store it on the dict. Does not write jobs.json."""
    import fit
    score, breakdown = fit.score_job(job, job.get("description") or None)
    fit.apply_score(job, score, breakdown)
    return int(score)


def meets_board_fit(job: dict, min_board_fit: int) -> tuple[bool, int | None]:
    """True when the job's Fit is at or above the board cutoff."""
    try:
        score = job.get("fit_score")
        if score is None:
            score = job.get("fit")
        if score is None:
            score = score_job_fit(job)
        score = int(round(float(score)))
    except Exception:
        return False, None
    return score >= int(min_board_fit), score


def scan_all(fetcher_map=None, verify=None, skip_tracked=True, min_board_fit=None) -> dict:
    """Run every source. Returns {jobs, sources, errors, skipped}."""
    cfg = load_pipeline_config()
    verify = cfg.get("verify_urls", True) if verify is None else verify
    if min_board_fit is None:
        min_board_fit = int(cfg.get("min_board_fit") or 65)
    fetcher_map = fetcher_map or {}
    keys = existing_keys() if skip_tracked else None
    found, kept, skipped, errors, source_stats = [], [], [], [], []

    for name, fn in SOURCES:
        stat = {"source": name, "fetched": 0, "kept": 0, "error": ""}
        try:
            kwargs = {}
            if name in fetcher_map:
                kwargs["fetcher"] = fetcher_map[name]
            jobs = fn(**kwargs) if kwargs else fn()
            stat["fetched"] = len(jobs)
            found.extend(jobs)
        except Exception as e:
            stat["error"] = f"{e.__class__.__name__}: {e}"
            errors.append({"source": name, "error": stat["error"]})
        source_stats.append(stat)

    seen_urls, seen_ct = set(), set()
    for job in found:
        url_key = jobstore.normalize_url(job.get("url") or "")
        ct = jobstore._ct_key(job)
        if url_key and url_key in seen_urls:
            skipped.append({**job, "reason": "duplicate in scan"})
            continue
        if ct and ct in seen_ct:
            skipped.append({**job, "reason": "duplicate company+title in scan"})
            continue
        if skip_tracked and already_tracked(job, keys):
            skipped.append({**job, "reason": "already tracked"})
            continue
        ok, reason = passes_filters(job, cfg)
        if not ok:
            skipped.append({**job, "reason": reason})
            continue
        if verify:
            live, why = verify_job_url(job)
            if not live:
                skipped.append({**job, "reason": why})
                continue
            ok, reason = passes_filters(job, cfg)
            if not ok:
                skipped.append({**job, "reason": reason})
                continue
        if job.get("source") == "LinkedIn" and not job.get("description"):
            fetch_linkedin_description(job)
        ok, score = meets_board_fit(job, min_board_fit)
        if not ok:
            label = "unscored" if score is None else f"fit {score} below board minimum {min_board_fit}"
            skipped.append({**job, "reason": label})
            continue
        if url_key:
            seen_urls.add(url_key)
        if ct:
            seen_ct.add(ct)
        kept.append(job)

    for stat in source_stats:
        stat["kept"] = sum(1 for j in kept if j.get("source") == stat["source"]
                           or (stat["source"] == "Greenhouse" and j.get("source") == "Greenhouse")
                           or (stat["source"] == "Remote OK" and j.get("source") == "Remote OK"))
    return {
        "jobs": kept,
        "sources": source_stats,
        "errors": errors,
        "skipped": skipped,
        "fetched": len(found),
    }
