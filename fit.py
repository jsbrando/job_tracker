"""Fit % score for the local job tracker.

Fit is a score out of 100 made of five parts (weights are in config.json under "fit"):
  Skills    - how well your own skill ratings cover what the job asks for
  Role      - how close the job title is to the roles you want
  Location  - remote, or the drive time from home for hybrid / on-site
  Pay       - the top of the posted pay range against your floor
  Job type  - full time, contract-to-hire, or contract length

Generic weights and tiers live in config.json ("fit"). The skill catalog is config/skills.json.
Your personal values (skill ratings, home address and coordinates, pay floor) live in
config/profile.json, which is not committed to Git.

Usage:
  python fit.py --rescore            recompute Fit for every job in data/jobs.json
  python fit.py --explain JOB_ID     print one job's breakdown
  python fit.py --geocode-home       look up your home coordinates (once; saved in profile.json)

Job descriptions are read from data/descriptions/<job_id>.txt (add_jobs.py writes them there).
Python standard library only.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import jobstore

CONFIG_DIR = jobstore.BASE_DIR / "config"
PROFILE_FILE = CONFIG_DIR / "profile.json"
SKILLS_FILE = CONFIG_DIR / "skills.json"
DESC_DIR = jobstore.DATA_DIR / "descriptions"
GEO_CACHE_FILE = jobstore.DATA_DIR / "geo_cache.json"

FIT_VERSION = 3   # 3: transferable skills keep your own rating plus a modest bonus; unrated tools (dbt, Kubernetes...) count as gaps

# Non-Azure / cross-cloud tools treated as transferable equivalents of an Azure skill Jason is rated on.
# The skill keeps your own rating for it, plus a modest bonus when the counterpart is rated higher
# (see TRANSFER_BONUS_* below). It never takes the counterpart's rating.
TRANSFERABLE_SKILLS = {
    "aws": "azure",          # AWS -> Azure platform
    "gcp": "azure",          # GCP / BigQuery -> Azure platform
    "snowflake": "synapse",  # Snowflake -> Azure Synapse
    "databricks": "fabric",  # Databricks -> Microsoft Fabric (lakehouse platform)
    "spark": "databricks",   # Spark / PySpark -> Databricks (Spark on Azure Databricks / Synapse)
}
# Tools that share a catalog skill with their Azure counterpart, but only count as that counterpart
# when the tool itself is named: Airflow is one alias of "Data orchestration", Terraform one of
# "Infrastructure as code". (id, label, aliases, counterpart id, catalog skill it is detected under)
# Airflow is an exception: when a job names Airflow and no other orchestration tool, the skill is scored
# as unrated (absent), because you haven't used Airflow.
CONDITIONAL_TRANSFERABLE_SKILLS = [
    ("airflow", "Airflow", ["Airflow", "Apache Airflow", "Cloud Composer", "MWAA"], "adf", "orchestration"),
    ("terraform", "Terraform", ["Terraform"], "iac", "iac"),   # IaC already scores Terraform like Bicep
]
# Tools that aren't in config/skills.json: added here so they count toward the skills score,
# scored like their counterpart (own rating plus the modest transferable bonus). (skills.json is left unchanged.)
EXTRA_TRANSFERABLE_SKILLS = [
    # (id, label, aliases, counterpart id)
    ("redshift", "Amazon Redshift", ["Redshift", "Amazon Redshift", "AWS Redshift"], "synapse"),
    ("dbt", "dbt", ["dbt", "dbt Core", "dbt Cloud", "data build tool"], "etl"),
]

# Titles that are strong role matches (full role points), checked before the rules in config.json
# (whose first rule would otherwise score "Staff ..." titles as 5).
STRONG_ROLE_TITLES = [
    (r"\b(lead|staff)\s+data\s+engineer(ing)?\b", "lead / staff data engineer"),
    (r"\bcloud\s+data\s+architect\b", "cloud data architect"),
    (r"\bdatabricks\s+(data\s+)?engineer\b", "Databricks engineer"),
    (r"\bplatform\s+engineer(ing)?\b", "platform engineer"),
    (r"\bdata\s+reliability\s+engineer\b", "data reliability engineer"),
    (r"\b(observability|telemetry)\s+engineer\b", "observability / telemetry engineer"),
]

# Transferable bonus: a skill rated by you gets TRANSFER_BONUS_SHARE of the gap to its counterpart's rating,
# at most TRANSFER_BONUS_MAX points, and never less than your own rating. Skills you haven't rated
# (origin "level:...", e.g. dbt) and skills you rated 0 (e.g. gcp) get no bonus, so they stay gaps.
TRANSFER_BONUS_SHARE = 0.25
TRANSFER_BONUS_MAX = 1.0

# Tools that aren't in config/skills.json and that you haven't rated: added here so a job asking for them
# counts them as gaps (unrated = absent = 0) instead of ignoring them. (skills.json is left unchanged.)
EXTRA_UNRATED_SKILLS = [
    # (id, label, aliases)
    ("kubernetes", "Kubernetes", ["Kubernetes", "K8s"]),
    ("golang", "Golang", ["Golang"]),
    ("prometheus", "Prometheus", ["Prometheus"]),
]


# ------------------------------------------------------------------ settings

def _norm_key(s) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def _clean_keys(d: dict | None) -> dict:
    return {k: v for k, v in (d or {}).items() if not str(k).startswith("_")}


def _compile_alias(alias: str):
    cs = alias.startswith("cs:")
    word = alias[3:] if cs else alias
    word = word.strip()
    if not word:
        return None
    body = re.escape(word)
    if word[-1].isalpha():
        body += r"(?:s|es)?"
    return re.compile(r"(?<![A-Za-z0-9])" + body + r"(?![A-Za-z0-9])", 0 if cs else re.IGNORECASE)


class Skill:
    def __init__(self, sid, label, aliases, variants=None):
        self.id = sid
        self.label = label
        self.patterns = [p for p in (_compile_alias(a) for a in aliases) if p]
        self.variants = {
            name: [p for p in (_compile_alias(a) for a in als) if p]
            for name, als in (variants or {}).items()
        }

    def matches(self, text: str) -> bool:
        return any(p.search(text) for p in self.patterns)

    def variant_matches(self, text: str) -> list:
        return [n for n, pats in self.variants.items() if any(p.search(text) for p in pats)]


class Settings:
    """Everything fit scoring needs: config, skill catalog and your profile."""

    def __init__(self):
        cfg = jobstore.read_json(jobstore.CONFIG_FILE, {}) or {}
        self.cfg = cfg.get("fit")
        if not isinstance(self.cfg, dict):
            raise RuntimeError("config.json has no 'fit' block")
        self.profile = jobstore.read_json(PROFILE_FILE, {}) or {}
        catalog = (jobstore.read_json(SKILLS_FILE, {}) or {}).get("skills", [])

        self.explicit = _clean_keys(self.profile.get("skill_ratings"))
        self.derived = _clean_keys(self.profile.get("derived_ratings"))
        self.levels = _clean_keys(self.profile.get("unrated_skill_levels"))
        extra_aliases = _clean_keys(self.profile.get("skill_aliases"))

        by_key = {}
        self.skills: list[Skill] = []
        for c in catalog:
            als = list(c.get("aliases", []))
            for k, v in extra_aliases.items():
                if _norm_key(k) in (_norm_key(c["id"]), _norm_key(c.get("label"))):
                    als += list(v)
            sk = Skill(c["id"], c.get("label") or c["id"], als, c.get("variants"))
            self.skills.append(sk)
            by_key[_norm_key(c["id"])] = sk
            by_key[_norm_key(c.get("label"))] = sk
        # Skills you rated that aren't in the catalog: the name you used is the match word.
        for source in (self.explicit, self.derived, self.levels):
            for key in source:
                sk = by_key.get(_norm_key(key))
                if sk is None:
                    name = str(key).replace("_", " ").strip()
                    als = [name] + list(extra_aliases.get(key, []))
                    sk = Skill(str(key), name, als)
                    self.skills.append(sk)
                    by_key[_norm_key(key)] = sk
        self.by_key = by_key
        # Extra transferable skills (dbt, Redshift) unless the catalog or profile already defines them.
        self.transfer_to: dict[str, str] = dict(TRANSFERABLE_SKILLS)
        for sid, label, als, counterpart in EXTRA_TRANSFERABLE_SKILLS:
            if _norm_key(sid) in by_key or _norm_key(label) in by_key:
                sk = by_key.get(_norm_key(sid)) or by_key.get(_norm_key(label))
            else:
                sk = Skill(sid, label, als)
                self.skills.append(sk)
                by_key[_norm_key(sid)] = sk
                by_key[_norm_key(label)] = sk
            self.transfer_to[sk.id] = counterpart
        # Unrated tools (Kubernetes, Golang, Prometheus) unless the catalog or profile already defines them.
        for sid, label, als in EXTRA_UNRATED_SKILLS:
            if _norm_key(sid) not in by_key and _norm_key(label) not in by_key:
                sk = Skill(sid, label, als)
                self.skills.append(sk)
                by_key[_norm_key(sid)] = sk
                by_key[_norm_key(label)] = sk
        self.by_id = {sk.id: sk for sk in self.skills}
        self.conditional = [
            (Skill(sid, label, als), counterpart, under)
            for sid, label, als, counterpart, under in CONDITIONAL_TRANSFERABLE_SKILLS
        ]

    @staticmethod
    def _with_transfer_bonus(rating: float, origin: str, cp_rating: float) -> float:
        """Your own rating plus a modest bonus for a stronger counterpart; never below your own rating.
        Unrated skills get no bonus."""
        if origin.startswith("level:") or rating <= 0 or cp_rating <= rating:
            return rating
        return round(rating + min(TRANSFER_BONUS_MAX, TRANSFER_BONUS_SHARE * (cp_rating - rating)), 2)

    def skill_rating(self, sk: Skill, variant: str | None, text: str = ""):
        """Return (rating, origin). Transferable non-Azure skills keep your own rating for them, plus a
        modest bonus when their Azure counterpart is rated higher. Unrated skills get no bonus."""
        rating, origin = self.rating(sk, variant)
        cp_id = self.transfer_to.get(sk.id)
        cp = self.by_id.get(cp_id) if cp_id else None
        if cp is not None and cp is not sk:
            cp_rating, _ = self.rating(cp, None)
            new = self._with_transfer_bonus(rating, origin, cp_rating)
            if new > rating:
                return new, f"transferable bonus (as {cp.label})"
        for tool, cp_id, under in self.conditional:
            if under != sk.id or not text or not tool.matches(text):
                continue
            if tool.id == "airflow":
                if not self._other_alias_matches(sk, tool, text):
                    absent = float(self.cfg["skills"]["unrated_level_ratings"].get("absent", 0))
                    return absent, "level:absent"
                continue   # other orchestration tools are named too: keep your own orchestration rating
            cp = self.by_id.get(cp_id)
            if cp is not None:
                cp_rating, _ = self.rating(cp, None)
                new = self._with_transfer_bonus(rating, origin, cp_rating)
                if new > rating:
                    return new, f"transferable bonus ({tool.label} as {cp.label})"
        return rating, origin

    @staticmethod
    def _other_alias_matches(sk: Skill, tool: Skill, text: str) -> bool:
        """True if the catalog skill matches the text through an alias other than the tool's own names."""
        tool_words = {p.pattern for p in tool.patterns}
        return any(p.search(text) for p in sk.patterns if p.pattern not in tool_words)

    def _lookup(self, source: dict, sk: Skill):
        for key, val in source.items():
            if _norm_key(key) in (_norm_key(sk.id), _norm_key(sk.label)):
                return val
        return None

    def rating(self, sk: Skill, variant: str | None):
        """Return (rating, origin) for a skill."""
        for origin, source in (("rated", self.explicit), ("estimated", self.derived)):
            val = self._lookup(source, sk)
            if val is None:
                continue
            if isinstance(val, dict):
                val = val.get(variant) if variant in val else val.get("default")
                if val is None:
                    continue
            return float(val), origin
        level = self._lookup(self.levels, sk)
        ratings = self.cfg["skills"]["unrated_level_ratings"]
        return float(ratings.get(str(level or "absent"), ratings.get("absent", 0))), "level:" + str(level or "absent")


