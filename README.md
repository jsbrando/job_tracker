# Job Tracker (local)

**Local daily pipeline:** [README_LOCAL_PIPELINE.md](README_LOCAL_PIPELINE.md)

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

Columns: **Date Scanned | Date Posted | Job Title | Company | Location | Type | Salary Posted | Fit | Applied | Ignore | Rejected**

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
- **Rejected** (right after **Ignore**): check when the company turned you down. It moves the job
  to the **Rejected** list (the *Rejected* tab) and out of Active and Applied, even if it is marked applied.
- **View tabs: Active | Applied | Ignored | Rejected | All**, each with a count badge:
  - **Active**: jobs that are not applied, not ignored and not rejected. Checking **Applied** on a job moves it out
    of Active right away, into the Applied list.
  - **Applied**: jobs that are applied, not ignored and not rejected. Unchecking **Applied** there moves the job
    back to Active.
  - **Ignored**: ignored jobs, whether or not they were applied or rejected. **Ignored** wins over every
    other mark. Unchecking **Ignore** moves the job to Rejected if it is marked rejected, otherwise
    back to Active, or to Applied if it is marked applied.
  - **Rejected**: jobs marked rejected that are not ignored. Unchecking **Rejected** moves the job
    back to Active, or to Applied if it is marked applied.
  - **All**: every job, with ignored rows shaded.
- **Default order** (on load, and in every view):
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
- The line under the title shows counts: tracked, active, ignored, rejected, applied, and how many are shown.
- Checkbox changes save right away to `data/state.json`.
- **Refresh** reloads the data from disk (use it after a scan adds new jobs while the page is open).

## File layout

```
GitHub-Ava\
  Start Job Tracker.bat   launcher (starts server, opens Brave)
  Run-DailyJobPipeline.ps1  one-command local scan, ingest, and cover letters
  server.py               local web server + JSON API (127.0.0.1; port from config.json)
  pipeline.py             daily pipeline orchestrator used by the PowerShell script
  scanner.py              public job-feed scanner and criteria filters
  lettergen.py            local Ollama / template cover letters and .docx writer
  add_jobs.py             merges newly scanned jobs into data/jobs.json (and scores them)
  fit.py                  Fit % score (python fit.py --rescore)
  jobstore.py             shared helpers: file I/O, stable job ids, merge, marks
  config.json             port, browser settings and the generic Fit weights and tiers
  config\
    skills.json           skill catalog for Fit: skill names and the words that match them
    pipeline.json         local pipeline defaults (Fit threshold, Ollama model, queries)
    ats_boards.json       public Greenhouse / Lever / Ashby board tokens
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

## Local daily pipeline (no cloud assistant)

On this PC you can run the whole weekday scan, tracker ingest, and tailored cover-letter
generation from one PowerShell command. It uses public job feeds, your local tracker files,
and local Ollama when it is running. No Cursor or cloud-assistant tokens are required.

```powershell
cd E:\GitHub-Ava
.\Run-DailyJobPipeline.ps1
```

The script finds Python the same way `Start Job Tracker.bat` does (`python`, then `py`, then
`%LocalAppData%\Programs\Python\Python314\python.exe`), starts Ollama if needed, then runs
`pipeline.py`.

Useful flags:

```powershell
.\Run-DailyJobPipeline.ps1 -SkipScan
.\Run-DailyJobPipeline.ps1 -SkipCoverLetters
.\Run-DailyJobPipeline.ps1 -MinBoardFit 65 -MinFit 85 -MaxCoverLetters 6
.\Run-DailyJobPipeline.ps1 -OllamaModel huihui_ai/qwen2.5-abliterate:32b
.\Run-DailyJobPipeline.ps1 -JobId <job id>
.\Run-DailyJobPipeline.ps1 -StartServer
.\Run-DailyJobPipeline.ps1 -DryRun
.\Run-DailyJobPipeline.ps1 -InstallScheduledTask
```

`-InstallScheduledTask` registers a weekday 6:30 AM task named `JobTracker Daily Pipeline`.

What the pipeline does:

1. Scans public sources: Greenhouse / Lever / Ashby boards in `config/ats_boards.json`, LinkedIn guest search, Dice public pages, Remotive, Remote OK, and USAJOBS when `USAJOBS_API_KEY` is set.
2. Applies `web/search_criteria.json`: US-only, remote preferred, no Seattle / Bellevue / Redmond hybrid, posted within 14 days, pay floor $65/hr when listed, skip Remotenex, verify posting URLs.
3. Dedupes against `data/jobs.json` (URL or company + title), scores Fit, and adds a job only when Fit is at least 65% (`min_board_fit` / `-MinBoardFit`). Jobs under 65% are not written to `data/jobs.json`.
4. Writes tailored `.docx` cover letters for new jobs at or above Fit 85 (`min_fit` / `-MinFit`, cap 6 per run), plus any job with `cl_status: pending` or an explicit `-JobId`. Letters go to `cover_letters.output_dir` in `config/profile.json`, or `data/cover_letters` if that folder is not set.
5. If Ollama is stopped, it falls back to a structured template that still follows the writing rules. Optional cloud keys (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`) are used only when set.

`config/pipeline.json` has `"local_mode": true`, so **Generate CL** in the tracker writes the letter on this PC in a background thread. Set `cover_letters.local_mode` to `false` in `profile.json` if you want the old signed webhook path instead.

