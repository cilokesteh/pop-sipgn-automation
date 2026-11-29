import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pop_sipgn_input import (
    _format_value,
    _is_relevant_mutation_url,
    _resolve_executable_path,
    _total_patterns,
    load_work_order,
    main,
)


class WorkOrderTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def write_json(self, payload, name="work-order.json"):
        path = self.directory / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def write_raw(self, text, name="raw.json"):
        path = self.directory / name
        path.write_text(text, encoding="utf-8")
        return path

    def portion(self, category="porsi_kecil", total=800):
        return {
            "category": category,
            "total": total,
            "nutrition": {
                "energy": 450,
                "protein": 18,
                "fat": 14,
                "carbohydrate": 62,
                "fiber": 6,
            },
        }

    def valid_payload(self):
        return {
            "date": "2026-08-05",
            "batch": 1,
            "menu_name": "Test Menu",
            "menu_description": "Rice + chicken + vegetables + fruit",
            "portions": [self.portion()],
        }

    def assert_invalid(self, payload, pattern):
        with self.assertRaisesRegex(ValueError, pattern):
            load_work_order(self.write_json(payload))

    def test_load_and_total(self):
        order = load_work_order(self.write_json(self.valid_payload()))
        self.assertEqual(order.total_portions, 800)
        self.assertEqual(order.portions[0].category, "porsi_kecil")
        self.assertEqual(order.date, "2026-08-05")

    def test_total_sums_every_category(self):
        payload = self.valid_payload()
        payload["portions"].append(self.portion("porsi_besar", 1200))
        order = load_work_order(self.write_json(payload))
        self.assertEqual(order.total_portions, 2000)

    def test_duplicate_category_is_rejected(self):
        payload = self.valid_payload()
        payload["portions"].append(self.portion())
        self.assert_invalid(payload, "Duplicate category")

    def test_unknown_category_is_rejected(self):
        payload = self.valid_payload()
        payload["portions"][0]["category"] = "lansia"
        self.assert_invalid(payload, "category must be one of")

    def test_invalid_batch_is_rejected(self):
        payload = self.valid_payload()
        payload["batch"] = 11
        self.assert_invalid(payload, "batch")

    def test_fractional_batch_is_rejected(self):
        payload = self.valid_payload()
        payload["batch"] = 2.5
        self.assert_invalid(payload, "whole number")

    def test_boolean_batch_is_rejected(self):
        payload = self.valid_payload()
        payload["batch"] = True
        self.assert_invalid(payload, "batch must be numeric")

    def test_impossible_calendar_date_is_rejected(self):
        payload = self.valid_payload()
        payload["date"] = "2026-02-31"
        self.assert_invalid(payload, "real calendar date")

    def test_non_string_date_is_rejected(self):
        payload = self.valid_payload()
        payload["date"] = 20260805
        self.assert_invalid(payload, "YYYY-MM-DD")

    def test_empty_menu_name_is_rejected(self):
        payload = self.valid_payload()
        payload["menu_name"] = "   "
        self.assert_invalid(payload, "menu_name cannot be empty")

    def test_empty_menu_description_is_rejected(self):
        payload = self.valid_payload()
        payload["menu_description"] = ""
        self.assert_invalid(payload, "menu_description cannot be empty")

    def test_negative_nutrition_is_rejected(self):
        payload = self.valid_payload()
        payload["portions"][0]["nutrition"]["protein"] = -1
        self.assert_invalid(payload, "cannot be negative")

    def test_missing_nutrition_value_is_rejected(self):
        payload = self.valid_payload()
        del payload["portions"][0]["nutrition"]["fiber"]
        self.assert_invalid(payload, "fiber must be numeric")

    def test_non_finite_nutrition_is_rejected(self):
        payload = self.valid_payload()
        payload["portions"][0]["nutrition"]["energy"] = float("nan")
        self.assert_invalid(payload, "finite number")

    def test_zero_total_is_rejected(self):
        payload = self.valid_payload()
        payload["portions"][0]["total"] = 0
        self.assert_invalid(payload, "greater than zero")

    def test_fractional_total_is_rejected(self):
        payload = self.valid_payload()
        payload["portions"][0]["total"] = 800.5
        self.assert_invalid(payload, "whole number")

    def test_fractional_nutrition_is_accepted(self):
        payload = self.valid_payload()
        payload["portions"][0]["nutrition"]["protein"] = 18.5
        order = load_work_order(self.write_json(payload))
        self.assertEqual(order.portions[0].protein, 18.5)

    def test_non_object_root_is_rejected(self):
        path = self.write_raw("[]")
        with self.assertRaisesRegex(ValueError, "must be a JSON object"):
            load_work_order(path)

    def test_portion_must_be_an_object(self):
        path = self.write_raw(
            json.dumps(
                {
                    "date": "2026-08-05",
                    "batch": 1,
                    "menu_name": "Test Menu",
                    "menu_description": "Rice + chicken",
                    "portions": ["porsi_kecil"],
                }
            )
        )
        with self.assertRaisesRegex(ValueError, "portions\\[0\\] must be an object"):
            load_work_order(path)

    def test_missing_file_reports_an_error(self):
        with self.assertRaisesRegex(ValueError, "not found"):
            load_work_order(self.directory / "absent.json")

    def test_broken_json_reports_an_error(self):
        path = self.write_raw("{not json")
        with self.assertRaisesRegex(ValueError, "not valid JSON"):
            load_work_order(path)


