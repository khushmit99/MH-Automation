"""
tests/test_bns_validation.py
Mandatory tests for MH-Automation BNS Validation System (website + PDF).
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pdf_validator.bns_validator import BNSValidator, normalize_digits, compare_website_and_pdf
from scraper.section_filter import SectionFilter


class TestMandatoryBNSValidation(unittest.TestCase):
    def setUp(self):
        self.validator = BNSValidator(
            target_sections=["281", "125(a)", "106(1)", "324"],
            mode="bns",
        )
        self.web_filter = SectionFilter("config/section_criteria.json")

    def test_01_281_bns_valid(self):
        res = self.validator.validate_text("Sections: 281 BNS - Rash Driving")
        self.assertTrue(res["valid"])
        self.assertEqual(res["status"], "VALID")
        self.assertIn("281", res["target_sections_found"])

    def test_02_125a_bns_valid(self):
        for fmt in ["125(a) BNS", "125 (a) B.N.S.", "125a BNS"]:
            res = self.validator.validate_text(f"Under Section {fmt}")
            self.assertTrue(res["valid"], f"Failed for {fmt}: {res}")
            self.assertEqual(res["status"], "VALID")
            self.assertIn("125(a)", res["target_sections_found"])

    def test_03_106_1_bns_valid(self):
        for fmt in ["106(1) BNS", "106 (1) BNS", "106 1 BNS"]:
            res = self.validator.validate_text(f"Sections: {fmt}")
            self.assertTrue(res["valid"], f"Failed for {fmt}: {res}")
            self.assertEqual(res["status"], "VALID")
            self.assertIn("106(1)", res["target_sections_found"])

    def test_04_324_bns_valid(self):
        res = self.validator.validate_text("BNS 2023 - 324")
        self.assertTrue(res["valid"])
        self.assertEqual(res["status"], "VALID")
        self.assertIn("324", res["target_sections_found"])

    def test_05_281_ipc_invalid(self):
        res = self.validator.validate_text("Sections: 281 IPC")
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "INVALID")
        self.assertEqual(res["target_sections_found"], [])

    def test_06_125a_ipc_invalid(self):
        res = self.validator.validate_text("Sections: 125(a) IPC")
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "INVALID")

    def test_07_106_1_ipc_invalid(self):
        res = self.validator.validate_text("Sections: 106(1) I.P.C.")
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "INVALID")

    def test_08_324_ipc_invalid(self):
        res = self.validator.validate_text("भारतीय दंड संहिता १८६० - ३२३,३२४,३४,५०४,५०६ ;")
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "INVALID")
        self.assertEqual(res["act_identified"], "IPC")

    def test_09_missing_act_review_required(self):
        res = self.validator.validate_text("Sections: 281, 125(a)")
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "REVIEW_REQUIRED")
        self.assertEqual(res["act_identified"], "UNKNOWN")

    def test_10_multiple_target_bns_sections_valid(self):
        text = "Page 1: Bharatiya Nyaya Sanhita 2023 - 281, 125(a)\nPage 2: 106(1) BNS"
        res = self.validator.validate_text(text)
        self.assertTrue(res["valid"])
        self.assertEqual(res["status"], "VALID")
        self.assertEqual(set(res["target_sections_found"]), {"281", "125(a)", "106(1)"})

    def test_11_hindi_devanagari_digits_normalized(self):
        raw = "भारतीय न्याय संहिता २०२३ - २८१, १०६(१)"
        self.assertEqual(normalize_digits(raw), "भारतीय न्याय संहिता 2023 - 281, 106(1)")
        res = self.validator.validate_text(raw)
        self.assertTrue(res["valid"])
        self.assertEqual(res["status"], "VALID")
        self.assertEqual(res["original_text"], raw)
        self.assertEqual(res["normalized_text"], "भारतीय न्याय संहिता 2023 - 281, 106(1)")
        self.assertEqual(set(res["target_sections_found"]), {"281", "106(1)"})

    def test_12_additional_unrelated_sections_with_target_bns_valid(self):
        text = "BNS 2023 - 115(2), 281, 351(2), 352 ; MV Act 1988 - 184 ;"
        res = self.validator.validate_text(text)
        self.assertTrue(res["valid"])
        self.assertEqual(res["status"], "VALID")
        self.assertEqual(res["target_sections_found"], ["281"])

    def test_13_missing_or_unreadable_pdf_failed(self):
        res_missing = self.validator.validate_pdf("nonexistent_file_12345.pdf")
        self.assertFalse(res_missing["valid"])
        self.assertEqual(res_missing["status"], "FAILED")

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tf.write(b"<html><body>Error 500</body></html>")
            bad_path = tf.name
        try:
            res_bad = self.validator.validate_pdf(bad_path)
            self.assertFalse(res_bad["valid"])
            self.assertEqual(res_bad["status"], "FAILED")
        finally:
            os.remove(bad_path)

    def test_website_section_filter_ipc_vs_bns(self):
        # Maharashtra real IPC string must be NO_MATCH (not MATCH!)
        ev_ipc = self.web_filter.evaluate("भारतीय दंड संहिता १८६० - ३२३,३२४,३४,५०४,५०६ ;")
        self.assertEqual(ev_ipc["match_status"], "NO_MATCH")
        self.assertFalse(ev_ipc["download_eligible"])
        self.assertEqual(ev_ipc["identified_act"], "IPC")

        # Maharashtra BNS string must be MATCH
        ev_bns = self.web_filter.evaluate("भारतीय न्याय संहिता २०२३ - २८१, १२५(a) ;")
        self.assertEqual(ev_bns["match_status"], "MATCH")
        self.assertTrue(ev_bns["download_eligible"])
        self.assertEqual(ev_bns["identified_act"], "BNS")

        # Missing Act -> REVIEW_REQUIRED
        ev_unk = self.web_filter.evaluate("281, 125(a)")
        self.assertEqual(ev_unk["match_status"], "REVIEW_REQUIRED")
        self.assertFalse(ev_unk["download_eligible"])

    def test_secondary_verification_conflict(self):
        pdf_res = self.validator.validate_text("Sections: 281 BNS")
        conflict = compare_website_and_pdf(["324"], pdf_res)
        self.assertEqual(conflict["status"], "REVIEW_REQUIRED")
        self.assertFalse(conflict["valid"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