# ------------------------------------------------------------------ description sections

_META_RE = re.compile(r"^(JOB_ID|COMPANY|TITLE|URL|SOURCE|POSTING_TITLE)\s*:", re.I)

_PREFERRED = re.compile(
    r"^(?:additional[ /]+)?(?:preferred|nice[- ]to[- ]have|good to have|bonus|ways to stand out|desired|"
    r"additional (?:experience|qualifications|skills)|a plus|extra credit)\b|\bpreferred\b|\bnice[- ]to[- ]have\b|"
    r"\bgood to have\b|\bexperience desired\b|\bstand out\b")
_REQUIRED = re.compile(
    r"^(?:required|requirements?|qualifications?|basic qualifications|minimum|must[- ]haves?|what we need|"
    r"what we(?:'|’)?re looking for|what we look for|what you(?:'|’)?ll need|what you need|what you bring|what you have|"
    r"who you are|you must|for this position|successful candidates|skills(?: and| &)? (?:experience|qualifications)|"
    r"technical skills|key skills|eligibility|experience(?: and| &)? qualifications|knowledge, skills|"
    r"other requirements|who is .*looking for|looking for)\b|\brequired\b|\bminimum qualifications\b|\bmust have\b")
# A section heading that names the job's duties ("What You'll Do", "What You Will Do"). Some scrapes keep a
# literal backslash before the apostrophe ("What You\'ll Do"). Recognising these headings also ends a
# boilerplate section such as "About <company>" that comes before them.
_OTHER_HEAD = re.compile(
    r"^(?:about (?:the )?(?:role|position|job|opportunity|team)|abou the role|overview|brief job overview|"
    r"role (?:description|summary|overview)|job (?:summary|description|overview)|position summary|"
    r"(?:key |primary )?responsibilities|what you(?:\\'|['’])?(?:ll| will) (?:be )?do(?:ing)?|in this role|the impact you will have|"
    r"the impact you(?:'|’)ll have|how will you create impact)\b")
