"""Local tailored cover-letter generation for the job tracker.

Uses local Ollama when it is running, optional cloud keys if configured, and a
deterministic template when no model is available. Letters are sanitized against
Jason's writing rules and rendered to .docx with the standard library only.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

import coverletter
import jobstore
import scanner

PROFILE_FILE = jobstore.BASE_DIR / "config" / "profile.json"

VERIFIED_METRICS = (
    "moving over a petabyte of data tenant-to-tenant in Azure using Python and Azure Data Factory for a security compliance initiative",
    "over 250 pipelines powering Xbox leadership reporting moving hundreds of thousands of records daily",
    "client telemetry ingestion handling nearly 30 million events a day in near real time",
)

CERT_RE = re.compile(r"\bDP-?\s?(900|203|600|700)\b", re.I)
EXCITED_RE = re.compile(r"\bI am excited to apply\b[^.]*\.?\s*", re.I)
EMDASH_RE = re.compile(r"\s+[—–]\s+")
THIRD_PERSON_RE = re.compile(r"\b(Jason Brandolini is|he is a|his experience)\b", re.I)
CONSULTING_RE = re.compile(
    r"\b(I would welcome the opportunity to leverage my expertise|"
    r"please find my resume attached|thank you for your consideration of my application)\b",
    re.I,
)
INVENTED_SCALE_RE = re.compile(
    r"\b(\d+(?:\.\d+)?\s*(?:billion|trillion)\s+(?:records|events|rows)|"
    r"exabyte-scale customer|"
    r"saved \$\d+)\b",
    re.I,
)

PARTNER_NAMES = (
    "avanade", "slalom", "3cloud", "hitachi solutions", "insight", "accenture",
    "microsoft partner",
)


class LetterError(Exception):
    """Safe-to-show cover letter generation error."""


def load_profile() -> dict:
    try:
        data = jobstore.read_json(PROFILE_FILE, {})
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def pipeline_cfg() -> dict:
    return scanner.load_pipeline_config()


def candidate_name() -> str:
    profile = load_profile()
    name = str(profile.get("name") or profile.get("full_name") or "").strip()
    return name or "Jason Brandolini"


def output_dir() -> Path:
    settings = coverletter.load_settings()
    raw = str(settings.get("output_dir") or "").strip()
    if raw:
        return Path(raw)
    return jobstore.DATA_DIR / "cover_letters"


def letter_filename(company: str, title: str, day: str | None = None) -> str:
    day = day or jobstore.today_str()
    raw = f"{day} Brandolini - {company} - {title}.docx"
    raw = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    if len(raw) > 150:
        raw = raw[:145].rstrip() + ".docx"
        if not raw.lower().endswith(".docx"):
            raw = raw[:146] + ".docx"
    return raw


def is_partner_role(company: str, description: str = "") -> bool:
    blob = f"{company} {description[:500]}".lower()
    cfg = pipeline_cfg()
    names = [n.lower() for n in (cfg.get("consultancy_companies") or PARTNER_NAMES)]
    return any(n and n in blob for n in names)


def posting_asks_for(description: str, tool: str) -> bool:
    return bool(re.search(r"\b" + re.escape(tool) + r"\b", description or "", re.I))


def build_prompt(job: dict, description: str) -> str:
    settings = coverletter.load_settings()
    words = settings.get("words") or "250-350"
    tone = settings.get("tone") or "friendly-professional"
    partner = is_partner_role(job.get("company") or "", description)
    extras = []
    for tool in ("Databricks", "Snowflake", "dbt", "AWS", "GCP", "Airflow", "Kafka"):
        if posting_asks_for(description, tool):
            extras.append(tool)
    extra_line = (
        "The posting asks for: " + ", ".join(extras) +
        ". Mention those only as skills that transfer readily from Azure work, without apologizing or overstating."
        if extras else
        "Do not mention Databricks, Snowflake, dbt, or other non-resume tools unless the posting asks for them."
    )
    role_frame = (
        "This is a consultancy or Microsoft-partner role: emphasize client delivery, Azure platform depth, and the ability to land in a customer environment quickly."
        if partner else
        "This is a direct product or enterprise role: emphasize ownership of data platforms, reliability, and measurable pipeline outcomes."
    )
    desc = (description or "")[:6000]
    return f"""Write a {tone} cover letter of {words} words for this job.

Job title: {job.get("title") or ""}
Company: {job.get("company") or ""}
Location: {job.get("location") or ""}
Fit: {job.get("fit_score") or job.get("fit") or ""}

Posting:
{desc}

