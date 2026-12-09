"""Jobs without an http(s) posting link are rejected by the scan merge. Uses a temp data folder."""
import json
import tempfile
import unittest
from pathlib import Path

import jobstore


class NoLinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.saved = (jobstore.DATA_DIR, jobstore.JOBS_FILE, jobstore.STATE_FILE, jobstore.DESCRIPTIONS_DIR)
        jobstore.DATA_DIR = d
        jobstore.JOBS_FILE = d / "jobs.json"
        jobstore.STATE_FILE = d / "state.json"
        jobstore.DESCRIPTIONS_DIR = d / "descriptions"

    def tearDown(self):
        jobstore.DATA_DIR, jobstore.JOBS_FILE, jobstore.STATE_FILE, jobstore.DESCRIPTIONS_DIR = self.saved
        self.tmp.cleanup()

    def test_link_check(self):
        for good in ("https://www.dice.com/job-detail/abc", "http://example.com/job/1"):
            self.assertTrue(jobstore.has_posting_link(good), good)
        for bad in ("", None, "   ", "www.dice.com/job", "ftp://example.com/x", "https://", "javascript:alert(1)"):
            self.assertFalse(jobstore.has_posting_link(bad), bad)

    def test_merge_rejects_jobs_without_links(self):
        batch = [
            {"title": "Data Engineer", "company": "Acme", "url": "https://example.com/jobs/1"},
            {"title": "Data Architect", "company": "NoLink Co", "url": ""},
            {"title": "Analyst", "company": "NoScheme Co", "url": "www.example.com/job"},
        ]
        s = jobstore.merge_jobs(batch)
        self.assertEqual([j["company"] for j in s["added"]], ["Acme"])
        self.assertEqual(sorted(j["company"] for j in s["rejected_no_link"]), ["NoLink Co", "NoScheme Co"])
        self.assertEqual(s["total_jobs"], 1)
        jobs = json.loads(jobstore.JOBS_FILE.read_text(encoding="utf-8"))["jobs"]
        self.assertEqual(len(jobs), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