_EXCLUDE = re.compile(
    r"^(?:benefits?|perks|what we offer|why (?:join|us|work)|why [a-z0-9&.' ]{1,20}[?:]?$|about [a-z0-9&.' ]+$|"
    r"who (?:is|we are)\b|company overview|equal (?:opportunity|employment)|eeo|compensation|pay\b|salary|"
    r"zone \d|local pay|interview process|how to apply|next steps|compliance|our commitment|conditions of engagement|"
    r"engagement details|physical demands|reasonable accommodation|disability|privacy|original posting|bonus eligible|"
    r"anticipated salary|work arrangement|e-verify|#)")


_BULLET = re.compile(r"^\s*[-\u2022\u00b7*\u25aa\u25cf]\s+")
# Header words glued onto the end of the previous sentence by the page scrape ("...of data.WHAT YOU BRING").
_GLUED_HEADER = re.compile(
    r"(?<=[a-z.)])(?=(?:WHAT YOU|WHAT WE|WHAT'S|ABOUT THE|WHO YOU|REQUIRED|PREFERRED|QUALIFICATIONS|REQUIREMENTS|"
    r"RESPONSIBILITIES|BENEFITS|WHY JOIN|EEO)\b)")
_LINE_PREFERRED = re.compile(r"^\s*[-\u2022\u00b7*]?\s*(?:preferred|nice to have|bonus)\s*:|,\s*preferred\.?\s*$", re.I)


