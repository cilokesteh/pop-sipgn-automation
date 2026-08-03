import json
import tempfile
import unittest
from pathlib import Path

from pop_sipgn_input import load_work_order


class WorkOrderTests(unittest.TestCase):
    def write_json(self, payload):
        handle = tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False)
        json.dump(payload, handle)
        handle.close()
        return Path(handle.name)

    def valid_payload(self):
        return {
            "date": "2026-08-05",
            "batch": 1,
            "menu_name": "Test Menu",
            "menu_description": "Rice + chicken + vegetables + fruit",
            "portions": [
                {
                    "category": "porsi_kecil",
                    "total": 800,
                    "nutrition": {
                        "energy": 450,
                        "protein": 18,
                        "fat": 14,
                        "carbohydrate": 62,
                        "fiber": 6,
                    },
                }
            ],
        }

    def test_load_and_total(self):
        order = load_work_order(self.write_json(self.valid_payload()))
        self.assertEqual(order.total_portions, 800)
        self.assertEqual(order.portions[0].category, "porsi_kecil")

    def test_duplicate_category_is_rejected(self):
        payload = self.valid_payload()
        payload["portions"].append(dict(payload["portions"][0]))
        with self.assertRaisesRegex(ValueError, "Duplicate category"):
            load_work_order(self.write_json(payload))

    def test_invalid_batch_is_rejected(self):
        payload = self.valid_payload()
        payload["batch"] = 11
        with self.assertRaisesRegex(ValueError, "batch"):
            load_work_order(self.write_json(payload))

    def test_negative_nutrition_is_rejected(self):
        payload = self.valid_payload()
        payload["portions"][0]["nutrition"]["protein"] = -1
        with self.assertRaisesRegex(ValueError, "cannot be negative"):
            load_work_order(self.write_json(payload))


if __name__ == "__main__":
    unittest.main()