Hard rules:
- Sign as {candidate_name()}. Close with a direct ask for a conversation, then "Sincerely," and "{candidate_name()}".
- Skip "I am excited to apply". Open crisply with the role and the Azure data-platform match.
- Claim the full 20+ year Microsoft tenure, with the last 9 years focused on Azure data platforms.
- Use only these verified scale metrics, and split two major accomplishments into two crisp sentences:
  1. {VERIFIED_METRICS[0]}
  2. {VERIFIED_METRICS[1]}
  3. {VERIFIED_METRICS[2]}
- Never invent other scale metrics.
- Translate Microsoft-internal jargon: write Cosmos/SCOPE (Microsoft's internal exabyte-scale analytics platform); write meeting strict GDPR and privacy tagging standards; write telemetry data or streaming data (never stream data); write pipelines powering Xbox leadership reporting.
- Do not use NGP or GDPR onboarding.
- No third-person self-reviews, no consulting boilerplate, no repeated stack lists.
- Prefer clean commas and parentheses over frequent spaced em-dashes.
- Leave certifications out entirely. Never mention DP-900, DP-203, DP-600, or DP-700.
- {extra_line}
- {role_frame}
- Return only the letter body, no markdown headings.
"""


def template_letter(job: dict, description: str) -> str:
    title = job.get("title") or "this role"
    company = job.get("company") or "your team"
    partner = is_partner_role(company, description)
    extras = []
    for tool in ("Databricks", "Snowflake", "dbt"):
        if posting_asks_for(description, tool):
            extras.append(tool)
    extra = ""
    if extras:
        extra = (" The posting also asks for " + ", ".join(extras) +
                 ", and that work transfers readily from the Azure lakehouse and warehouse platforms I already run.")
    frame = (
        f"I am applying for the {title} role at {company}, where client delivery on Azure data platforms is the core of the work."
        if partner else
        f"I am applying for the {title} role at {company}, and the posting matches the Azure data-platform work I have been doing for the last nine years."
    )
    return (
        f"{frame} I spent 20+ years at Microsoft, and the last 9 of those years focused on Azure data platforms.\n\n"
        f"I led work moving over a petabyte of data tenant-to-tenant in Azure using Python and Azure Data Factory for a security compliance initiative. "
        f"I also built over 250 pipelines powering Xbox leadership reporting moving hundreds of thousands of records daily.\n\n"
        f"A third thread is client telemetry ingestion handling nearly 30 million events a day in near real time, with telemetry data shaped for operations and leadership reporting. "
        f"That work used Cosmos/SCOPE (Microsoft's internal exabyte-scale analytics platform) and met strict GDPR and privacy tagging standards.{extra}\n\n"
        f"I would like to talk through how that background fits the {title} opening at {company}.\n\n"
        f"Sincerely,\n{candidate_name()}\n"
    )


def sanitize_letter(text: str, job: dict | None = None, description: str = "") -> str:
    s = str(text or "").replace("\r\n", "\n").strip()
    s = EXCITED_RE.sub("", s)
    s = CERT_RE.sub("", s)
    s = re.sub(r"\bNGP\b", "privacy tagging", s)
    s = re.sub(r"\bGDPR onboarding\b", "strict GDPR and privacy tagging standards", s, flags=re.I)
    s = re.sub(r"\bstream data\b", "streaming data", s, flags=re.I)
    s = re.sub(r"(?<!\()Cosmos/SCOPE(?!\s*\()",
               "Cosmos/SCOPE (Microsoft's internal exabyte-scale analytics platform)", s)
    s = EMDASH_RE.sub(", ", s)
    s = THIRD_PERSON_RE.sub(candidate_name(), s)
    s = CONSULTING_RE.sub("", s)
    s = INVENTED_SCALE_RE.sub("", s)
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    s = re.sub(r" {2,}", " ", s)
    name = candidate_name()
    if "Sincerely" not in s:
        s = s.rstrip() + f"\n\nSincerely,\n{name}\n"
    elif name not in s.split("Sincerely")[-1]:
        s = s.rstrip() + f"\n{name}\n"
    if "20+" not in s and "20 +" not in s:
        s = ("I spent 20+ years at Microsoft, with the last 9 years focused on Azure data platforms. " + s)
    return s.strip() + "\n"


def validate_letter(text: str) -> list[str]:
    issues = []
    s = text or ""
    low = s.lower()
    if re.search(r"i am excited to apply", low):
        issues.append("excited opening")
    if CERT_RE.search(s):
        issues.append("certification mentioned")
    if re.search(r"\bNGP\b", s) or re.search(r"GDPR onboarding", s, re.I):
        issues.append("internal jargon")
    if re.search(r"\bstream data\b", s, re.I):
        issues.append("stream data")
    if "20+" not in s and "20 +" not in s:
        issues.append("missing 20+ year tenure")
    if "Sincerely" not in s:
        issues.append("missing close")
    if candidate_name() not in s:
        issues.append("missing signature name")
    metric_hits = sum(1 for m in (
        "petabyte",
        "250 pipelines",
        "30 million",
    ) if m in low)
    if metric_hits < 2:
        issues.append("needs two verified accomplishments")
    if THIRD_PERSON_RE.search(s):
        issues.append("third-person self-review")
    return issues


# ---------------------------------------------------------------- models

def _http_json(url: str, payload: dict, headers: dict | None = None, timeout: int = 180):
    body = json.dumps(payload).encode("utf-8")
    hdrs = {"Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=body, method="POST", headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ollama_models(base_url: str | None = None) -> list[str]:
    cfg = pipeline_cfg()
    base = (base_url or cfg.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/")
    try:
        with urllib.request.urlopen(base + "/api/tags", timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return []
    names = []
    for m in data.get("models") or []:
        name = m.get("name") or m.get("model")
        if name:
            names.append(name)
    return names


def pick_ollama_model(requested: str | None = None, installed: list[str] | None = None) -> str | None:
    cfg = pipeline_cfg()
    installed = installed if installed is not None else ollama_models()
    if not installed:
        return None
    wanted = [requested, cfg.get("ollama_model")] + list(cfg.get("ollama_fallback_models") or [])
    for name in wanted:
        if not name:
            continue
        if name in installed:
            return name
        for have in installed:
            if have.startswith(name) or name in have:
                return have
    return installed[0]


def call_ollama(prompt: str, model: str, base_url: str | None = None, timeout: int = 180) -> str:
    cfg = pipeline_cfg()
    base = (base_url or cfg.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/")
    data = _http_json(base + "/api/chat", {
        "model": model,
        "stream": False,
        "messages": [
            {"role": "system", "content": "You write concise, specific cover letters. Follow every rule."},
            {"role": "user", "content": prompt},
        ],
    }, timeout=timeout)
    msg = ((data.get("message") or {}).get("content")
           or data.get("response")
           or "")
    if not str(msg).strip():
        raise LetterError("Ollama returned an empty letter")
    return str(msg).strip()


def call_openai(prompt: str) -> str:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise LetterError("no OpenAI key")
    data = _http_json("https://api.openai.com/v1/chat/completions", {
        "model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
        "messages": [{"role": "user", "content": prompt}],
    }, headers={"Authorization": "Bearer " + key}, timeout=90)
    return str(data["choices"][0]["message"]["content"]).strip()


def call_anthropic(prompt: str) -> str:
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        raise LetterError("no Anthropic key")
    data = _http_json("https://api.anthropic.com/v1/messages", {
        "model": os.environ.get("ANTHROPIC_MODEL", "claude-3-5-sonnet-latest"),
        "max_tokens": 800,
        "messages": [{"role": "user", "content": prompt}],
    }, headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=90)
    parts = data.get("content") or []
    return "".join(p.get("text") or "" for p in parts if isinstance(p, dict)).strip()


def call_gemini(prompt: str) -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise LetterError("no Gemini key")
    model = os.environ.get("GEMINI_MODEL", "gemini-1.5-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    data = _http_json(url, {"contents": [{"parts": [{"text": prompt}]}]}, timeout=90)
    cands = data.get("candidates") or []
    parts = (((cands[0] or {}).get("content") or {}).get("parts") or []) if cands else []
    return "".join(p.get("text") or "" for p in parts if isinstance(p, dict)).strip()


def generate_letter_text(job: dict, description: str, ollama_model: str | None = None,
                         allow_cloud: bool = True) -> tuple[str, str]:
    """Return (letter text, engine name)."""
    prompt = build_prompt(job, description)
    installed = ollama_models()
    model = pick_ollama_model(ollama_model, installed)
    errors = []
    if model:
        try:
            text = call_ollama(prompt, model)
            return sanitize_letter(text, job, description), f"ollama:{model}"
        except Exception as e:
            errors.append(f"ollama: {e.__class__.__name__}")
    if allow_cloud:
        for name, fn in (("openai", call_openai), ("anthropic", call_anthropic), ("gemini", call_gemini)):
            try:
                text = fn(prompt)
                if text:
                    return sanitize_letter(text, job, description), name
            except Exception as e:
                errors.append(f"{name}: {e.__class__.__name__}")
    text = template_letter(job, description)
    return sanitize_letter(text, job, description), "template"


# ---------------------------------------------------------------- docx

def _docx_bytes(paragraphs: list[str]) -> bytes:
    def p_xml(text: str) -> str:
        return (
            "<w:p><w:pPr><w:spacing w:after=\"160\"/></w:pPr>"
            "<w:r><w:rPr><w:rFonts w:ascii=\"Calibri\" w:hAnsi=\"Calibri\"/>"
            "<w:sz w:val=\"22\"/></w:rPr>"
            f"<w:t xml:space=\"preserve\">{escape(text)}</w:t></w:r></w:p>"
        )

    body = "".join(p_xml(p) if p else "<w:p/>" for p in paragraphs)
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}<w:sectPr/></w:body></w:document>"
    )
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""
    rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", document)
    return buf.getvalue()


def write_docx(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    paragraphs = [ln.strip() for ln in text.replace("\r\n", "\n").split("\n")]
    path.write_bytes(_docx_bytes(paragraphs))
    return path


def read_description(job: dict) -> str:
    p = jobstore.DESCRIPTIONS_DIR / f"{job.get('id')}.txt"
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return str(job.get("description") or "")


def notify_tracker(job_id: str, path: Path) -> bool:
    cfg = jobstore.load_config()
    host = cfg.get("host") or "127.0.0.1"
    start = int(cfg.get("port") or 8765)
    payload = json.dumps({"job_id": job_id, "path": str(path)}).encode("utf-8")
    for port in range(start, start + 11):
        url = f"http://{host}:{port}/api/cover_letter/done"
        req = urllib.request.Request(url, data=payload, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            continue
    return False


def tracker_running() -> bool:
    cfg = jobstore.load_config()
    host = cfg.get("host") or "127.0.0.1"
    start = int(cfg.get("port") or 8765)
    for port in range(start, start + 11):
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=1) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if data.get("app") == "job-tracker":
                    return True
        except Exception:
            continue
    return False


def generate_for_job(job_id: str, ollama_model: str | None = None, dry_run: bool = False) -> dict:
    job = jobstore.find_job(job_id)
    if job is None:
        raise LetterError("unknown job_id")
    description = read_description(job)
    text, engine = generate_letter_text(job, description, ollama_model=ollama_model)
    issues = validate_letter(text)
    if issues:
        text = sanitize_letter(template_letter(job, description), job, description)
        engine = engine + "+sanitized-template"
    out = output_dir()
    filename = letter_filename(job.get("company") or "Company", job.get("title") or "Role")
    path = out / filename
    result = {
        "job_id": job_id,
        "title": job.get("title"),
        "company": job.get("company"),
        "engine": engine,
        "path": str(path),
        "issues": issues,
    }
    if dry_run:
        result["dry_run"] = True
        result["preview"] = text
        return result
    write_docx(path, text)
    notified = False
    if tracker_running():
        notified = notify_tracker(job_id, path)
    if not notified:
        jobstore.set_cl(job_id, cl_status="ready", cl_ready_at=jobstore.now_iso(), cl_path=str(path),
                        cl_requested_at=jobstore.now_iso())
    result["notified"] = notified
    return result


def jobs_needing_letters(min_fit: int = 85, max_letters: int = 6, job_id: str | None = None,
                         new_ids: list[str] | None = None) -> list[dict]:
    jobs = jobstore.load_jobs().get("jobs", [])
    state = jobstore.load_state().get("marks", {})
    by_id = {j.get("id"): j for j in jobs}
    chosen = []
    if job_id:
        job = by_id.get(job_id)
        return [job] if job else []

    pending = []
    for job in jobs:
        mark = state.get(job.get("id")) or {}
        if mark.get("ignored") or mark.get("rejected") or mark.get("applied"):
            continue
        if mark.get("cl_status") == "pending":
            pending.append(job)
    pending.sort(key=lambda j: -(j.get("fit_score") or j.get("fit") or 0))

    fresh = []
    for jid in new_ids or []:
        job = by_id.get(jid)
        if not job:
            continue
        mark = state.get(jid) or {}
        if mark.get("cl_status") == "ready":
            continue
        fit = job.get("fit_score") if job.get("fit_score") is not None else job.get("fit")
        try:
            fit_n = float(fit)
        except (TypeError, ValueError):
            continue
        if fit_n >= min_fit:
            fresh.append(job)
    fresh.sort(key=lambda j: -(j.get("fit_score") or j.get("fit") or 0))

    seen = set()
    for job in pending + fresh:
        if job["id"] in seen:
            continue
        seen.add(job["id"])
        chosen.append(job)
        if len(chosen) >= max_letters:
            break
    return chosen