def _header_text(line: str) -> str | None:
    """The lowercased header if this line looks like a section header, else None."""
    if _BULLET.match(line):
        return None
    s = line.strip().strip("*#_ \t").strip()
    if not s or len(s) > 80 or len(s.split()) > 10:
        return None
    if s[-1] in ".;,":
        return None
    if ":" in s[:-1] and not s.endswith(":"):
        if len(s.split(":", 1)[0].split()) > 4:
            return None
    return s.lower().replace("\u2019", "'")


def split_sections(text: str) -> list[tuple[str, str]]:
    """Group a posting's text by kind: required | preferred | other. Boilerplate (benefits, EEO, company blurbs) is dropped.

    Text under a "Required" / "Qualifications" style header is required; under a "Preferred" / "Nice to have"
    header it is preferred; everything else (responsibilities, overview) is "other". A single bullet marked
    "Preferred:" or ending in ", preferred" counts as preferred wherever it sits.
    """
    text = re.sub(r"(?m)^[ \t]*([-\u2022\u00b7*])[ \t]*\n+[ \t]*(?=\S)", r"\1 ", text)   # bullet mark alone on a line
    text = _GLUED_HEADER.sub("\n", text)
    kind = "other"
    bullets = 0
    acc = {"required": [], "preferred": [], "other": []}
    for raw in text.splitlines():
        if _META_RE.match(raw.strip()):
            continue
        h = _header_text(raw)
        if h is not None:
            h_clean = re.sub(r"^[\W_]+", "", h)
            new = None
            if _PREFERRED.search(h_clean):
                new = "preferred"
            elif _REQUIRED.search(h_clean):
                new = "required"
            elif _OTHER_HEAD.search(h_clean):
                new = "other"
            elif _EXCLUDE.search(h_clean):
                new = "exclude"
            if new is not None:
                kind = new
                bullets = 0
                continue
        if kind == "exclude":
            continue
        if _BULLET.match(raw):
            bullets += 1
        elif kind in ("required", "preferred") and bullets >= 2 and len(raw.strip()) > 150:
            # A long paragraph after a bullet list is company text, pay or an EEO notice, not a requirement.
            kind = "exclude"
            continue
        acc["preferred" if _LINE_PREFERRED.search(raw) else kind].append(raw)
    return [(k, "\n".join(v)) for k, v in acc.items() if v]


# ------------------------------------------------------------------ skills part