class FormatValueTests(unittest.TestCase):
    def test_whole_numbers_lose_the_decimal_point(self):
        self.assertEqual(_format_value(450.0), "450")
        self.assertEqual(_format_value(0), "0")

    def test_fractions_keep_their_digits(self):
        self.assertEqual(_format_value(18.5), "18.5")
        self.assertEqual(_format_value(6.25), "6.25")


class TotalPatternTests(unittest.TestCase):
    def matches(self, total, text):
        return any(pattern.search(text) for pattern in _total_patterns(total))

    def test_matches_plain_and_grouped_totals(self):
        self.assertTrue(self.matches(2000, "Total 2000 porsi"))
        self.assertTrue(self.matches(2000, "2.000 porsi"))
        self.assertTrue(self.matches(2000, "Total: 2.000"))
        self.assertTrue(self.matches(800, "800 porsi"))

    def test_rejects_longer_numbers(self):
        self.assertFalse(self.matches(2000, "12.000 porsi"))
        self.assertFalse(self.matches(2000, "20000 porsi"))
        self.assertFalse(self.matches(200, "1200 porsi"))


class HelpersTests(unittest.TestCase):
    def test_mutation_url_filter_ignores_analytics_and_other_domains(self):
        page_url = "https://pop-sipgn.bgn.go.id/cooking/new"
        self.assertTrue(_is_relevant_mutation_url("https://pop-sipgn.bgn.go.id/api/wo", page_url))
        self.assertTrue(_is_relevant_mutation_url("https://api.bgn.go.id/v1/cooking", page_url))
        self.assertFalse(_is_relevant_mutation_url("https://pop-sipgn.bgn.go.id/cdn-cgi/rum", page_url))
        self.assertFalse(_is_relevant_mutation_url("https://www.google-analytics.com/g/collect", page_url))
        self.assertFalse(_is_relevant_mutation_url("https://other.go.id/api/wo", page_url))

    def test_login_does_not_require_data_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_data = Path(tmp) / "missing.json"
            profile_dir = Path(tmp) / "profile"
            with patch("pop_sipgn_input.login") as mocked_login:
                code = main(["--login", "--data", str(missing_data), "--profile", str(profile_dir)])
            self.assertEqual(code, 0)
            mocked_login.assert_called_once_with(profile_dir, executable_path=None)

    def test_resolve_executable_path_checks_explicit_and_cache_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "nope"
            pw = SimpleNamespace(chromium=SimpleNamespace(executable_path=str(missing)))
            with self.assertRaisesRegex(ValueError, "Browser executable not found"):
                _resolve_executable_path(pw, missing)

            cache = root / ".cache" / "ms-playwright" / "chromium-1248" / "chrome-linux64"
            cache.mkdir(parents=True)
            chrome = cache / "chrome"
            chrome.write_text("", encoding="utf-8")
            with patch("pop_sipgn_input.Path.home", return_value=root):
                self.assertEqual(_resolve_executable_path(pw), str(chrome))


if __name__ == "__main__":
    unittest.main()
