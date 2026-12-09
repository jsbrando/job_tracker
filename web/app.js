(function () {
  "use strict";

  const state = {
    jobs: [],
    marks: {},
    view: "active",      // active | ignored | all
    search: "",
    sortKey: "date_scanned",
    sortDir: "desc",
    openFit: new Set(),   // job ids whose Fit breakdown is pinned open
  };

  const $ = (sel) => document.querySelector(sel);
  const rowsEl = $("#rows");
  const emptyEl = $("#empty");
  const bannerEl = $("#banner");
  const saveEl = $("#save-status");

  // ------------------------------------------------------------ helpers
  function markFor(id) {
    const m = state.marks[id] || {};
    return { applied: !!m.applied, ignored: !!m.ignored, updated_at: m.updated_at || null };
  }

  function safeUrl(url) {
    try {
      const u = new URL(url);
      return (u.protocol === "http:" || u.protocol === "https:") ? u.href : null;
    } catch (e) {
      return null;
    }
  }

  function salarySortValue(job) {
    // Sort by the first number found in the salary text; "Not posted" goes last.
    const m = String(job.salary_text || "").replace(/,/g, "").match(/(\d+(\.\d+)?)\s*([kK])?/);
    if (!m || job.salary_type === "none") return null;
    let n = parseFloat(m[1]);
    if (m[3]) n *= 1000;
    return n;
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
    cell.colSpan = 10;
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
      default: return (job[key] || "").toString().toLowerCase() || null;
    }
  }

  function compare(a, b) {
    const va = sortValue(a, state.sortKey);
    const vb = sortValue(b, state.sortKey);
    const aNull = va === null || va === undefined || va === "";
    const bNull = vb === null || vb === undefined || vb === "";
    if (aNull && bNull) return 0;
    if (aNull) return 1;   // blanks always last
    if (bNull) return -1;
    let c;
    if (typeof va === "number" && typeof vb === "number") c = va - vb;
    else c = String(va).localeCompare(String(vb), undefined, { numeric: true, sensitivity: "base" });
    return state.sortDir === "asc" ? c : -c;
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

  // ------------------------------------------------------------ render
  function render() {
    const total = state.jobs.length;
    const ignoredCount = state.jobs.filter((j) => markFor(j.id).ignored).length;
    const activeCount = total - ignoredCount;
    const appliedCount = state.jobs.filter((j) => markFor(j.id).applied).length;

    $("#badge-active").textContent = activeCount;
    $("#badge-ignored").textContent = ignoredCount;
    $("#badge-all").textContent = total;

    let list = state.jobs.filter((j) => {
      const ig = markFor(j.id).ignored;
      if (state.view === "active") return !ig;
      if (state.view === "ignored") return ig;
      return true;
    });
    list = list.filter(matchesSearch);
    list.sort(compare);

    const viewLabel = state.view === "active" ? "active" : state.view === "ignored" ? "ignored" : "total";
    $("#counts").textContent =
      `${total} tracked · ${activeCount} active · ${ignoredCount} ignored · ${appliedCount} applied` +
      `  —  showing ${list.length} ${viewLabel}`;

    const notes = {
      active: "Active jobs. Check Ignore to hide a job; it moves to the Ignored list and won't be added again by future scans.",
      ignored: "Ignored jobs. Uncheck Ignore to move a job back to the Active list.",
      all: "All jobs, including ignored ones (ignored rows are shaded).",
    };
    $("#view-note").textContent = notes[state.view];

    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.view === state.view));
    document.querySelectorAll("th.sortable").forEach((th) => {
      const arrow = th.querySelector(".arrow");
      arrow.textContent = th.dataset.sort === state.sortKey ? (state.sortDir === "asc" ? "▲" : "▼") : "";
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
    return tr;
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
  document.querySelectorAll("th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (state.sortKey === key) {
        state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
      } else {
        state.sortKey = key;
        state.sortDir = (key.startsWith("date") || key === "fit" || key === "salary") ? "desc" : "asc";
      }
      render();
    });
  });

  loadData();
})();
