"""Offline tests for cover-letter rules, sanitizer, template fallback, and docx output."""
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import lettergen


JOB = {
    "id": "abc123",
    "title": "Senior Data Engineer",
    "company": "Acme",
    "location": "Remote",
    "fit": 90,
}
DESC = "We use Azure Data Factory, Python, SQL, and Databricks. Fully remote."


class SanitizeTests(unittest.TestCase):
    def test_strips_banned_phrases_and_certs(self):
        raw = (
            "I am excited to apply for this role. I hold DP-203 and DP-600. "
            "I worked on NGP and GDPR onboarding with stream data — and Cosmos/SCOPE. "
            "Jason Brandolini is a strong engineer."
        )
        clean = lettergen.sanitize_letter(raw, JOB, DESC)
        self.assertNotRegex(clean, r"(?i)excited to apply")
        self.assertNotRegex(clean, r"DP-?203")
        self.assertNotIn("NGP", clean)
        self.assertNotRegex(clean, r"(?i)GDPR onboarding")
        self.assertNotRegex(clean, r"(?i)stream data")
        self.assertIn("streaming data", clean)
        self.assertIn("Microsoft's internal exabyte-scale analytics platform", clean)
        self.assertIn("20+", clean)
        self.assertIn("Sincerely", clean)
        self.assertIn("Jason Brandolini", clean)

    def test_template_passes_validator(self):
        text = lettergen.sanitize_letter(lettergen.template_letter(JOB, DESC), JOB, DESC)
        self.assertEqual(lettergen.validate_letter(text), [])
        self.assertIn("petabyte", text)
        self.assertIn("250 pipelines", text)
        self.assertIn("Databricks", text)
        self.assertIn("transfers readily", text)

    def test_partner_framing(self):
        text = lettergen.template_letter(dict(JOB, company="Avanade"), DESC)
        self.assertIn("client delivery", text.lower())


class GenerationTests(unittest.TestCase):
    def test_ollama_success(self):
        letter = lettergen.template_letter(JOB, DESC)

        def fake_models():
            return ["huihui_ai/qwen2.5-abliterate:32b"]

        def fake_chat(prompt, model, base_url=None, timeout=180):
            self.assertIn("petabyte", prompt)
            self.assertIn("DP-900", prompt)  # rule is in the prompt as a prohibition
            return letter

        with patch.object(lettergen, "ollama_models", fake_models), \
             patch.object(lettergen, "call_ollama", fake_chat):
            text, engine = lettergen.generate_letter_text(JOB, DESC)
        self.assertTrue(engine.startswith("ollama:"))
        self.assertEqual(lettergen.validate_letter(text), [])

    def test_falls_back_to_template_when_ollama_down(self):
        with patch.object(lettergen, "ollama_models", lambda: []), \
             patch.dict("os.environ", {"OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "", "GEMINI_API_KEY": ""}, clear=False):
            text, engine = lettergen.generate_letter_text(JOB, DESC, allow_cloud=False)
        self.assertEqual(engine, "template")
        self.assertEqual(lettergen.validate_letter(text), [])

    def test_docx_is_valid_zip_with_document_xml(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / lettergen.letter_filename("Acme & Co", "Senior Data Engineer")
            lettergen.write_docx(path, "Hello\n\nSincerely,\nJason Brandolini\n")
            self.assertTrue(path.is_file())
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8")
            self.assertIn("Jason Brandolini", xml)
            self.assertIn("Hello", xml)

    def test_filename_strips_windows_chars(self):
        name = lettergen.letter_filename('Acme: West', 'Data/Engineer?')
        for ch in '<>:"/\\|?*':
            self.assertNotIn(ch, name)
        self.assertTrue(name.endswith(".docx"))
        self.assertIn("Brandolini", name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
