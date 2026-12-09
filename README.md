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
- **Fit** is a **placeholder**. The formula isn't decided yet, so it shows "—" until a score is stored.
- **Applied**: check when you actually submitted an application.
- **Ignore**: check to hide the job from the Active list. It moves to the **Ignored** list
  (the *Ignored* tab) and future scans will never add it again. Uncheck it there to bring it back.
- The **All** tab shows everything, with ignored rows shaded.
- Click any column header to sort; click again to reverse.
- The search box filters on title, company, location, type, salary, source and dates.
- The line under the title shows counts: tracked, active, ignored, applied, and how many are shown.
- Checkbox changes save right away to `data/state.json`.
- **Refresh** reloads the data from disk (use it after a scan adds new jobs while the page is open).

## File layout

```
GitHub-Ava\
  Start Job Tracker.bat   launcher (starts server, opens Brave)
  server.py               local web server + JSON API (127.0.0.1; port from config.json)
  add_jobs.py             merges newly scanned jobs into data/jobs.json
  jobstore.py             shared helpers: file I/O, stable job ids, merge, marks
  config.json             port and browser settings
  config\
    profile.json          your Fit profile from your resume (local only, not in Git)
  README.md
  .gitignore
  data\
    jobs.json             jobs written by the scanner
    state.json            your Applied / Ignore marks, keyed by job id
  web\
    index.html            the page
    app.js
    styles.css
```

`jobs.json` and `state.json` are kept separate on purpose: the scan only writes
`jobs.json`, and your checkbox clicks only write `state.json`, so neither can
overwrite the other. The GitHub repo (https://github.com/jsbrando/job_tracker) is public, so
`data/` and `config/profile.json` are listed in `.gitignore` and stay on your PC only.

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
      "fit": null
    }
  ]
}
```

(The block above shows the shape only; the shipped `jobs.json` is empty.)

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
- never changes existing job records or your marks;
- fills in `date_scanned` with today (or `--scan-date`) if missing; `date_posted` stays empty if not given;
- prints how many were added, skipped as already tracked, and skipped as ignored.

## API (used by the page)

- `GET /api/data` returns `{ "jobs": [...], "state": { "marks": {...} }, "config": {...} }`
- `POST /api/state` with `{ "id": "<job id>", "applied": true|false, "ignored": true|false }`
- `GET /api/health` returns `{ "ok": true, "app": "job-tracker" }`

Files are written atomically (temp file + replace), so a crash mid-write can't leave a
half-written JSON file.
