"""Add a batch of newly scanned jobs to data/jobs.json.

Jobs already in jobs.json are skipped (dedupe), and jobs Jason marked Ignored
are never re-added. Jobs without an http(s) posting link are rejected. Existing job records are not modified.

Each new job is scored for Fit. Give a job a "description" (the posting text) or a
"description_file" (path to a text file) so the skills part can be scored; the text is
saved in data/descriptions/. Without one, the skills part gets a neutral score.

Usage:
  python add_jobs.py path\\to\\new_jobs.json          # a list of jobs, or {"jobs": [...]}
  python add_jobs.py new_jobs.json --scan-date 2026-12-10
  type new_jobs.json | python add_jobs.py -          # read from stdin

From Python:
  from jobstore import merge_jobs
  summary = merge_jobs([...])
"""
from __future__ import annotations

import argparse
import json
import sys

import jobstore


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Merge new jobs into data/jobs.json (dedupe, skip ignored)")
    ap.add_argument("input", help="JSON file with new jobs, or - for stdin")
    ap.add_argument("--scan-date", help="YYYY-MM-DD used when a job has no date_scanned (default: today)")
    args = ap.parse_args(argv)

    try:
        if args.input == "-":
            batch = json.loads(sys.stdin.read())
        else:
            batch = jobstore.read_json(jobstore.Path(args.input), None)
            if batch is None:
                print(f"Input file not found or empty: {args.input}")
                return 1
    except ValueError as e:
        print(f"Could not parse input JSON: {e}")
        return 1

    try:
        s = jobstore.merge_jobs(batch, scan_date=args.scan_date)
    except ValueError as e:
        print(f"Error: {e}")
        return 1

    print(f"Added:            {len(s['added'])}")
    for j in s["added"]:
        print(f"  + {j['title']} | {j['company']} ({j['id']})")
    print(f"Skipped (already tracked): {len(s['skipped_existing'])}")
    for j in s["skipped_existing"]:
        print(f"  = {j['title']} | {j['company']} ({j['id']})")
    print(f"Skipped (ignored by you):  {len(s['skipped_ignored'])}")
    for j in s["skipped_ignored"]:
        print(f"  x {j['title']} | {j['company']} ({j['id']})")
    if s.get("rejected_no_link"):
        print(f"Rejected (no posting link): {len(s['rejected_no_link'])}")
        for j in s["rejected_no_link"]:
            shown = f" url={j['url']!r}" if j.get("url") else ""
            print(f"  ! {j['title']} | {j['company']}: rejected, no http(s) posting link{shown}")
    if s["errors"]:
        print(f"Errors:           {len(s['errors'])}")
        for e in s["errors"]:
            print(f"  ! item {e['index']}: {e['error']}")
    print(f"Total jobs in tracker: {s['total_jobs']}")
    return 0 if not s["errors"] else 2


if __name__ == "__main__":
    sys.exit(main())
