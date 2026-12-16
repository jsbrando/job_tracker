(function () {
  "use strict";

  const state = {
    jobs: [],
    marks: {},
    view: "active",      // active | applied | ignored | rejected | all
    search: "",
    // sortKey null = the default multi-key order (DEFAULT_ORDER). A clicked column header
    // becomes the primary key; the default keys then act as tie-breakers.
    sortKey: null,
    sortDir: "desc",
    openFit: new Set(),   // job ids whose Fit breakdown is pinned open
    clError: {},          // job id -> last cover-letter error message
    clBusy: new Set(),    // job ids with a request being sent right now
  };
  const CL_POLL_MS = 10 * 1000;
  const CL_STALE_MS = 5 * 60 * 1000;
  const clTimers = new Map();   // job id -> { poll: intervalId, stale: timeoutId }

  const $ = (sel) => document.querySelector(sel);
  const rowsEl = $("#rows");
  const emptyEl = $("#empty");
  const bannerEl = $("#banner");
  const saveEl = $("#save-status");

  // ------------------------------------------------------------ helpers
  function markFor(id) {
    const m = state.marks[id] || {};
    return { applied: !!m.applied, ignored: !!m.ignored, rejected: !!m.rejected, updated_at: m.updated_at || null };
  }

  function safeUrl(url) {
    try {
      const u = new URL(url);
      return (u.protocol === "http:" || u.protocol === "https:") ? u.href : null;
    } catch (e) {
      return null;
    }
  }

  const HOURS_PER_YEAR = 2080;   // same as Jason's pay chart and fit.pay.hours_per_year in config.json

  // Normalized hourly pay at the TOP of the posted range (annual / 2,080), or null when no
  // pay is posted. Mirrors top_of_range_hourly() in fit.py so sorting matches the Fit pay part.
  function salarySortValue(job) {
    let text = String(job.salary_text || "").trim();
    const kind = job.salary_type;
    if (!text || kind === "none") return null;
    text = text.replace(/\([^)]*\)/g, " ");     // ignore "(including bonuses)", "(up to ...)"
    const nums = [];
    const re = /(\d[\d,]*(?:\.\d+)?)\s*([kK])?/g;
    let m;
    while ((m = re.exec(text)) !== null) {
      const n = parseFloat(m[1].replace(/,/g, ""));
      if (Number.isFinite(n)) nums.push([n, !!m[2]]);
    }
    if (!nums.length) return null;
    const anyK = nums.some((x) => x[1]);
    const vals = nums.map(([n, k]) => (k || (anyK && n < 1000 && kind !== "hourly")) ? n * 1000 : n);
    const top = Math.max(...vals);
    return kind === "hourly" ? top : top / HOURS_PER_YEAR;
  }

  // "date_found" was the old name of "date_posted"; fall back to it for older records.
  function datePosted(job) {
    return job.date_posted || job.date_found || "";
  }

  // ------------------------------------------------------------ Fit helpers
  function fitValue(job) {
    const v = job.fit_score !== undefined && job.fit_score !== null ? job.fit_score : job.fit;
    if (v === null || v === undefined || v === "") return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function fitClass(n) {
    if (n >= 80) return "fit-great";
    if (n >= 70) return "fit-good";
    if (n >= 55) return "fit-ok";
    return "fit-low";
  }

  const PART_LABELS = {
    skills: "Skills", role: "Role & level", location: "Location", pay: "Pay", job_type: "Job type",
  };
  const fmt = (n) => (Math.round(n * 10) / 10).toString();

  function fitSummary(job) {
    const bd = job.fit_breakdown;
    if (!bd || !bd.parts) return "Fit score (no breakdown stored). Run: python fit.py --rescore";
    const lines = Object.keys(PART_LABELS).filter((k) => bd.parts[k]).map((k) => {
      const p = bd.parts[k];
      return `${PART_LABELS[k]}: ${fmt(p.points)}/${p.max}${p.estimated ? " (est.)" : ""}  ${p.detail || ""}`;
    });
    if (bd.skills_penalty) lines.push(`Missing must-haves: ${fmt(bd.skills_penalty)}`);
    if ((bd.notes || []).length) lines.push("", ...bd.notes);
    lines.push("", "Click for details");
    return lines.join("\n");
  }

  function breakdownRow(job) {
    const bd = job.fit_breakdown;
    const tr = document.createElement("tr");
    tr.className = "breakdown-row";
    tr.dataset.for = job.id;
    const cell = document.createElement("td");
    cell.colSpan = 11;
    const box = document.createElement("div");
    box.className = "breakdown";
    const head = document.createElement("div");
    head.className = "breakdown-head";
    head.textContent = `Fit ${fitValue(job)}% · ${job.title} · ${job.company}`;
    box.appendChild(head);
    if (!bd || !bd.parts) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No breakdown stored for this job. Run: python fit.py --rescore";
      box.appendChild(p);
    } else {
      const table = document.createElement("table");
      table.className = "parts";
      for (const k of Object.keys(PART_LABELS)) {
        const p = bd.parts[k];
        if (!p) continue;
        const r = document.createElement("tr");
        const name = document.createElement("td"); name.textContent = PART_LABELS[k];
        const pts = document.createElement("td"); pts.className = "pts"; pts.textContent = `${fmt(p.points)} / ${p.max}`;
        const bar = document.createElement("td");
        const track = document.createElement("div"); track.className = "bar";
        const fill = document.createElement("div"); fill.className = "bar-fill" + (p.estimated ? " est" : "");
        fill.style.width = `${Math.max(0, Math.min(100, (p.points / p.max) * 100))}%`;
        track.appendChild(fill); bar.appendChild(track);
        const det = document.createElement("td"); det.className = "det";
        det.textContent = (p.detail || "") + (p.estimated ? "  (estimated)" : "");
        r.append(name, pts, bar, det);
        table.appendChild(r);
      }
      if (bd.skills_penalty) {
        const r = document.createElement("tr");
        const name = document.createElement("td"); name.textContent = "Missing must-haves";
        const pts = document.createElement("td"); pts.className = "pts neg"; pts.textContent = fmt(bd.skills_penalty);
        const bar = document.createElement("td");
        const det = document.createElement("td"); det.className = "det";
        det.textContent = (bd.notes || []).filter((n) => n.startsWith("missing:")).join("; ");
        r.append(name, pts, bar, det);
        table.appendChild(r);
      }
      box.appendChild(table);
      const notes = (bd.notes || []).filter((n) => !n.startsWith("missing:"));
      if (notes.length) {
        const ul = document.createElement("ul");
        ul.className = "notes";
        for (const n of notes) { const li = document.createElement("li"); li.textContent = n; ul.appendChild(li); }
        box.appendChild(ul);
      }
      const m = bd.skills_matched || [];
      if (m.length) {
        const sk = document.createElement("div");
        sk.className = "skills-matched";
        const lab = document.createElement("span");
        lab.className = "muted";
        lab.textContent = "Skills the job asks for (your rating): ";
        sk.appendChild(lab);
        for (const s of m) {
          const chip = document.createElement("span");
          chip.className = "chip" + (s.weight >= 1 ? " req" : "");
          chip.title = s.weight >= 1 ? "Required" : "Preferred or mentioned";
          chip.textContent = `${s.skill} ${fmt(s.rating)}`;
          sk.appendChild(chip);
        }
        box.appendChild(sk);
      }
    }
    cell.appendChild(box);
    tr.appendChild(cell);
    return tr;
  }

  function toggleBreakdown(id) {
    if (state.openFit.has(id)) state.openFit.delete(id); else state.openFit.add(id);
    render();
  }

  function sortValue(job, key) {
    const m = markFor(job.id);
    switch (key) {
      case "salary": return salarySortValue(job);
      case "fit": return fitValue(job);
      case "date_posted": return datePosted(job).toLowerCase() || null;
      case "applied": return m.applied ? 1 : 0;
      case "ignored": return m.ignored ? 1 : 0;
      case "rejected": return m.rejected ? 1 : 0;
      default: return (job[key] || "").toString().toLowerCase() || null;
    }
  }

  // Default table order: Date Scanned newest, then Fit % highest, then Salary highest
  // (normalized hourly, top of range), then Date Posted newest. Missing values sort last.
  const DEFAULT_ORDER = [
    { key: "date_scanned", dir: "desc" },
    { key: "fit", dir: "desc" },
    { key: "salary", dir: "desc" },
    { key: "date_posted", dir: "desc" },
  ];

  const SORT_LABELS = {
    date_scanned: "Date Scanned", date_posted: "Date Posted", title: "Job Title", company: "Company",
    location: "Location", job_type: "Type", salary: "Salary", fit: "Fit %", applied: "Applied", ignored: "Ignore", rejected: "Rejected",
  };

  function isDefaultSort() {
    return state.sortKey === null;
  }

  // The list of (key, dir) pairs to compare by, in order.
  function sortChain() {
    if (isDefaultSort()) return DEFAULT_ORDER.slice();
    return [{ key: state.sortKey, dir: state.sortDir }]
      .concat(DEFAULT_ORDER.filter((k) => k.key !== state.sortKey));
  }

  function compareBy(a, b, key, dir) {
    const va = sortValue(a, key);
    const vb = sortValue(b, key);
    const aNull = va === null || va === undefined || va === "";
    const bNull = vb === null || vb === undefined || vb === "";
    if (aNull && bNull) return 0;
    if (aNull) return 1;   // blanks always last, whichever direction
    if (bNull) return -1;
    let c;
    if (typeof va === "number" && typeof vb === "number") c = va - vb;
    else c = String(va).localeCompare(String(vb), undefined, { numeric: true, sensitivity: "base" });
    return dir === "asc" ? c : -c;
  }

  function compare(a, b) {
    for (const { key, dir } of sortChain()) {
      const c = compareBy(a, b, key, dir);
      if (c !== 0) return c;
    }
    return 0;
  }

  function matchesSearch(job) {
    const q = state.search.trim().toLowerCase();
    if (!q) return true;
    const hay = [job.title, job.company, job.location, job.salary_text, job.source, job.url,
                 job.date_scanned, datePosted(job), job.job_type]
      .map((x) => String(x || "").toLowerCase()).join(" ");
    return q.split(/\s+/).every((term) => hay.includes(term));
  }

  function td(text, cls) {
    const el = document.createElement("td");
    if (cls) el.className = cls;
    if (text !== undefined && text !== null) el.textContent = text;
    return el;
  }

  // ------------------------------------------------------------ views
  // Ignored wins over everything (ignored job shows only under Ignored). Otherwise a rejected
  // job shows only under Rejected, even if also applied.
  // Active: not applied, not ignored, not rejected. Applied: applied, not ignored, not rejected.
  // Ignored: ignored. Rejected: rejected and not ignored. All: every job.
  function inView(job, view) {
    const m = markFor(job.id);
    if (view === "active") return !m.applied && !m.ignored && !m.rejected;
    if (view === "applied") return m.applied && !m.ignored && !m.rejected;
    if (view === "ignored") return m.ignored;
    if (view === "rejected") return m.rejected && !m.ignored;
    return true;
  }

  // ------------------------------------------------------------ render
  function render() {
    const total = state.jobs.length;
    const ignoredCount = state.jobs.filter((j) => markFor(j.id).ignored).length;
    const rejectedViewCount = state.jobs.filter((j) => inView(j, "rejected")).length;
    const activeCount = state.jobs.filter((j) => inView(j, "active")).length;
    const appliedViewCount = state.jobs.filter((j) => inView(j, "applied")).length;
    const appliedCount = state.jobs.filter((j) => markFor(j.id).applied).length;

    $("#badge-active").textContent = activeCount;
    $("#badge-applied").textContent = appliedViewCount;
    $("#badge-ignored").textContent = ignoredCount;
    $("#badge-rejected").textContent = rejectedViewCount;
    $("#badge-all").textContent = total;

    let list = state.jobs.filter((j) => inView(j, state.view));
    list = list.filter(matchesSearch);
    list.sort(compare);

    const viewLabel = { active: "active", applied: "applied", ignored: "ignored", rejected: "rejected" }[state.view] || "total";
    $("#counts").textContent =
      `${total} tracked · ${activeCount} active · ${ignoredCount} ignored · ${rejectedViewCount} rejected · ${appliedCount} applied` +
      `  —  showing ${list.length} ${viewLabel}`;

    const notes = {
      active: "Active jobs: not applied, not ignored and not rejected. Check Applied to move a job to the Applied list. Check Rejected if the company turned you down. Check Ignore to hide a job; it moves to the Ignored list and won't be added again by future scans.",
      applied: "Jobs you applied to (not ignored or rejected). Uncheck Applied to move a job back to the Active list.",
      ignored: "Ignored jobs, whether or not you applied or were rejected. Unchecking Ignore moves the job to Rejected if it is marked rejected, otherwise back to Active, or to Applied if it is marked applied.",
      rejected: "Jobs where the company turned you down (not ignored). Ignore wins over Rejected. Uncheck Rejected to move a job back to Active, or to Applied if it is marked applied.",
      all: "All jobs, including ignored ones (ignored rows are shaded).",
    };
    $("#view-note").textContent = notes[state.view];

    // Sort status line + Reset sort button (disabled while already in the default order).
    const chain = sortChain();
    const label = (k) => SORT_LABELS[k.key] || k.key;
    const dirWord = (k) => {
      const numeric = k.key.startsWith("date") || k.key === "fit" || k.key === "salary";
      if (numeric) {
        if (k.key.startsWith("date")) return k.dir === "desc" ? "newest" : "oldest";
        return k.dir === "desc" ? "highest" : "lowest";
      }
      if (k.key === "applied" || k.key === "ignored" || k.key === "rejected") return k.dir === "desc" ? "checked first" : "unchecked first";
      return k.dir === "asc" ? "A–Z" : "Z–A";
    };
    const parts = chain.map((k, i) => `${label(k)} ${dirWord(k)}`);
    $("#sort-note").textContent = (isDefaultSort() ? "Default order: " : "Sorted by: ") +
      parts.join("  ›  ") + "   (blanks last)";
    const resetBtn = $("#reset-sort");
    resetBtn.disabled = isDefaultSort();

    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.view === state.view));
    document.querySelectorAll("th.sortable").forEach((th) => {
      const arrow = th.querySelector(".arrow");
      const chain = sortChain();
      const idx = chain.findIndex((k) => k.key === th.dataset.sort);
      if (idx === 0) {
        arrow.textContent = chain[0].dir === "asc" ? "▲" : "▼";
      } else if (idx > 0) {
        // Tie-breaker: smaller arrow plus its position in the sort chain.
        arrow.textContent = (chain[idx].dir === "asc" ? "▲" : "▼") + (idx + 1);
      } else {
        arrow.textContent = "";
      }
      th.classList.toggle("sort-primary", idx === 0);
      th.classList.toggle("sort-tiebreak", idx > 0);
    });

    rowsEl.replaceChildren();
    for (const job of list) {
      rowsEl.appendChild(renderRow(job));
      if (state.openFit.has(job.id)) rowsEl.appendChild(breakdownRow(job));
    }

    if (list.length === 0) {
      emptyEl.classList.remove("hidden");
      if (state.jobs.length === 0) emptyEl.textContent = "No jobs yet. The daily scan will add jobs here.";
      else if (state.search) emptyEl.textContent = "No jobs match your search in this view.";
      else if (state.view === "ignored") emptyEl.textContent = "No ignored jobs.";
      else if (state.view === "applied") emptyEl.textContent = "No applied jobs.";
      else if (state.view === "rejected") emptyEl.textContent = "No rejected jobs.";
      else emptyEl.textContent = "No active jobs.";
    } else {
      emptyEl.classList.add("hidden");
    }
  }

  function renderRow(job) {
    const m = markFor(job.id);
    const tr = document.createElement("tr");
    tr.dataset.id = job.id;
    if (m.ignored) tr.classList.add("ignored");

    tr.appendChild(td(job.date_scanned || "", "nowrap"));
    tr.appendChild(td(datePosted(job), "nowrap"));

    const titleTd = td();
    const href = safeUrl(job.url);
    if (href) {
      const a = document.createElement("a");
      a.href = href;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = job.title || "(untitled)";
      titleTd.appendChild(a);
    } else {
      titleTd.textContent = job.title || "(untitled)";
    }
    if (job.source) {
      const s = document.createElement("span");
      s.className = "source";
      // Show a trailing "(pre-sales)" / "(near-miss)" label as a small badge.
      const m = String(job.source).match(/^(.*?)\s*\((pre-sales|near-miss)\)\s*$/i);
      if (m) {
        if (m[1]) s.appendChild(document.createTextNode(m[1]));
        const tag = document.createElement("span");
        tag.className = "source-tag " + m[2].toLowerCase();
        tag.textContent = m[2].toLowerCase();
        s.appendChild(tag);
      } else {
        s.textContent = job.source;
      }
      titleTd.appendChild(s);
    }
    tr.appendChild(titleTd);

    tr.appendChild(td(job.company || ""));
    tr.appendChild(td(job.location || ""));

    // Type: shows "—" when the posting's job type isn't known.
    const typeTd = td(null, "nowrap job-type");
    if (job.job_type) {
      typeTd.textContent = job.job_type;
    } else {
      const dash = document.createElement("span");
      dash.className = "not-posted";
      dash.textContent = "—";
      typeTd.appendChild(dash);
    }
    tr.appendChild(typeTd);

    const salTd = td(null, "nowrap");
    const hasSalary = job.salary_text && job.salary_type !== "none";
    if (hasSalary) {
      salTd.appendChild(document.createTextNode(job.salary_text));
      const tag = document.createElement("span");
      tag.className = "salary-type " + (job.salary_type === "hourly" ? "hourly" : "annual");
      tag.textContent = job.salary_type === "hourly" ? "hourly" : "annual";
      salTd.appendChild(tag);
    } else if (job.salary_text) {
      salTd.textContent = job.salary_text;
    } else {
      const np = document.createElement("span");
      np.className = "not-posted";
      np.textContent = "Not posted";
      salTd.appendChild(np);
    }
    tr.appendChild(salTd);

    // Fit %: a colored badge. Hover shows a summary, click pins the full breakdown under the row.
    const fitTd = td(null, "fit");
    const fitVal = fitValue(job);
    if (fitVal === null) {
      fitTd.textContent = "—";
      fitTd.title = "Fit not calculated yet. Run: python fit.py --rescore";
    } else {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "fit-badge " + fitClass(fitVal);
      btn.textContent = `${fitVal}%`;
      btn.title = fitSummary(job);
      btn.setAttribute("aria-label", `Fit ${fitVal} percent. Show breakdown`);
      btn.addEventListener("click", () => toggleBreakdown(job.id));
      fitTd.appendChild(btn);
      const bd = job.fit_breakdown;
      if (bd && ((bd.flags || []).length || (bd.estimated_parts || []).length)) {
        const dot = document.createElement("span");
        dot.className = "fit-flag" + ((bd.flags || []).some((f) => /below floor|limited/.test(f)) ? " bad" : "");
        dot.textContent = (bd.flags || []).some((f) => /below floor/.test(f)) ? "below floor"
          : (bd.flags || []).some((f) => /limited/.test(f)) ? "check eligibility" : "partly estimated";
        fitTd.appendChild(dot);
      }
    }
    tr.appendChild(fitTd);

    tr.appendChild(checkboxCell(job.id, "applied", m.applied, "Applied"));
    tr.appendChild(checkboxCell(job.id, "ignored", m.ignored, "Ignore"));
    tr.appendChild(checkboxCell(job.id, "rejected", m.rejected, "Rejected"));
    tr.appendChild(coverLetterCell(job));
    return tr;
  }

  // ------------------------------------------------------------ Cover letter
  // States: none -> "Generate CL"; requested -> "Writing…" (polls every 10 s for up to 5 min);
  // requested but older than 5 min -> "Retry"; ready -> "Open CL" + a small "Regenerate" link.
  function clInfo(id) {
    const m = state.marks[id] || {};
    const requestedMs = m.cl_requested_at ? Date.parse(m.cl_requested_at) : NaN;
    const stale = m.cl_status === "requested" && !(Date.now() - requestedMs < CL_STALE_MS);
    return { status: m.cl_status || "", stale, requestedMs };
  }

  function coverLetterCell(job) {
    const cell = td(null, "cl-cell nowrap");
    const info = clInfo(job.id);
    const mk = (cls, text, handler, title) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "cl-btn " + cls;
      b.textContent = text;
      if (title) b.title = title;
      if (handler) b.addEventListener("click", handler);
      return b;
    };
    if (state.clBusy.has(job.id)) {
      const b = mk("writing", "Sending…");
      b.disabled = true;
      cell.appendChild(b);
    } else if (info.status === "ready") {
      cell.appendChild(mk("ready", "Open CL", () => openCoverLetter(job.id), "Show in folder"));
      const link = document.createElement("button");
      link.type = "button";
      link.className = "cl-link";
      link.textContent = "Regenerate";
      link.title = "Write a new cover letter for this job";
      link.addEventListener("click", () => {
        if (window.confirm(`Write a new cover letter for ${job.title} at ${job.company}?\nThis creates another file.`)) {
          requestCoverLetter(job);
        }
      });
      cell.appendChild(link);
    } else if (info.status === "requested" && !info.stale) {
      const b = mk("writing", "Writing…", null, "The cover letter is being written. This page checks every 10 seconds.");
      b.disabled = true;
      cell.appendChild(b);
      watchCoverLetter(job.id, info.requestedMs);
    } else if (info.status === "requested") {
      cell.appendChild(mk("retry", "Retry", () => requestCoverLetter(job),
        "No letter arrived within 5 minutes. Click to send the request again."));
    } else {
      cell.appendChild(mk("", "Generate CL", () => requestCoverLetter(job), "Write a cover letter for this job"));
    }
    if (state.clError[job.id]) {
      const err = document.createElement("div");
      err.className = "cl-error";
      err.textContent = state.clError[job.id];
      cell.appendChild(err);
    }
    return cell;
  }

  function stopWatching(id) {
    const t = clTimers.get(id);
    if (t) { clearInterval(t.poll); clearTimeout(t.stale); clTimers.delete(id); }
  }

  // Poll one job's status every 10 s until it is ready, or until 5 minutes after the request.
  function watchCoverLetter(id, requestedMs) {
    if (clTimers.has(id)) return;
    const remaining = Math.max(0, CL_STALE_MS - (Date.now() - requestedMs));
    const poll = setInterval(async () => {
      try {
        const res = await fetch("/api/cover_letter/status?job_id=" + encodeURIComponent(id), { cache: "no-store" });
        const data = await res.json();
        if (!res.ok) return;
        const m = state.marks[id] || (state.marks[id] = {});
        for (const k of ["cl_status", "cl_requested_at", "cl_ready_at", "cl_path"]) {
          if (data[k] === null || data[k] === undefined) delete m[k]; else m[k] = data[k];
        }
        if (data.cl_status === "ready") { stopWatching(id); render(); }
      } catch (e) { /* server briefly busy; try again next tick */ }
    }, CL_POLL_MS);
    const stale = setTimeout(() => { stopWatching(id); render(); }, remaining + 200);
    clTimers.set(id, { poll, stale });
  }

  async function requestCoverLetter(job) {
    const id = job.id;
    stopWatching(id);
    state.clBusy.add(id);
    delete state.clError[id];
    render();
    try {
      const res = await fetch("/api/cover_letter/request", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: id }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) throw new Error(data.error || `server returned ${res.status}`);
      const m = state.marks[id] || (state.marks[id] = { applied: false, ignored: false });
      m.cl_status = "requested";
      m.cl_requested_at = data.cl_requested_at;
      delete m.cl_ready_at; delete m.cl_path;
      setSaveStatus("Cover letter requested for " + job.company + " at " + new Date().toLocaleTimeString(), "ok");
    } catch (e) {
      state.clError[id] = "Request failed: " + e.message;
      setSaveStatus("Cover letter request failed: " + e.message, "err");
    } finally {
      state.clBusy.delete(id);
      render();
    }
  }

  async function openCoverLetter(id) {
    delete state.clError[id];
    try {
      const res = await fetch("/api/cover_letter/open?job_id=" + encodeURIComponent(id), { cache: "no-store" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `server returned ${res.status}`);
    } catch (e) {
      state.clError[id] = "Could not open: " + e.message;
      render();
    }
  }

  function checkboxCell(id, field, checked, label) {
    const cell = td(null, "center");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = checked;
    cb.dataset.field = field;
    cb.setAttribute("aria-label", label);
    cb.addEventListener("change", () => saveMark(id, field, cb.checked, cb));
    cell.appendChild(cb);
    return cell;
  }

  // ------------------------------------------------------------ data
  function setBanner(msg) {
    if (msg) { bannerEl.textContent = msg; bannerEl.classList.remove("hidden"); }
    else bannerEl.classList.add("hidden");
  }

  function setSaveStatus(msg, cls) {
    saveEl.textContent = msg;
    saveEl.className = "save-status" + (cls ? " " + cls : "");
  }

  async function loadData() {
    try {
      const res = await fetch("/api/data", { cache: "no-store" });
      if (!res.ok) throw new Error(`server returned ${res.status}`);
      const data = await res.json();
      state.jobs = Array.isArray(data.jobs) ? data.jobs : [];
      state.marks = (data.state && data.state.marks) || {};
      setBanner("");
      render();
    } catch (e) {
      setBanner("Could not load data from the local server: " + e.message +
                ". Is the Job Tracker server still running?");
    }
  }

  async function saveMark(id, field, value, checkbox) {
    checkbox.disabled = true;
    setSaveStatus("Saving…");
    try {
      const res = await fetch("/api/state", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id, [field]: value }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `server returned ${res.status}`);
      state.marks[id] = data.mark;
      setSaveStatus("Saved " + new Date().toLocaleTimeString(), "ok");
      render();
    } catch (e) {
      checkbox.checked = !value;
      setSaveStatus("Save failed: " + e.message, "err");
    } finally {
      checkbox.disabled = false;
    }
  }

  // ------------------------------------------------------------ events
  document.querySelectorAll(".tab").forEach((t) => {
    t.addEventListener("click", () => { state.view = t.dataset.view; render(); });
  });
  $("#search").addEventListener("input", (e) => { state.search = e.target.value; render(); });
  $("#refresh").addEventListener("click", loadData);
  $("#reset-sort").addEventListener("click", () => { state.sortKey = null; state.sortDir = "desc"; render(); });
  document.querySelectorAll("th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      const primary = sortChain()[0];
      if (primary.key === key) {
        // Clicking the column that is already the main sort reverses it.
        state.sortKey = key;
        state.sortDir = primary.dir === "asc" ? "desc" : "asc";
      } else {
        // A new main sort column: dates, Fit and Salary start newest/highest first.
        state.sortKey = key;
        state.sortDir = (key.startsWith("date") || key === "fit" || key === "salary") ? "desc" : "asc";
      }
      render();
    });
  });

  loadData();

  // ------------------------------------------------------------ search criteria modal
  const critModal = $("#criteria-modal");
  const critBtn = $("#criteria-btn");
  const critClose = $("#criteria-close");
  const critBody = $("#criteria-body");
  const critSub = $("#criteria-sub");
  let critLoaded = false;

  function critEl(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function critChips(list, extra) {
    const ul = critEl("ul", "crit-chips" + (extra ? " " + extra : ""));
    (Array.isArray(list) ? list : []).forEach((c) => ul.appendChild(critEl("li", "", String(c))));
    return ul;
  }

  function renderCriteria(data) {
    critBody.replaceChildren();
    $("#criteria-title").textContent = data.title || "Job Search Criteria";
    const sub = [];
    if (data.schedule) sub.push("Scan schedule: " + data.schedule);
    if (data.last_updated) sub.push("Last updated " + data.last_updated);
    critSub.textContent = sub.join(" · ");
    (Array.isArray(data.sections) ? data.sections : []).forEach((sec) => {
      const box = critEl("section", "crit-section");
      const h = critEl("h3", "", sec.title || "");
      if (sec.note) h.appendChild(critEl("span", "crit-note", sec.note));
      box.appendChild(h);
      if (Array.isArray(sec.items)) {
        const ul = critEl("ul", "crit-list");
        sec.items.forEach((it) => {
          const li = critEl("li");
          if (it && typeof it === "object") {
            li.appendChild(critEl("span", "crit-label", (it.label || "") + ":"));
            li.appendChild(critChips(it.chips));
          } else {
            li.textContent = String(it);
          }
          ul.appendChild(li);
        });
        box.appendChild(ul);
      }
      if (Array.isArray(sec.scores)) {
        const ul = critEl("ul", "crit-scores");
        sec.scores.forEach((s) => {
          const li = critEl("li");
          li.appendChild(critEl("span", "pts", String(s.points)));
          li.appendChild(critEl("span", "lbl", s.label || ""));
          ul.appendChild(li);
        });
        box.appendChild(ul);
      }
      if (Array.isArray(sec.chips)) {
        box.appendChild(critChips(sec.chips, sec.title === "Job Boards" ? "boards" : ""));
      }
      if (Array.isArray(sec.groups)) {
        // Labeled sub-lists, e.g. company groups.
        sec.groups.forEach((g) => {
          box.appendChild(critEl("div", "crit-group-label", g.label || ""));
          box.appendChild(critChips(g.chips));
        });
      }
      critBody.appendChild(box);
    });
  }

  async function loadCriteria() {
    try {
      const res = await fetch("/search_criteria.json", { cache: "no-store" });
      if (!res.ok) throw new Error("server returned " + res.status);
      renderCriteria(await res.json());
      critLoaded = true;
    } catch (e) {
      critBody.replaceChildren(critEl("p", "crit-error", "Could not load the search criteria: " + e.message));
    }
  }

  function openCriteria() {
    critModal.classList.remove("hidden");
    document.body.classList.add("modal-open");
    if (!critLoaded) loadCriteria();
    critClose.focus();
  }

  function closeCriteria() {
    if (critModal.classList.contains("hidden")) return;
    critModal.classList.add("hidden");
    document.body.classList.remove("modal-open");
    critBtn.focus();
  }

  critBtn.addEventListener("click", openCriteria);
  critClose.addEventListener("click", closeCriteria);
  critModal.addEventListener("mousedown", (e) => { if (e.target === critModal) closeCriteria(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !critModal.classList.contains("hidden")) {
      e.preventDefault();
      closeCriteria();
    } else if (e.key === "Tab" && !critModal.classList.contains("hidden")) {
      // Keep keyboard focus inside the dialog while it is open.
      e.preventDefault();
      critClose.focus();
    }
  });

  // ------------------------------------------------------------ add job modal
  const ajModal = $("#addjob-modal");
  const ajBtn = $("#addjob-btn");
  const ajClose = $("#addjob-close");
  const ajForm = $("#addjob-form");
  const ajUrl = $("#addjob-url");
  const ajSubmit = $("#addjob-submit");
  const ajStatus = $("#addjob-status");
  const ajSpin = $("#addjob-spinner");
  const ajMsg = $("#addjob-msg");
  const ajShow = $("#addjob-show");
  const AJ_POLL_MS = 30 * 1000;
  const AJ_POLL_MAX_MS = 10 * 60 * 1000;
  const AJ_CLOSE_MS = 2000;
  let ajBusy = false;
  let ajCloseTimer = null;
  let ajHighlight = null;          // job id to scroll to and flash once the modal closes
  const ajPending = new Map();     // job id -> { norm, started, timer }

  function ajNorm(u) {
    try {
      const x = new URL(u);
      const host = x.hostname.toLowerCase().replace(/^www\./, "");
      const path = x.pathname.length > 1 ? x.pathname.replace(/\/+$/, "") : x.pathname;
      const q = [];
      x.searchParams.forEach((v, k) => {
        const lk = k.toLowerCase();
        if (lk.indexOf("utm_") === 0 || ["fbclid", "gclid", "msclkid", "ref", "refid", "trackingid", "trk"].indexOf(lk) >= 0) return;
        q.push(k + "=" + v);
      });
      q.sort();
      return host + path + (q.length ? "?" + q.join("&") : "");
    } catch (e) {
      return String(u || "");
    }
  }

  function ajFit(job) {
    return job && job.fit !== null && job.fit !== undefined && job.fit !== "" ? ", Fit " + job.fit + "%" : "";
  }

  function ajAddedText(job) {
    return "Added: " + (job.title || "(untitled)") + " at " + (job.company || "?") + ajFit(job);
  }

  function ajSetStatus(kind, text, busy) {
    ajStatus.className = "aj-status " + kind;
    ajSpin.classList.toggle("hidden", !busy);
    ajMsg.textContent = text;
  }

  function ajClearStatus() {
    ajStatus.className = "aj-status hidden";
    ajMsg.textContent = "";
    ajSpin.classList.add("hidden");
    ajShow.classList.add("hidden");
    ajShow.dataset.id = "";
    ajShow.dataset.view = "";
  }

  function toast(msg) {
    const t = document.createElement("div");
    t.className = "toast";
    t.setAttribute("role", "status");
    t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(() => t.remove(), 9000);
  }

  function showJob(id, view) {
    state.view = view || "active";
    state.search = "";
    $("#search").value = "";
    render();
    const tr = rowsEl.querySelector('tr[data-id="' + String(id).replace(/"/g, '\\"') + '"]');
    if (!tr) return;
    tr.scrollIntoView({ block: "center", behavior: "smooth" });
    tr.classList.remove("row-flash");
    void tr.offsetWidth;
    tr.classList.add("row-flash");
    setTimeout(() => tr.classList.remove("row-flash"), 5000);
  }

  function openAddJob() {
    if (ajCloseTimer) { clearTimeout(ajCloseTimer); ajCloseTimer = null; }
    ajModal.classList.remove("hidden");
    document.body.classList.add("modal-open");
    if (!ajBusy) { ajClearStatus(); ajUrl.value = ""; }
    ajUrl.focus();
  }

  function closeAddJob() {
    if (ajCloseTimer) { clearTimeout(ajCloseTimer); ajCloseTimer = null; }
    if (ajModal.classList.contains("hidden")) return;
    ajModal.classList.add("hidden");
    document.body.classList.remove("modal-open");
    ajBtn.focus();
    if (ajHighlight) {
      const id = ajHighlight;
      ajHighlight = null;
      showJob(id, "active");
    }
  }

  function ajWatch(id, url) {
    if (ajPending.has(id)) return;
    const entry = { norm: ajNorm(url), started: Date.now(), timer: null };
    entry.timer = setInterval(async () => {
      if (Date.now() - entry.started > AJ_POLL_MAX_MS) {
        clearInterval(entry.timer);
        ajPending.delete(id);
        return;
      }
      try {
        const res = await fetch("/api/data", { cache: "no-store" });
        if (!res.ok) return;
        const data = await res.json();
        const jobs = Array.isArray(data.jobs) ? data.jobs : [];
        const hit = jobs.find((j) => j.id === id || ajNorm(j.url) === entry.norm);
        if (!hit) return;
        clearInterval(entry.timer);
        ajPending.delete(id);
        await loadData();
        toast(ajAddedText(hit));
      } catch (e) { /* try again at the next tick */ }
    }, AJ_POLL_MS);
    ajPending.set(id, entry);
  }

  async function submitAddJob() {
    if (ajBusy) return;
    const url = ajUrl.value.trim();
    if (!url) {
      ajSetStatus("err", "Paste the link to a job posting first.", false);
      ajUrl.focus();
      return;
    }
    ajBusy = true;
    ajUrl.disabled = true;
    ajSubmit.disabled = true;
    ajShow.classList.add("hidden");
    ajSetStatus("info", "Reading the posting and scoring it. This can take up to 30 seconds…", true);
    const ctl = new AbortController();
    const abortTimer = setTimeout(() => ctl.abort(), 60 * 1000);
    let data = {};
    let ok = false;
    let httpStatus = 0;
    try {
      const res = await fetch("/api/add_job", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
        signal: ctl.signal,
      });
      httpStatus = res.status;
      data = await res.json().catch(() => ({}));
      ok = res.ok;
    } catch (e) {
      data = { error: e && e.name === "AbortError" ? "That took too long. Check whether it showed up in Active." : "Could not reach the local server: " + (e && e.message) };
    } finally {
      clearTimeout(abortTimer);
      ajBusy = false;
      ajUrl.disabled = false;
      ajSubmit.disabled = false;
    }

    const hidden = ajModal.classList.contains("hidden");
    if (!ok) {
      const msg = data.error || ("The server returned " + httpStatus);
      if (hidden) toast("Add job failed: " + msg); else { ajSetStatus("err", msg, false); ajUrl.focus(); ajUrl.select(); }
      return;
    }
    if (data.status === "added" && data.job) {
      await loadData();
      state.view = "active";
      state.search = "";
      $("#search").value = "";
      render();
      const text = ajAddedText(data.job);
      if (hidden) { toast(text); showJob(data.job.id, "active"); return; }
      ajSetStatus("ok", text, false);
      ajHighlight = data.job.id;
      ajCloseTimer = setTimeout(closeAddJob, AJ_CLOSE_MS);
    } else if (data.status === "exists" && data.job) {
      const list = data.list || "Active";
      const text = "Already tracked: " + (data.job.title || "(untitled)") + " at " + (data.job.company || "?") +
                   ". It's in your " + list + " list.";
      if (hidden) { toast(text); return; }
      ajSetStatus("info", text, false);
      ajShow.dataset.id = data.job.id;
      ajShow.dataset.view = list.toLowerCase();
      ajShow.classList.remove("hidden");
    } else if (data.status === "queued") {
      const text = data.message || "Ava is adding it. It'll appear in Active in a few minutes.";
      if (hidden) toast(text); else ajSetStatus("info", text, false);
      ajWatch(data.id || "", data.url || url);
      if (!hidden) { ajUrl.value = ""; ajUrl.focus(); }
    } else {
      const msg = data.error || "Unexpected answer from the server.";
      if (hidden) toast("Add job failed: " + msg); else ajSetStatus("err", msg, false);
    }
  }

  ajBtn.addEventListener("click", openAddJob);
  ajClose.addEventListener("click", closeAddJob);
  ajModal.addEventListener("mousedown", (e) => { if (e.target === ajModal) closeAddJob(); });
  ajForm.addEventListener("submit", (e) => { e.preventDefault(); submitAddJob(); });
  ajShow.addEventListener("click", () => {
    const id = ajShow.dataset.id;
    const view = ajShow.dataset.view || "active";
    ajHighlight = null;
    closeAddJob();
    if (id) showJob(id, ["active", "applied", "ignored", "rejected"].indexOf(view) >= 0 ? view : "all");
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !ajModal.classList.contains("hidden")) {
      e.preventDefault();
      closeAddJob();
    }
  });
})();
