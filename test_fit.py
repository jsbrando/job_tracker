"""Tests for Fit skill credit: transferable skills keep your own rating plus a modest bonus,
and unrated tools (dbt, Kubernetes, Golang, Prometheus, Airflow) count as gaps.

Run:  python test_fit.py
"""
import unittest

import fit

SOLACE = """About the Role
We are looking for a Data Engineer.

WHAT YOU'LL DO
 - Design, build, and optimize scalable data pipelines using Airflow, Python, dbt, and Snowflake.
 - Manage and evolve our cloud infrastructure (AWS/GCP) using Terraform.

WHAT YOU BRING TO THE TABLE
 - Strong Python Proficiency: modular, testable Python code.
 - Advanced SQL & Snowflake: deep expertise in SQL and cloud data warehousing.
 - Orchestration Mastery: complex workflows using Airflow (or similar tools).
 - Infrastructure Mindset: Terraform and cloud services (AWS or GCP).

BONUS POINTS
 - dbt Expertise: Experience using dbt to manage transformations.
 - Containerization: Experience with Docker and Kubernetes.
"""

CROWDSTRIKE = """ About the Role:
We are looking for a highly technical, hands-on Engineer with experience with Kubernetes and Prometheus.
 What You'll Do:
 Design and implement scalable hybrid multi-cloud Kubernetes platform solutions
 What You'll Need:
 5+ years of Kubernetes experience including management of clusters with thousands of nodes
 Prometheus
 Thanos
 Alertmanager
 Golang
 Experience operating in clouds: AWS, GCP, OCI
 Familiarity and ability to manage on call shifts
 Bonus Points:
 Experience writing Kubernetes operators
"""


class SkillCreditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = fit.Settings()

    def skills(self, text):
        _, _, matched, notes = fit.score_skills(self.s, text)
        return {m["skill"]: m for m in matched}, notes

    def own(self, sid):
        return self.s.rating(self.s.by_id[sid], None)[0]

    def test_rated_transferable_skill_keeps_own_rating_plus_small_bonus(self):
        m, _ = self.skills("Requirements\nExperience with AWS and Snowflake.\n")
        for label, sid in (("AWS", "aws"), ("Snowflake", "snowflake")):
            own = self.own(sid)
            self.assertGreaterEqual(m[label]["rating"], own, label)
            self.assertLessEqual(m[label]["rating"], own + fit.TRANSFER_BONUS_MAX, label)

    def test_zero_rated_and_unrated_skills_are_gaps(self):
        m, notes = self.skills("Requirements\nGCP, dbt, Kubernetes, Golang and Prometheus.\n")
        self.assertEqual(m["GCP / BigQuery"]["rating"], 0.0)
        for label in ("dbt", "Kubernetes", "Golang", "Prometheus"):
            self.assertEqual(m[label]["rating"], 0.0, label)
            self.assertEqual(m[label]["origin"], "level:absent", label)
        missing = " ".join(notes)
        for label in ("GCP / BigQuery", "dbt", "Kubernetes", "Golang", "Prometheus"):
            self.assertIn(label, missing)

    def test_airflow_only_orchestration_is_a_gap(self):
        m, _ = self.skills("Requirements\nBuild pipelines with Airflow.\n")
        self.assertEqual(m["Data orchestration"]["rating"], 0.0)
        m, _ = self.skills("Requirements\nPipeline orchestration with ADF or Airflow.\n")
        self.assertEqual(m["Data orchestration"]["rating"], self.own("orchestration"))

    def test_solace_data_engineer(self):
        m, _ = self.skills(SOLACE)
        self.assertEqual(m["dbt"]["rating"], 0.0)
        self.assertEqual(m["GCP / BigQuery"]["rating"], 0.0)
        self.assertLessEqual(m["AWS"]["rating"], self.own("aws") + fit.TRANSFER_BONUS_MAX)
        self.assertLessEqual(m["Snowflake"]["rating"], self.own("snowflake") + fit.TRANSFER_BONUS_MAX)
        score, bd = fit.score_job({"id": "test-solace", "title": "Data Engineer", "company": "Solace",
                                   "location": "Remote", "job_type": "Full time",
                                   "salary_text": "$145,000 - $195,000"}, SOLACE, self.s, fit.Geo(self.s))
        self.assertLess(score, 93)   # was 93 when AWS/GCP/Snowflake/dbt/Airflow got near-full credit

    def test_crowdstrike_kubernetes_platform_engineer(self):
        m, notes = self.skills(CROWDSTRIKE)
        for label in ("Kubernetes", "Golang", "Prometheus"):
            self.assertEqual(m[label]["rating"], 0.0, label)
        self.assertEqual(m["GCP / BigQuery"]["rating"], 0.0)
        self.assertIn("Kubernetes", " ".join(notes))
        score, bd = fit.score_job({"id": "test-crowdstrike", "title": "Sr. Platform Engineer - Kubernetes (Remote)",
                                   "company": "CrowdStrike", "location": "Remote", "job_type": "Full time",
                                   "salary_text": "$140,000 - $220,000"}, CROWDSTRIKE, self.s, fit.Geo(self.s))
        self.assertLess(score, 80)   # was 95


if __name__ == "__main__":
    unittest.main(verbosity=2)