def score_skills(settings: Settings, text: str | None):
    cfg = settings.cfg["skills"]
    max_pts = settings.cfg["weights"]["skills"]
    if not text or not text.strip():
        return {"points": round(max_pts * cfg["no_data_credit"], 1), "max": max_pts, "estimated": True,
                "detail": "no job description on file, used a neutral score"}, 0.0, [], ["no description: skills part is neutral"]
    sections = split_sections(text)
    full = cfg["full_credit_rating"]
    sum_w = sum_wc = 0.0
    matched, missing = [], []
    for sk in settings.skills:
        weight = 0.0
        for kind, body in sections:
            if sk.matches(body) or sk.variant_matches(body):
                weight = max(weight, cfg["required_weight"] if kind == "required" else cfg["other_weight"])
        if not weight:
            continue
        all_text = "\n".join(b for _, b in sections)
        variant = None
        if sk.variants and not sk.matches(all_text):
            hits = sk.variant_matches(all_text)
            variant = hits[0] if hits else None
        rating, origin = settings.skill_rating(sk, variant, all_text)
        credit = min(1.0, rating / full)
        sum_w += weight
        sum_wc += weight * credit
        matched.append({"skill": sk.label, "weight": weight, "rating": rating, "origin": origin,
                        **({"variant": variant} if variant else {})})
        if weight >= cfg["required_weight"] and rating < cfg["missing_below_rating"]:
            missing.append(sk.label)
    if sum_w == 0:
        return {"points": round(max_pts * cfg["no_data_credit"], 1), "max": max_pts, "estimated": True,
                "detail": "no known skills found in the description, used a neutral score"}, 0.0, [], \
               ["no known skills found in description"]
    pts = max_pts * sum_wc / sum_w
    penalty = min(cfg["missing_penalty_cap"], cfg["missing_penalty_each"] * len(missing))
    detail = f"{len(matched)} skills matched, {sum_wc / sum_w:.0%} covered"
    part = {"points": round(pts, 1), "max": max_pts, "detail": detail}
    notes = []
    if missing:
        notes.append("missing: " + ", ".join(missing))
    matched.sort(key=lambda m: (-m["weight"], m["rating"]))
    return part, round(penalty, 1), matched, notes


# ------------------------------------------------------------------ role part

def score_role(settings: Settings, job: dict):
    rc = settings.cfg["role"]
    max_pts = settings.cfg["weights"]["role"]
    title = str(job.get("title") or "")
    for pattern, label in STRONG_ROLE_TITLES:
        if re.search(pattern, title, re.I):
            return {"points": max_pts, "max": max_pts, "detail": label}, None
    for rule in rc["rules"]:
        hay = " ".join(str(job.get(f) or "") for f in rule.get("fields", ["title"]))
        if re.search(rule["pattern"], hay, re.I):
            return {"points": min(rule["points"], max_pts), "max": max_pts, "detail": rule["label"]}, None
    return {"points": min(rc["default_points"], max_pts), "max": max_pts, "estimated": True,
            "detail": rc["default_label"]}, "role unclear"


# ------------------------------------------------------------------ location part

def _haversine_miles(a, b):
    r = 3958.8
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    d = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(d))


