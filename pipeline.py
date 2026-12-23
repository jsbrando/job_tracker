"""One-command local daily job pipeline: scan, ingest, and cover letters.

Usage:
  python pipeline.py
  python pipeline.py --skip-scan
  python pipeline.py --skip-cover-letters
  python pipeline.py --min-fit 85 --max-cover-letters 6
  python pipeline.py --job-id <id>
  python pipeline.py --dry-run
  python pipeline.py --ollama-model huihui_ai/qwen2.5-abliterate:32b
"""
from __future__ import annotations

import argparse
import json
import sys

import jobstore
import lettergen
import scanner


def _fit_of(job: dict):
    v = job.get("fit_score")
    if v is None:
        v = job.get("fit")
    try:
        return float(v)
    except (TypeError, ValueError):
        return -1


def ingest(jobs: list, dry_run: bool = False) -> dict:
    if dry_run:
        return {
            "added": [{"id": jobstore.stable_job_id(j), "title": j.get("title"),
                       "company": j.get("company"), "fit": None} for j in jobs],
            "skipped_existing": [],
            "skipped_ignored": [],
            "rejected_no_link": [],
            "errors": [],
            "total_jobs": len(jobstore.load_jobs().get("jobs", [])),
            "dry_run": True,
        }
    return jobstore.merge_jobs(jobs)


def run_pipeline(skip_scan=False, skip_cover_letters=False, min_fit=None, max_cover_letters=None,
                 ollama_model=None, job_id=None, dry_run=False, scan_result=None) -> dict:
    cfg = scanner.load_pipeline_config()
    min_fit = int(cfg.get("min_fit") or 85) if min_fit is None else int(min_fit)
    max_cover_letters = int(cfg.get("max_cover_letters") or 6) if max_cover_letters is None else int(max_cover_letters)
    if not dry_run:
        jobstore.ensure_data_files()

    summary = {
        "dry_run": dry_run,
        "sources": [],
        "scan_errors": [],
        "new_jobs": [],
        "cover_letters": [],
        "cover_letter_errors": [],
        "tracker_url": "",
    }

    new_ids = []
    if job_id:
        skip_scan = True
    if not skip_scan:
        scan_result = scan_result if scan_result is not None else scanner.scan_all()
        summary["sources"] = scan_result.get("sources") or []
        summary["scan_errors"] = scan_result.get("errors") or []
        ingested = ingest(scan_result.get("jobs") or [], dry_run=dry_run)
        added = ingested.get("added") or []
        # Reload Fit scores written by merge_jobs.
        stored = {j["id"]: j for j in jobstore.load_jobs().get("jobs", [])}
        detailed = []
        for row in added:
            job = stored.get(row["id"], row)
            detailed.append({
                "id": row["id"],
                "title": job.get("title") or row.get("title"),
                "company": job.get("company") or row.get("company"),
                "fit": job.get("fit_score") if job.get("fit_score") is not None else job.get("fit"),
                "url": job.get("url") or "",
            })
            new_ids.append(row["id"])
        detailed.sort(key=lambda j: -(_fit_of(j)))
        summary["new_jobs"] = detailed
        summary["ingest"] = {
            "added": len(added),
            "skipped_existing": len(ingested.get("skipped_existing") or []),
            "skipped_ignored": len(ingested.get("skipped_ignored") or []),
            "rejected_no_link": len(ingested.get("rejected_no_link") or []),
        }
    else:
        summary["ingest"] = {"added": 0, "skipped_existing": 0, "skipped_ignored": 0, "rejected_no_link": 0}

    if not skip_cover_letters:
        targets = lettergen.jobs_needing_letters(
            min_fit=min_fit, max_letters=max_cover_letters, job_id=job_id, new_ids=new_ids)
        if not dry_run:
            for job in targets:
                try:
                    jobstore.set_cl(job["id"], cl_status="pending")
                except Exception:
                    pass
        for job in targets:
            try:
                result = lettergen.generate_for_job(job["id"], ollama_model=ollama_model, dry_run=dry_run)
                summary["cover_letters"].append(result)
            except Exception as e:
                summary["cover_letter_errors"].append({
                    "job_id": job.get("id"),
                    "title": job.get("title"),
                    "company": job.get("company"),
                    "error": str(e),
                })

    cfg_port = jobstore.load_config()
    summary["tracker_url"] = f"http://{cfg_port.get('host', '127.0.0.1')}:{cfg_port.get('port', 8765)}/"
    return summary


def print_summary(summary: dict) -> None:
    print("")
    print("Daily job pipeline" + (" (dry run)" if summary.get("dry_run") else ""))
    print("=" * 40)
    print("Sources checked:")
    for s in summary.get("sources") or []:
        extra = f"  error: {s['error']}" if s.get("error") else ""
        print(f"  {s.get('source')}: fetched {s.get('fetched', 0)}, kept {s.get('kept', 0)}{extra}")
    if summary.get("scan_errors"):
        print("Source errors (run continued):")
        for e in summary["scan_errors"]:
            print(f"  {e.get('source')}: {e.get('error')}")
    print("")
    print(f"New jobs added: {len(summary.get('new_jobs') or [])}")
    for j in summary.get("new_jobs") or []:
        fit = j.get("fit")
        fit_s = f"{fit}%" if fit is not None else "n/a"
        print(f"  {fit_s:>5}  {j.get('title')} | {j.get('company')}")
    print("")
    print(f"Cover letters created: {len(summary.get('cover_letters') or [])}")
    for c in summary.get("cover_letters") or []:
        print(f"  {c.get('company')} | {c.get('title')}")
        print(f"    {c.get('path')}  [{c.get('engine')}]")
    if summary.get("cover_letter_errors"):
        print("Cover letter errors:")
        for e in summary["cover_letter_errors"]:
            print(f"  {e.get('company')} | {e.get('title')}: {e.get('error')}")
    print("")
    print("Tracker:", summary.get("tracker_url"))


def main(argv=None) -> int:
    cfg = scanner.load_pipeline_config()
    ap = argparse.ArgumentParser(description="Local daily job scan, tracker ingest, and cover letters")
    ap.add_argument("--skip-scan", action="store_true")
    ap.add_argument("--skip-cover-letters", action="store_true")
    ap.add_argument("--min-fit", type=int, default=None)
    ap.add_argument("--max-cover-letters", type=int, default=None)
    ap.add_argument("--ollama-model")
    ap.add_argument("--job-id")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true", help="print the summary as JSON")
    args = ap.parse_args(argv)
    summary = run_pipeline(
        skip_scan=args.skip_scan,
        skip_cover_letters=args.skip_cover_letters,
        min_fit=args.min_fit if args.min_fit is not None else cfg.get("min_fit"),
        max_cover_letters=args.max_cover_letters if args.max_cover_letters is not None else cfg.get("max_cover_letters"),
        ollama_model=args.ollama_model,
        job_id=args.job_id,
        dry_run=args.dry_run,
    )
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print_summary(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
