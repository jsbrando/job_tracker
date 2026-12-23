"""Offline tests for scanner filtering, dedupe, parsers, and source isolation."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import jobstore
import scanner


REMOTE_DE = {
    "title": "Senior Data Engineer",
    "company": "Acme Data",
    "location": "Remote, United States",
    "job_type": "Full Time",
    "salary_text": "$150,000 - $180,000 / yr",
    "url": "https://example.com/jobs/senior-data-engineer",
    "source": "Greenhouse",
    "date_posted": "2026-12-20",
    "description": "We need a Senior Data Engineer with Azure, Python, SQL, and pipeline experience. Fully remote in the United States.",
}


class FilterTests(unittest.TestCase):
    def test_accepts_remote_us_data_engineer(self):
        ok, reason = scanner.passes_filters(REMOTE_DE)
        self.assertTrue(ok, reason)

    def test_rejects_banned_domain(self):
        job = dict(REMOTE_DE, url="https://www.remotenex.com/job/1")
        ok, reason = scanner.passes_filters(job)
        self.assertFalse(ok)
        self.assertIn("banned", reason)

    def test_rejects_seattle_hybrid(self):
        job = dict(REMOTE_DE, location="Seattle, WA (Hybrid)", company="Expedia",
                   description="Hybrid role in Seattle, 3 days in office.")
        ok, reason = scanner.passes_filters(job)
        self.assertFalse(ok)

    def test_allows_seattle_employer_when_fully_remote(self):
        job = dict(REMOTE_DE, company="Microsoft", location="Remote, United States")
        ok, reason = scanner.passes_filters(job)
        self.assertTrue(ok, reason)

    def test_rejects_non_us(self):
        job = dict(REMOTE_DE, location="Toronto, Canada")
        ok, reason = scanner.passes_filters(job)
        self.assertFalse(ok)

    def test_rejects_pay_below_floor(self):
        job = dict(REMOTE_DE, salary_text="$40 - $45 / hr", salary_type="hourly")
        ok, reason = scanner.passes_filters(job)
        self.assertFalse(ok)

    def test_allows_unlisted_salary_for_strong_fit(self):
        job = dict(REMOTE_DE, salary_text="", salary_type="none")
        ok, reason = scanner.passes_filters(job)
        self.assertTrue(ok, reason)

    def test_rejects_generic_software_engineer(self):
        job = dict(REMOTE_DE, title="Senior Backend Software Engineer, Core Data Platform")
        ok, reason = scanner.passes_filters(job)
        self.assertFalse(ok)

    def test_rejects_old_posting(self):
        job = dict(REMOTE_DE, date_posted="2020-01-01")
        ok, reason = scanner.passes_filters(job)
        self.assertFalse(ok)

    def test_expired_page_detected(self):
        self.assertTrue(scanner.url_looks_expired(404, ""))
        self.assertTrue(scanner.url_looks_expired(200, "This job is no longer available"))
        self.assertFalse(scanner.url_looks_expired(200, "Apply now for this Senior Data Engineer role"))

    def test_board_fit_cutoff_defaults_to_65(self):
        cfg = scanner.load_pipeline_config()
        self.assertEqual(int(cfg.get("min_board_fit") or 0), 65)
        self.assertEqual(int(cfg.get("min_fit") or 0), 85)
        low = dict(REMOTE_DE, fit=64, fit_score=64)
        high = dict(REMOTE_DE, fit=65, fit_score=65)
        ok, score = scanner.meets_board_fit(low, 65)
        self.assertFalse(ok)
        self.assertEqual(score, 64)
        ok, score = scanner.meets_board_fit(high, 65)
        self.assertTrue(ok)
        self.assertEqual(score, 65)


class ParserTests(unittest.TestCase):
    def test_linkedin_cards(self):
        html = """
        <li>
          <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/azure-data-engineer-at-acme-1234567890?trk=x">
          <h3 class="base-search-card__title">Azure Data Engineer</h3>
          <h4 class="base-search-card__subtitle"><a href="/company/acme">Acme</a></h4>
          <span class="job-search-card__location">United States</span>
          <time class="job-search-card__listdate" datetime="2026-12-21"></time>
        </li>
        """
        jobs = scanner.parse_linkedin_cards(html)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["company"], "Acme")
        self.assertEqual(jobs[0]["title"], "Azure Data Engineer")
        self.assertEqual(jobs[0]["date_posted"], "2026-12-21")
        self.assertTrue(jobs[0]["url"].startswith("https://www.linkedin.com/jobs/view/"))

    def test_dice_payload(self):
        page = (
            '{"jobList":{"data":[{"id":"abc","guid":"6a853c55-3655-468f-8e71-7fec51018810",'
            '"detailsPageUrl":"https://www.dice.com/job-detail/6a853c55-3655-468f-8e71-7fec51018810",'
            '"companyName":"Yotta Systems INC","employmentType":"Contract","postedDate":"2026-12-23T17:55:37Z",'
            '"salary":"Depends on Experience","summary":"Remote Azure data engineering","title":"Lead Azure Data Engineer",'
            '"isRemote":true}]}}'
        )
        jobs = scanner.parse_dice_page(page)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["title"], "Lead Azure Data Engineer")
        self.assertEqual(jobs[0]["company"], "Yotta Systems INC")
        self.assertEqual(jobs[0]["location"], "Remote")

    def test_greenhouse_mapping(self):
        def fake(url):
            return {"jobs": [{
                "title": "Senior Data Engineer",
                "company_name": "Databricks",
                "absolute_url": "https://boards.greenhouse.io/databricks/jobs/1",
                "location": {"name": "Remote, United States"},
                "first_published": "2026-12-18T00:00:00Z",
                "content": "<p>Azure Python SQL pipelines. Fully remote.</p>",
            }]}
        jobs = scanner.scan_greenhouse(fetcher=fake, boards={"Databricks": "databricks"})
        self.assertEqual(jobs[0]["company"], "Databricks")
        self.assertIn("Azure", jobs[0]["description"])


class IsolationAndDedupeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.saved = (jobstore.DATA_DIR, jobstore.JOBS_FILE, jobstore.STATE_FILE, jobstore.DESCRIPTIONS_DIR)
        jobstore.DATA_DIR = d
        jobstore.JOBS_FILE = d / "jobs.json"
        jobstore.STATE_FILE = d / "state.json"
        jobstore.DESCRIPTIONS_DIR = d / "descriptions"
        jobstore.ensure_data_files()

    def tearDown(self):
        jobstore.DATA_DIR, jobstore.JOBS_FILE, jobstore.STATE_FILE, jobstore.DESCRIPTIONS_DIR = self.saved
        self.tmp.cleanup()

    def test_one_source_failure_does_not_stop_scan(self):
        def boom(**kwargs):
            raise RuntimeError("board down")

        def ok_source(**kwargs):
            return [scanner.make_job(**REMOTE_DE)]

        with patch.object(scanner, "SOURCES", (("Bad", boom), ("Good", ok_source))):
            result = scanner.scan_all(verify=False, min_board_fit=0)
        self.assertEqual(len(result["jobs"]), 1)
        self.assertEqual(result["jobs"][0]["company"], "Acme Data")
        self.assertTrue(any(e["source"] == "Bad" for e in result["errors"]))

    def test_skips_already_tracked_company_title(self):
        jobstore.merge_jobs([REMOTE_DE])
        def ok_source(**kwargs):
            return [scanner.make_job(**dict(REMOTE_DE, url="https://example.com/jobs/other-url"))]
        with patch.object(scanner, "SOURCES", (("Good", ok_source),)):
            result = scanner.scan_all(verify=False, min_board_fit=0)
        self.assertEqual(result["jobs"], [])
        self.assertTrue(any(s.get("reason") == "already tracked" for s in result["skipped"]))

    def test_scan_skips_jobs_below_board_fit(self):
        def ok_source(**kwargs):
            low = scanner.make_job(**dict(REMOTE_DE, url="https://example.com/jobs/low-fit"))
            high = scanner.make_job(**dict(REMOTE_DE, company="High Fit Co",
                                           url="https://example.com/jobs/high-fit"))
            low["fit"] = low["fit_score"] = 64
            high["fit"] = high["fit_score"] = 72
            return [low, high]
        with patch.object(scanner, "SOURCES", (("Good", ok_source),)):
            result = scanner.scan_all(verify=False, min_board_fit=65)
        self.assertEqual([j["company"] for j in result["jobs"]], ["High Fit Co"])
        self.assertTrue(any("below board minimum 65" in str(s.get("reason")) for s in result["skipped"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