class Geo:
    """Geocoding (Nominatim) and drive times (OSRM), cached in data/geo_cache.json."""

    def __init__(self, settings: Settings):
        self.s = settings
        self.lc = settings.cfg["location"]
        self.cache = jobstore.read_json(GEO_CACHE_FILE, {}) or {}
        self.cache.setdefault("geocode", {})
        self.cache.setdefault("drive", {})
        self.dirty = False
        self._last_call = 0.0

    def save(self):
        if self.dirty:
            jobstore.atomic_write_json(GEO_CACHE_FILE, self.cache)
            self.dirty = False

    def _get_json(self, url: str, throttle: bool):
        if throttle:
            wait = self.lc.get("geocode_delay_seconds", 1.1) - (time.time() - self._last_call)
            if wait > 0:
                time.sleep(wait)
        req = urllib.request.Request(url, headers={"User-Agent": self.lc["user_agent"], "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        finally:
            self._last_call = time.time()

    def geocode(self, query: str, near=None):
        """Return (lat, lon) or None. With several matches, pick the one closest to `near`."""
        key = re.sub(r"\s+", " ", query.strip().lower()) + ("|near" if near else "")
        if key in self.cache["geocode"]:
            v = self.cache["geocode"][key]
            return tuple(v) if v else None
        url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
            {"q": query, "format": "jsonv2", "limit": 5, "countrycodes": "us"})
        try:
            res = self._get_json(url, throttle=True)
        except (urllib.error.URLError, OSError, ValueError, TimeoutError):
            return None   # network problem: don't cache, try again next run
        pts = [(float(r["lat"]), float(r["lon"])) for r in res if "lat" in r and "lon" in r]
        if not pts:
            self.cache["geocode"][key] = None
        else:
            if near:
                pts.sort(key=lambda p: _haversine_miles(near, p))
            self.cache["geocode"][key] = list(pts[0])
        self.dirty = True
        v = self.cache["geocode"][key]
        return tuple(v) if v else None

    def drive_minutes(self, home, dest):
        """Return (minutes, method). method is 'osrm' or 'estimate'."""
        key = f"{home[0]:.4f},{home[1]:.4f}|{dest[0]:.4f},{dest[1]:.4f}"
        if key in self.cache["drive"]:
            v = self.cache["drive"][key]
            return v["minutes"], v["method"]
        url = ("https://router.project-osrm.org/route/v1/driving/"
               f"{home[1]:.5f},{home[0]:.5f};{dest[1]:.5f},{dest[0]:.5f}?overview=false")
        try:
            res = self._get_json(url, throttle=True)
            minutes = round(res["routes"][0]["duration"] / 60.0, 1)
            method = "osrm"
        except (urllib.error.URLError, OSError, ValueError, TimeoutError, KeyError, IndexError):
            miles = _haversine_miles(home, dest) * self.lc["fallback_road_factor"]
            minutes = round(miles / self.lc["fallback_mph"] * 60.0, 1)
            method = "estimate"
        self.cache["drive"][key] = {"minutes": minutes, "method": method}
        self.dirty = True
        return minutes, method


def home_coords(settings: Settings, geo: Geo | None):
    """Your home coordinates from profile.json. Looks them up once if only the address is there."""
    home = settings.profile.get("home") or {}
    if home.get("lat") is not None and home.get("lon") is not None:
        return (float(home["lat"]), float(home["lon"]))
    addr = (home.get("address") or "").strip()
    if not addr or geo is None:
        return None
    parts = [p.strip() for p in addr.split(",")]
    for i in range(len(parts)):
        q = ", ".join(parts[i:])
        pt = geo.geocode(q)
        if pt:
            home["lat"], home["lon"] = round(pt[0], 5), round(pt[1], 5)
            home["precision"] = "address" if i == 0 else "area"
            settings.profile["home"] = home
            jobstore.atomic_write_json(PROFILE_FILE, settings.profile)
            return pt
    return None


def _home_state(settings: Settings):
    m = re.search(r",\s*([A-Z]{2})\b", (settings.profile.get("home") or {}).get("address") or "")
    return m.group(1) if m else None


def work_arrangement(settings: Settings, job: dict, text: str | None):
    """Return 'remote' | 'hybrid' | 'onsite' | None. Looks at the location field first, then the description."""
    pats = settings.cfg["location"]["patterns"]
    loc = job.get("location") or ""
    if loc:
        if re.search(pats["hybrid"], loc, re.I):
            return "hybrid"
        if re.search(pats["onsite"], loc, re.I):
            return "onsite"
        if re.search(pats["remote"], loc, re.I):
            return "remote"
    body = "\n".join(b for _, b in split_sections(text)) if text else ""
    if body:
        if re.search(pats["description_hybrid"], body, re.I):
            return "hybrid"
        if re.search(pats["onsite"], body, re.I):
            return "onsite"
        if re.search(pats["description_remote"], body, re.I):
            return "remote"
    return None


def _place_query(location: str) -> str:
    q = re.sub(r"\([^)]*\)", " ", location or "")
    q = re.sub(r"\b(remote|hybrid|on-?site)\b", " ", q, flags=re.I)
    q = re.sub(r"\b(in|from)\b", " ", q, flags=re.I)
    return re.sub(r"\s+", " ", q).strip(" ,-–")


def score_location(settings: Settings, job: dict, text: str | None, geo: Geo | None):
    lc = settings.cfg["location"]
    max_pts = settings.cfg["weights"]["location"]
    arr = work_arrangement(settings, job, text)
    notes, flags = [], []
    if arr == "remote":
        detail = "remote"
        pts = lc["remote_points"]
        m = re.search(r"must reside in (?:one of the following states:?\s*)?((?:[A-Z]{2}\b[,\s]*(?:or\s+)?)+)", text or "")
        if m:
            states = re.findall(r"\b[A-Z]{2}\b", m.group(1))
            hs = _home_state(settings)
            if states and hs and hs not in states:
                notes.append("remote but limited to residents of " + ", ".join(states) + f" ({hs} not listed)")
                flags.append("remote limited to other states")
        return {"points": min(pts, max_pts), "max": max_pts, "detail": detail}, notes, flags, arr, None
    if arr is None:
        return ({"points": lc["unknown_points"], "max": max_pts, "estimated": True,
                 "detail": "remote status unknown"}, ["remote status unknown"], ["remote unknown"], None, None)
    tiers = lc["hybrid_tiers"] if arr == "hybrid" else lc["onsite_tiers"]
    place = _place_query(job.get("location"))
    minutes = method = None
    home = home_coords(settings, geo) if geo else None
    if place and home and geo:
        dest = geo.geocode(place, near=home)
        if dest:
            minutes, method = geo.drive_minutes(home, dest)
    if minutes is None:
        why = "no city listed" if not place else ("home location not set" if not home else "could not look up the city")
        return ({"points": lc["unknown_points"], "max": max_pts, "estimated": True,
                 "detail": f"{arr}, drive time unknown ({why})"},
                [f"{arr}, drive time unknown ({why})"], ["drive time unknown"], arr, None)
    pts = lc["beyond_points"]
    for t in tiers:
        if minutes <= t["max_minutes"]:
            pts = t["points"]
            break
    label = f"{arr} ~{round(minutes)} min" + (" (est.)" if method == "estimate" else "")
    part = {"points": min(pts, max_pts), "max": max_pts, "detail": label}
    if method == "estimate":
        part["estimated"] = True
    return part, [label], flags, arr, round(minutes)


# ------------------------------------------------------------------ pay part

def _money_numbers(text: str):
    """All numbers in a salary string, as floats; a trailing k means thousands."""
    out = []
    for m in re.finditer(r"(\d[\d,]*(?:\.\d+)?)\s*([kK])?", text):
        try:
            n = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        out.append((n, bool(m.group(2))))
    return out


def top_of_range_hourly(job: dict, hours_per_year: int):
    """Hourly pay at the top of the posted range, or None when no pay is posted."""
    text = (job.get("salary_text") or "").strip()
    kind = job.get("salary_type")
    if not text or kind == "none":
        return None
    text = re.sub(r"\([^)]*\)", " ", text)       # ignore "(including bonuses)", "(up to ...)"
    nums = _money_numbers(text)
    if not nums:
        return None
    any_k = any(k for _, k in nums)
    vals = [n * 1000 if (k or (any_k and n < 1000 and kind != "hourly")) else n for n, k in nums]
    top = max(vals)
    if kind == "hourly":
        return top
    return top / hours_per_year


def score_pay(settings: Settings, job: dict):
    pc = settings.cfg["pay"]
    max_pts = settings.cfg["weights"]["pay"]
    pf = settings.profile.get("pay_floor") or {}
    floor = float(pf.get("hourly", 65))
    full = float(pf.get("full_points_hourly", 72.5))
    hourly = top_of_range_hourly(job, pc["hours_per_year"])
    if hourly is None:
        return {"points": pc["none_points"], "max": max_pts, "estimated": True,
                "detail": "no pay posted"}, ["no pay posted"], []
    label = f"top of range ~${hourly:,.2f}/hr"
    if hourly >= floor:
        # The top of the posted range reaches the floor: full pay points.
        pts = pc["full_points"]
    else:
        return {"points": pc["below_floor_points"], "max": max_pts, "detail": label + ", below floor"}, \
               [f"below floor (${hourly:,.2f}/hr < ${floor:g}/hr)"], ["below floor"]
    return {"points": round(min(pts, max_pts), 1), "max": max_pts, "detail": label}, [], []


# ------------------------------------------------------------------ job type part

def score_job_type(settings: Settings, job: dict, text: str | None):
    jc = settings.cfg["job_type"]
    max_pts = settings.cfg["weights"]["job_type"]
    jt = (job.get("job_type") or "").strip()
    from_desc = False
    if not jt and text:
        m = re.search(r"^\s*(?:employment type|position type|job type|type of position)\s*:\s*(.+)$", text, re.I | re.M)
        if m:
            jt = m.group(1).strip()
            from_desc = True
    low = jt.lower()
    est = from_desc

    def part(points, detail, estimated=False):
        d = {"points": min(points, max_pts), "max": max_pts, "detail": detail}
        if estimated or est:
            d["estimated"] = True
        return d

    if not jt:
        return part(jc["unknown"], "job type unknown", True), ["job type unknown"]
    suffix = " (from description)" if from_desc else ""
    if re.search(r"contract[- ]to[- ](hire|perm)|c2h|conversion|temp[- ]to[- ]perm", low):
        return part(jc["contract_to_hire"], "contract-to-hire" + suffix), []
    if re.search(r"full[- ]?time|permanent|\bfte\b", low) and "contract" not in low:
        return part(jc["full_time"], "full time" + suffix), []
    if "contract" in low or "w2" in low or "1099" in low or "temp" in low:
        months = None
        m = re.search(r"(\d+)\s*\+?\s*[- ]?\s*(month|mo\b|year|yr)", low)
        if m:
            months = int(m.group(1)) * (12 if m.group(2).startswith(("year", "yr")) else 1)
        if months is None:
            return part(jc["contract_unknown_length"], "contract, length not stated", True), \
                   ["contract length not stated"]
        if months >= 12:
            return part(jc["contract_12_plus"], f"contract {months}+ months"), []
        if months >= 6:
            return part(jc["contract_6_to_12"], f"contract {months} months"), []
        return part(jc["contract_under_6"], f"contract {months} months"), []
    return part(jc["unknown"], f"job type unclear ({jt})", True), [f"job type unclear ({jt})"]


# ------------------------------------------------------------------ whole job

def read_description(job_id: str):
    p = DESC_DIR / f"{job_id}.txt"
    try:
        return p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def score_job(job: dict, description: str | None = None, settings: Settings | None = None, geo: Geo | None = None):
    """Compute Fit for one job. Returns (fit_score, fit_breakdown). Does not modify the job."""
    settings = settings or Settings()
    own_geo = geo is None
    geo = geo or Geo(settings)
    if description is None:
        description = read_description(job.get("id", ""))

    skills_part, penalty, matched, skill_notes = score_skills(settings, description)
    role_part, role_note = score_role(settings, job)
    loc_part, loc_notes, loc_flags, arrangement, drive_min = score_location(settings, job, description, geo)
    pay_part, pay_notes, pay_flags = score_pay(settings, job)
    type_part, type_notes = score_job_type(settings, job, description)

    parts = {"skills": skills_part, "role": role_part, "location": loc_part, "pay": pay_part, "job_type": type_part}
    total = sum(p["points"] for p in parts.values()) - penalty
    score = int(round(max(0.0, min(100.0, total))))

    notes = list(skill_notes) + ([role_note] if role_note else []) + loc_notes + pay_notes + type_notes
    flags = list(loc_flags) + list(pay_flags)
    unknown = [k for k, p in parts.items() if p.get("estimated")]
    breakdown = {
        "version": FIT_VERSION,
        "scored_at": jobstore.now_iso(),
        "total": score,
        "parts": parts,
        "skills_penalty": -penalty if penalty else 0,
        "flags": flags,
        "notes": notes,
        "estimated_parts": unknown,
        "arrangement": arrangement,
        "drive_minutes": drive_min,
        "skills_matched": matched,
    }
    if own_geo:
        geo.save()
    return score, breakdown


def apply_score(job: dict, score: int, breakdown: dict) -> None:
    job["fit"] = score
    job["fit_score"] = score
    job["fit_breakdown"] = breakdown


def rescore_all(verbose: bool = True) -> list:
    """Recompute Fit for every job and save to data/jobs.json."""
    settings = Settings()
    geo = Geo(settings)
    with jobstore._lock:
        data = jobstore.load_jobs()
        out = []
        for job in data["jobs"]:
            score, bd = score_job(job, None, settings, geo)
            apply_score(job, score, bd)
            out.append(job)
        geo.save()
        jobstore.save_jobs(data)
    if verbose:
        print(f"Rescored {len(out)} jobs.")
    return out


def geocode_home() -> int:
    settings = Settings()
    home = settings.profile.get("home") or {}
    if not (home.get("address") or "").strip():
        print("No home address in config/profile.json (home.address).")
        return 1
    home.pop("lat", None)
    home.pop("lon", None)
    settings.profile["home"] = home
    geo = Geo(settings)
    pt = home_coords(settings, geo)
    geo.save()
    if not pt:
        print("Could not look up your home location (network problem?). Try again later.")
        return 1
    print("Home location saved in config/profile.json (precision: %s)." %
          (settings.profile["home"].get("precision") or "?"))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Fit % score for the job tracker")
    ap.add_argument("--rescore", action="store_true", help="recompute Fit for every job")
    ap.add_argument("--explain", metavar="JOB_ID", help="print one job's Fit breakdown")
    ap.add_argument("--geocode-home", action="store_true", help="look up home coordinates from profile.json")
    args = ap.parse_args(argv)
    if args.geocode_home:
        return geocode_home()
    if args.rescore:
        jobs = rescore_all()
        for j in sorted(jobs, key=lambda x: -(x.get("fit_score") or 0)):
            print(f"{j['fit_score']:>3}%  {j['title'][:52]:<52} | {j['company'][:24]}")
        return 0
    if args.explain:
        data = jobstore.load_jobs()
        job = next((j for j in data["jobs"] if j["id"] == args.explain), None)
        if not job:
            print("No such job id.")
            return 1
        print(json.dumps(job.get("fit_breakdown") or {}, indent=2))
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
