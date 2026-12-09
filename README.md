# Job Tracker (local)

A small local web app that tracks the jobs found by the daily job scan, plus your
**Applied** and **Ignore** marks. It runs on your own PC and only listens on
`127.0.0.1`, so nothing is exposed to the network. Python standard library only: no
pip installs, no Node, no internet needed.

## Start it

Double-click **`Start Job Tracker.bat`**. It starts the server and opens the page
(normally <http://127.0.0.1:8765>) in Brave. If Brave isn't found in the usual install
folders, it opens your default browser. If the tracker is already running, it just opens the page.

If port 8765 is already used by another program, the tracker uses the next free port
(8766, 8767, ...) and opens that address instead. The console window shows the exact
address it's running at.

Or from PowerShell in this folder:

```powershell
python server.py --open
```

To stop it, close the console window or press `Ctrl+C`.

## Using the page

Columns: **Date Scanned | Date Posted | Job Title | Company | Location | Type | Salary Posted | Fit | Applied | Ignore**

- **Date Posted** is the date the company posted the job. It stays blank when that date isn't known
  (it is never filled with the scan date).
- **Job Title** links to the posting (opens in a new tab). The source site is shown under it.
- **Type** is the job type the posting states: `Full Time`, `Part Time`, `Contract`
  (with a length when stated, e.g. `Contract, 6 months`), or `Contract-to-hire`.
  It shows "—" when the posting doesn't say.
- **Salary Posted** shows the posted rate with an *hourly* or *annual* tag, or *Not posted*.
- **Fit %** is a score out of 100 for how well the job matches you (see [Fit score](#fit-score)).
  It's a colored badge: green 80+, light green 70-79, amber 55-69, red below 55. Click a column
  header to sort by it. Hover a score for a summary; click it to pin the full breakdown under the row.
- **Applied**: check when you actually submitted an application.
- **Ignore**: check to hide the job from the Active list. It moves to the **Ignored** list
  (the *Ignored* tab) and future scans will never add it again. Uncheck it there to bring it back.
- The **All** tab shows everything, with ignored rows shaded.
- **Default order** (on load, and in the Active, Ignored and All views):
  1. Date Scanned, newest first
  2. Fit %, highest first
  3. Salary, highest first, using the top of the posted range converted to hourly (annual ÷ 2,080)
  4. Date Posted, newest first

  Jobs with a missing value for a key go last for that key.
- Click any column header to make it the main sort; click it again to reverse. The default keys
  (except the one you clicked) stay as tie-breakers, in their default directions. Small numbered
  arrows in the headers (▼2, ▼3, ▼4) show the tie-breakers, and the line above the table spells out
  the current order.
- **Reset sort** (next to Refresh) returns to the default order. It is greyed out while the default
  order is already in use.
- The search box filters on title, company, location, type, salary, source and dates.
- The line under the title shows counts: tracked, active, ignored, applied, and how many are shown.
- Checkbox changes save right away to `data/state.json`.
- **Refresh** reloads the data from disk (use it after a scan adds new jobs while the page is open).

## File layout

```
GitHub-Ava\
  Start Job Tracker.bat   launcher (starts server, opens Brave)
  server.py               local web server + JSON API (127.0.0.1; port from config.json)
  add_jobs.py             merges newly scanned jobs into data/jobs.json (and scores them)
  fit.py                  Fit % score (python fit.py --rescore)
  jobstore.py             shared helpers: file I/O, stable job ids, merge, marks
  config.json             port, browser settings and the generic Fit weights and tiers
  config\
    skills.json           skill catalog for Fit: skill names and the words that match them
    profile.json          your personal Fit values: skill ratings, home, pay floor (local only, not in Git)
  README.md
  .gitignore
  data\
    jobs.json             jobs written by the scanner, with their Fit scores
    state.json            your Applied / Ignore marks, keyed by job id
    descriptions\         the posting text of each job, <job id>.txt (used for Fit)
    geo_cache.json        cached city lookups and drive times (used for Fit)
  web\
    index.html            the page
    app.js
    styles.css
```

`jobs.json` and `state.json` are kept separate on purpose: the scan only writes
`jobs.json`, and your checkbox clicks only write `state.json`, so neither can
overwrite the other. The GitHub repo (https://github.com/jsbrando/job_tracker) is public, so
`data/` (job list, descriptions, geo cache) and `config/profile.json` are listed in `.gitignore`
and stay on your PC only.

### data/jobs.json

```json
{
  "version": 1,
  "jobs": [
    {
      "id": "stable 16-char id",
      "date_scanned": "YYYY-MM-DD",
      "date_posted": "YYYY-MM-DD",
      "title": "...",
      "company": "...",
      "location": "...",
      "job_type": "Full Time",
      "salary_text": "$60 - $70 / hr",
      "salary_type": "hourly | annual | none",
      "url": "https://...",
      "source": "LinkedIn",
      "fit": 82,
      "fit_score": 82,
      "fit_breakdown": { "parts": { "...": "..." }, "notes": ["..."] }
    }
  ]
}
```

(The block above shows the shape only; the shipped `jobs.json` is empty.) `fit`, `fit_score` and
`fit_breakdown` are written by `fit.py`; `fit` and `fit_score` hold the same number.

- `date_posted`: the date the company posted the job (empty if unknown). The old key
  `date_found` is still accepted when adding jobs; it is stored as `date_posted`.
- `job_type`: e.g. `Full Time`, `Part Time`, `Contract`, `Contract, 6 months`,
  `Contract-to-hire` (empty if the posting doesn't say; the page shows "—").

**Stable job id**: first 16 hex characters of SHA-256 of the normalized URL
(lowercase host, `www.` and trailing slash removed, `http` treated the same as `https`, `utm_*` and common tracking
parameters removed, remaining query parameters sorted, no `#fragment`). If a job has no
URL, the id is the hash of `company|title|location`, lowercased with spaces collapsed.

### data/state.json

```json
{
  "version": 1,
  "marks": {
    "<job id>": { "applied": false, "ignored": true, "updated_at": "2026-12-09T11:00:00-08:00" }
  }
}
```

### config.json

- `port`: default `8765`. If it's busy, the next free port up to `port + 10` is used.
- `open_browser`: `true` makes `server.py` open the page on start.
- `browser`: `"brave"` tries Brave first, then the default browser. Set `"default"` to skip Brave.

## Adding jobs from the daily scan

The scan writes a JSON file of the jobs it found (a list, or `{"jobs": [...]}`) and runs:

```powershell
python add_jobs.py path\to\new_jobs.json
python add_jobs.py path\to\new_jobs.json --scan-date 2026-12-10   # optional
```

Or from Python: `from jobstore import merge_jobs; summary = merge_jobs(list_of_jobs)`.

`add_jobs.py`:
- adds only jobs whose id isn't already in `jobs.json` (dedupe, so only new jobs appear);
- also skips a job that matches an existing job's company + title, even if one has a URL and
  the other doesn't (so adding a URL to a tracked job can't create a duplicate later);
- never re-adds a job you marked **Ignored** in `state.json`;
- scores each new job's Fit. A job can carry a `"description"` (the posting text) or a
  `"description_file"` (path to a text file); it is saved in `data/descriptions/<id>.txt` and used
  for the skills part. With no description, the skills part gets a neutral score;
- never changes existing job records or your marks;
- fills in `date_scanned` with today (or `--scan-date`) if missing; `date_posted` stays empty if not given;
- prints how many were added, skipped as already tracked, and skipped as ignored.

## Fit score

Fit is out of 100, from five parts. The weights and tiers are in `config.json` (`fit`); the skill
catalog is `config/skills.json`; your personal values are in `config/profile.json`.

| Part | Max | How it is scored |
|---|---|---|
| **Skills** | 40 | Each skill the job asks for counts with weight 1.0 if it is in a *required* section of the posting, or 0.5 if it is preferred or only mentioned. Your credit for a skill is your rating divided by 4.75, capped at 1. Skills = 40 x sum(weight x credit) / sum(weight). Required skills you rate below 2 each cost 2.5 points, up to 10 in total ("missing: ..."). |
| **Role and level** | 20 | Senior or mid-senior Data Engineer / Analytics Engineer 20; DevOps or SRE 15; architect or pre-sales 10; junior, Principal, Staff or manager 5; unclear 10. Based on the job title. |
| **Location** | 15 | Remote 15. Hybrid: 10 within a 30-minute drive of home, 5 for 30-45 minutes, 0 beyond. On-site: 5 within 30 minutes, otherwise 0. Remote status unknown: 8 (marked unknown). |
| **Pay** | 15 | The top of the posted range, with annual pay converted to hourly at 2,080 hours. At or above your "full points" rate: 15. Between your floor and that rate: 5 to 15, in a straight line. Below your floor: 0 and a "below floor" flag. No pay posted: 8. |
| **Job type** | 10 | Full Time 10; contract-to-hire 9; contract of 12+ months 8; 6-12 months 5; under 6 months 2; unknown 5. |

How the pieces are found:
- **Skills** come from the job's description (`data/descriptions/<id>.txt`). The description is split into
  required, preferred and other sections by its headings; company text, pay and legal notices are ignored.
  A skill is matched by whole-word aliases from `config/skills.json`.
- A skill you haven't rated uses a level from your profile: primary 4, secondary 3, absent 0.
- **AI / ML** has two ratings: one for building AI, ML or GenAI solutions, and one for using AI coding tools
  (Copilot, Claude, Codex). Building wins when a posting has both; if unclear it uses the building rating.
- **Location**: remote status comes from the job's location field first, then the posting text. For hybrid or
  on-site jobs the city is looked up with OpenStreetMap Nominatim (one request per second) and the drive time
  from home with the public OSRM server. If a lookup fails, it estimates straight-line miles x 1.3 at 45 mph
  (shown as "est."). Results are cached in `data/geo_cache.json`.
- Anything guessed or unknown is marked on the score ("estimated"/"unknown") and in the breakdown.

### Adding or changing your skill ratings

Open `config/profile.json` and add a line under `skill_ratings`:

```json
"snowflake": 2.5,
"unity_catalog": 1.75
```

A few skills were folded together so a posting isn't counted twice: Kafka is part of
**Streaming / event-driven**, and Terraform is part of **Infrastructure as code**. Rate those by the
combined skill's id (`streaming`, `iac`).

The key is a skill id from `config/skills.json`, or just a skill name (the name is then used as the match
word; add more words under `skill_aliases` if you like). Then recompute everything:

```powershell
python fit.py --rescore
```

No code change is needed. Other commands: `python fit.py --explain <job id>` prints one job's breakdown, and
`python fit.py --geocode-home` looks up your home coordinates once (from `home.address` in `profile.json`).
Your address and coordinates only ever live in `config/profile.json`, which is not committed.

## API (used by the page)

- `GET /api/data` returns `{ "jobs": [...], "state": { "marks": {...} }, "config": {...} }`
- `POST /api/state` with `{ "id": "<job id>", "applied": true|false, "ignored": true|false }`
- `GET /api/health` returns `{ "ok": true, "app": "job-tracker" }`

Files are written atomically (temp file + replace), so a crash mid-write can't leave a
half-written JSON file.