Personal files stay local: `data/`, `config/profile.json`, and `config/webhook_secret.txt` are gitignored.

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
- rejects any job without an http(s) posting link (empty, missing, or not starting with
  `http://` or `https://`) and prints it under "Rejected (no posting link)". If we don't have a
  link, the job isn't listed;
- scores each new job's Fit. A job can carry a `"description"` (the posting text) or a
  `"description_file"` (path to a text file); it is saved in `data/descriptions/<id>.txt` and used
  for the skills part. With no description, the skills part gets a neutral score;
- never changes existing job records or your marks;
- fills in `date_scanned` with today (or `--scan-date`) if missing; `date_posted` stays empty if not given;
- prints how many were added, skipped as already tracked, skipped as ignored, and rejected for having no link.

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
- `POST /api/state` with `{ "id": "<job id>", "applied": true|false, "ignored": true|false, "rejected": true|false }`
- `GET /api/health` returns `{ "ok": true, "app": "job-tracker" }`
- `POST /api/cover_letter/request` with `{ "job_id": "<job id>" }` signs and sends the cover-letter webhook, then marks the job `cl_status: "requested"`
- `POST /api/cover_letter/done` with `{ "job_id": "<job id>", "path": "<full path>" }` (127.0.0.1 only) marks the letter `ready`; the path must be an existing `.docx` inside `output_dir`
- `GET /api/cover_letter/status?job_id=<job id>` returns the job's `cl_status`, `cl_requested_at`, `cl_ready_at`, `cl_path`
- `GET /api/cover_letter/open?job_id=<job id>` shows the saved letter selected in its folder in Windows Explorer (only the stored path, only inside `output_dir`); if the file is gone but its folder is still there, it opens the folder

Files are written atomically (temp file + replace), so a crash mid-write can't leave a
half-written JSON file.

## Cover letters

The last column, **Cover Letter**, has a **Generate CL** button on every row (Active and Ignored views).
With local mode on (the default in `config/pipeline.json`), clicking it writes the letter on this PC
with local Ollama or the template fallback. If local mode is off and a webhook is configured, it sends
a signed request to that private webhook instead. The button then shows **Writing…** and the page checks every 10 seconds for up to 5 minutes.
When the letter is ready it turns into **Open CL** (plus a small **Regenerate** link that asks first). If
nothing arrives in 5 minutes it shows **Retry**.

### Private settings (not in git)

- `config/profile.json` has a `cover_letters` section with `webhook_url`, `output_dir`, `words` and `tone`.
  The webhook URL is private, so it is **only** in `profile.json`, never in code or this README.
- `config/webhook_secret.txt` holds the signing secret (64 hex characters, no newline). It is in `.gitignore`.
  Never print it, log it, copy it anywhere or commit it.

### What the page and server send

`POST /api/cover_letter/request` sends `{"job_id", "title", "company", "requested_at"}` as JSON with
`Content-Type: application/json` and the header
`X-Tracker-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">`, keyed with the secret text.
The request times out after 15 seconds. State is saved in `data/state.json` under the job as `cl_status`
(`requested` or `ready`), `cl_requested_at`, `cl_ready_at` and `cl_path`.

### What the routine run does (steps to follow)

1. Read the request's `job_id`, `title` and `company`. Find the full posting in the tracker data (`data/jobs.json`
   and `data/descriptions/<job id>.txt`), the job's Fit breakdown, and the resume, LinkedIn and recommendations
   profile. Write the letter to `cover_letters.words` words (default 250-350) in `cover_letters.tone`
   (default friendly-professional), signed with Jason's name.
2. Write the `.docx` **on the box** with `python-docx`.
3. Name it `YYYY-MM-DD Brandolini - <Company> - <Title>.docx`. Remove characters Windows does not allow
   (`< > : " / \ | ? *` and control characters), collapse repeated spaces, and trim the name to 150 characters
   (keep the `.docx`).
4. Copy it to the PC with `CopyFromBox` into the PC user's profile folder first (the start of `output_dir`, `C:\Users\<user>\`). A direct copy into the OneDrive folder
   is not allowed.
5. On the PC, move it from the profile folder into `cover_letters.output_dir`
   (set in `profile.json`), so no temp copy is left behind.
6. Still on the PC, tell the tracker it is ready. Use the job's `job_id` and the **full path** of the moved file:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8766/api/cover_letter/done -ContentType 'application/json' -Body (@{ job_id = '<job id>'; path = '<output_dir>\2026-12-09 Brandolini - Company - Title.docx' } | ConvertTo-Json)
```

   The server only accepts this from 127.0.0.1 and only for an existing `.docx` inside `output_dir`. If the
   tracker is on another port, use the port shown when it started. On success it answers
   `{"ok": true, "cl_status": "ready", ...}` and the button turns into **Open CL**.

### Tests

`python test_coverletter.py` checks the signing, the signed POST (against a throwaway local receiver and a
dummy secret) and the path rules. It never touches the real secret or webhook.

`python test_scanner.py`, `python test_lettergen.py`, and `python test_pipeline.py` cover the local
scanner filters, cover-letter rules, and pipeline dry-run / ingest path with mocked HTTP and Ollama.
