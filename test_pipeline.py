"""Offline pipeline dry-run and ingest tests. Uses a temp data folder and mocked scan."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import jobstore
import lettergen
import pipeline
import scanner


JOB = {
    "title": "Senior Data Engineer",
    "company": "Northwind",
    "location": "Remote, United States",
    "job_type": "Full Time",
    "salary_text": "$160,000 - $190,000 / yr",
    "url": "https://example.com/jobs/northwind-de",
    "source": "Greenhouse",
    "date_posted": "2026-12-21",
    "description": "Senior Data Engineer. Azure, Python, SQL, pipelines. Fully remote in the United States.",
}


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.saved = (jobstore.DATA_DIR, jobstore.JOBS_FILE, jobstore.STATE_FILE, jobstore.DESCRIPTIONS_DIR)
        jobstore.DATA_DIR = d
        jobstore.JOBS_FILE = d / "jobs.json"
        jobstore.STATE_FILE = d / "state.json"
        jobstore.DESCRIPTIONS_DIR = d / "descriptions"
        jobstore.ensure_data_files()
        self.out = d / "letters"
        self.out.mkdir()

    def tearDown(self):
        jobstore.DATA_DIR, jobstore.JOBS_FILE, jobstore.STATE_FILE, jobstore.DESCRIPTIONS_DIR = self.saved
        self.tmp.cleanup()

    def test_dry_run_does_not_write_jobs(self):
        job = scanner.make_job(**JOB)
        job["fit"] = job["fit_score"] = 90
        scan = {"jobs": [job], "sources": [{"source": "Greenhouse", "fetched": 1, "kept": 1}],
                "errors": [], "skipped": [], "fetched": 1}
        summary = pipeline.run_pipeline(scan_result=scan, dry_run=True, skip_cover_letters=True)
        self.assertEqual(len(summary["new_jobs"]), 1)
        self.assertEqual(jobstore.load_jobs()["jobs"], [])

    def test_ingest_adds_job_and_description(self):
        job = scanner.make_job(**JOB)
        job["fit"] = job["fit_score"] = 90
        scan = {"jobs": [job], "sources": [{"source": "Greenhouse", "fetched": 1, "kept": 1}],
                "errors": [], "skipped": [], "fetched": 1}
        summary = pipeline.run_pipeline(scan_result=scan, skip_cover_letters=True)
        self.assertEqual(len(summary["new_jobs"]), 1)
        jobs = jobstore.load_jobs()["jobs"]
        self.assertEqual(len(jobs), 1)
        desc = jobstore.DESCRIPTIONS_DIR / f"{jobs[0]['id']}.txt"
        self.assertTrue(desc.is_file())
        self.assertIn("Azure", desc.read_text(encoding="utf-8"))

    def test_ingest_excludes_jobs_below_65_fit(self):
        low = scanner.make_job(**dict(JOB, url="https://example.com/jobs/low", company="Low Fit Co"))
        high = scanner.make_job(**dict(JOB, url="https://example.com/jobs/high", company="High Fit Co"))
        low["fit"] = low["fit_score"] = 64
        high["fit"] = high["fit_score"] = 65
        scan = {"jobs": [low, high], "sources": [{"source": "Greenhouse", "fetched": 2, "kept": 2}],
                "errors": [], "skipped": [], "fetched": 2}
        summary = pipeline.run_pipeline(scan_result=scan, skip_cover_letters=True)
        self.assertEqual([j["company"] for j in summary["new_jobs"]], ["High Fit Co"])
        self.assertEqual(len(summary["skipped_low_fit"]), 1)
        self.assertEqual(summary["skipped_low_fit"][0]["company"], "Low Fit Co")
        stored = jobstore.load_jobs()["jobs"]
        self.assertEqual([j["company"] for j in stored], ["High Fit Co"])

    def test_min_board_fit_override(self):
        job = scanner.make_job(**JOB)
        job["fit"] = job["fit_score"] = 60
        scan = {"jobs": [job], "sources": [{"source": "Greenhouse", "fetched": 1, "kept": 1}],
                "errors": [], "skipped": [], "fetched": 1}
        summary = pipeline.run_pipeline(scan_result=scan, skip_cover_letters=True, min_board_fit=50)
        self.assertEqual(len(summary["new_jobs"]), 1)
        self.assertEqual(summary["min_board_fit"], 50)
        self.assertEqual(summary["min_fit"], 85)

    def test_cover_letter_generation_updates_state(self):
        jobstore.merge_jobs([JOB])
        job = jobstore.load_jobs()["jobs"][0]
        jobstore.set_cl(job["id"], cl_status="pending")
        with patch.object(lettergen, "output_dir", lambda: self.out), \
             patch.object(lettergen, "ollama_models", lambda: []), \
             patch.object(lettergen, "tracker_running", lambda: False):
            summary = pipeline.run_pipeline(skip_scan=True, job_id=job["id"], min_fit=0, max_cover_letters=1)
        self.assertEqual(len(summary["cover_letters"]), 1)
        path = Path(summary["cover_letters"][0]["path"])
        self.assertTrue(path.is_file())
        mark = jobstore.load_state()["marks"][job["id"]]
        self.assertEqual(mark.get("cl_status"), "ready")
        self.assertEqual(mark.get("cl_path"), str(path))

    def test_local_mode_enabled_from_pipeline_config(self):
        import coverletter
        self.assertTrue(coverletter.local_generation_enabled())


if __name__ == "__main__":
    unittest.main(verbosity=2)
