import re
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pop_sipgn_input import (
    Portion,
    WorkOrder,
    _ensure_cards,
    _fill_portion_card,
    _save_button,
    _verify_displayed_total,
    fill_form,
    submit_form,
)


class FakeLocator:
    def __init__(self, items=None):
        self._items = list(items or [])

    def count(self):
        return len(self._items)

    @property
    def first(self):
        return self._items[0] if self._items else FakeNode("")

    @property
    def last(self):
        return self._items[-1] if self._items else FakeNode("")

    def nth(self, index):
        return self._items[index]

    def filter(self, has_text=None, has=None):
        return self

    def locator(self, selector):
        return FakeLocator()


class FakeNode:
    def __init__(self, text="", value="", visible=True, inside_card=False, on_click=None):
        self._text = text
        self._value = value
        self._visible = visible
        self._inside_card = inside_card
        self._on_click = on_click
        self.filled_history = []
        self.clicked = 0

    def count(self):
        return 1

    @property
    def first(self):
        return self

    def inner_text(self):
        return self._text

    def input_value(self):
        return self._value

    def fill(self, value):
        self._value = str(value)
        self.filled_history.append(str(value))

    def click(self):
        self.clicked += 1
        if self._on_click:
            self._on_click()

    def is_visible(self):
        return self._visible

    def evaluate(self, script):
        return self._inside_card

    def locator(self, selector):
        return FakeLocator()

    def wait_for(self, state="visible", timeout=2000):
        return None


class FakeCard:
    def __init__(self, label_map=None, numbers=None, category_text="Pilih Kategori"):
        self.label_map = dict(label_map or {})
        self.numbers = list(numbers or [])
        self.category_text = category_text
        self.select_calls = []

    def locator(self, selector):
        if selector == 'input[type="number"]':
            return FakeLocator(self.numbers)
        return FakeLocator()

    def get_by_label(self, pattern):
        for label_text, node in self.label_map.items():
            if isinstance(pattern, re.Pattern):
                if pattern.search(label_text):
                    return FakeLocator([node])
            elif pattern.lower() in label_text.lower():
                return FakeLocator([node])
        return FakeLocator()

    def get_by_role(self, role, name=None):
        if role == "combobox":
            return FakeLocator([FakeNode(self.category_text)])
        return FakeLocator()

    def get_by_text(self, pattern):
        if isinstance(pattern, re.Pattern) and pattern.search(self.category_text):
            return FakeLocator([FakeNode(self.category_text)])
        return FakeLocator()


class FakePage:
    def __init__(self, url="https://pop-sipgn.bgn.go.id/cooking/new"):
        self.url = url
        self._listeners = {}
        self.labels = {}
        self.buttons = []
        self.text_nodes = []
        self.error_nodes = []
        self.options = {}
        self.batch_node = FakeNode(value="1")

    def goto(self, url, wait_until="domcontentloaded", timeout=60_000):
        self.url = url

    def wait_for_timeout(self, ms):
        return None

    def on(self, event, callback):
        self._listeners.setdefault(event, []).append(callback)

    def remove_listener(self, event, callback):
        if event in self._listeners and callback in self._listeners[event]:
            self._listeners[event].remove(callback)

    def emit_response(self, status, url, method="POST"):
        resp = SimpleNamespace(
            status=status,
            url=url,
            request=SimpleNamespace(method=method),
        )
        for cb in list(self._listeners.get("response", [])):
            cb(resp)

    def get_by_label(self, pattern, exact=False):
        for label_text, node in self.labels.items():
            if isinstance(pattern, re.Pattern):
                if pattern.search(label_text):
                    return FakeLocator([node])
            elif pattern.lower() in label_text.lower():
                return FakeLocator([node])
        return FakeLocator()

    def get_by_role(self, role, name=None):
        if role == "button":
            matched = [
                btn
                for btn in self.buttons
                if name is None or (name.search(btn.inner_text()) if isinstance(name, re.Pattern) else name == btn.inner_text())
            ]
            return FakeLocator(matched)
        if role == "option":
            matched = []
            for text, node in self.options.items():
                if name is None or (name.search(text) if isinstance(name, re.Pattern) else name == text):
                    matched.append(node)
            return FakeLocator(matched)
        return FakeLocator()

    def get_by_text(self, pattern):
        matched = []
        for node in self.text_nodes:
            if isinstance(pattern, re.Pattern):
                if pattern.search(node.inner_text()):
                    matched.append(node)
            elif pattern in node.inner_text():
                matched.append(node)
        return FakeLocator(matched)

    def locator(self, selector):
        if "text-red" in selector or "[role=alert]" in selector:
            return FakeLocator(self.error_nodes)
        return FakeLocator()


class FormFlowTests(unittest.TestCase):
    def sample_order(self):
        return WorkOrder(
            date="2026-08-05",
            batch=1,
            menu_name="Nasi Ayam Kecap",
            menu_description="Nasi + ayam kecap + sayur + buah",
            portions=(
                Portion("porsi_kecil", 800, 450.0, 18.0, 14.0, 62.0, 6.0),
                Portion("porsi_besar", 1200, 650.0, 24.5, 19.0, 88.0, 8.0),
            ),
        )

    def test_ensure_cards_does_not_add_extra_when_already_enough(self):
        page = FakePage()
        add_btn = FakeNode("Tambah Kategori")
        page.buttons.append(add_btn)
        existing = [FakeCard(), FakeCard()]
        with patch("pop_sipgn_input._portion_cards", return_value=existing):
            cards = _ensure_cards(page, 2)
        self.assertEqual(len(cards), 2)
        self.assertEqual(add_btn.clicked, 0)

    def test_ensure_cards_rejects_excess_cards(self):
        page = FakePage()
        with patch("pop_sipgn_input._portion_cards", return_value=[FakeCard(), FakeCard(), FakeCard()]):
            with self.assertRaisesRegex(RuntimeError, "remove the extra cards"):
                _ensure_cards(page, 2)

    def test_fill_portion_card_matches_by_label_even_when_dom_order_differs(self):
        page = FakePage()
        # Deliberately reverse the numeric input order compared to CARD_FIELDS.
        fiber = FakeNode()
        carbs = FakeNode()
        fat = FakeNode()
        protein = FakeNode()
        energy = FakeNode()
        total = FakeNode()
        card = FakeCard(
            label_map={
                "Serat (g)": fiber,
                "Karbohidrat (g)": carbs,
                "Lemak (g)": fat,
                "Protein (g)": protein,
                "Energi (kkal)": energy,
                "Total Porsi": total,
            },
            numbers=[fiber, carbs, fat, protein, energy, total],
        )
        portion = Portion("porsi_kecil", 800, 450.0, 18.5, 14.0, 62.0, 6.0)
        _fill_portion_card(page, card, portion)
        self.assertEqual(total.input_value(), "800")
        self.assertEqual(energy.input_value(), "450")
        self.assertEqual(protein.input_value(), "18.5")
        self.assertEqual(fat.input_value(), "14")
        self.assertEqual(carbs.input_value(), "62")
        self.assertEqual(fiber.input_value(), "6")

    def test_verify_displayed_total_rejects_inside_card_and_oversized_numbers(self):
        page = FakePage()
        page.text_nodes = [
            FakeNode("12000 porsi", inside_card=False),
            FakeNode("2000 porsi", inside_card=True),
        ]
        with self.assertRaisesRegex(RuntimeError, "does not display the expected total of 2000"):
            with patch("pop_sipgn_input.TOTAL_SETTLE_MS", 0):
                _verify_displayed_total(page, 2000)

        page.text_nodes.append(FakeNode("Total: 2.000", inside_card=False))
        _verify_displayed_total(page, 2000)

    def test_save_button_skips_simpan_draft(self):
        page = FakePage()
        draft = FakeNode("Simpan Draft")
        save = FakeNode("Simpan")
        page.buttons = [draft, save]
        self.assertIs(_save_button(page), save)

    def test_submit_form_rejects_noop_and_analytics_only(self):
        page = FakePage()
        btn = FakeNode(
            "Simpan",
            on_click=lambda: page.emit_response(204, "https://www.google-analytics.com/g/collect"),
        )
        page.buttons = [btn]
        with patch("pop_sipgn_input.SUBMIT_GRACE_MS", 0), patch("pop_sipgn_input.POLL_INTERVAL_MS", 1):
            with self.assertRaisesRegex(RuntimeError, "Save could not be confirmed"):
                submit_form(page, timeout_ms=20)

    def test_submit_form_rejects_form_validation_error_after_analytics_only(self):
        page = FakePage()
        page.error_nodes = [FakeNode("Menu wajib diisi")]
        btn = FakeNode(
            "Simpan",
            on_click=lambda: page.emit_response(204, "https://www.google-analytics.com/g/collect"),
        )
        page.buttons = [btn]
        with patch("pop_sipgn_input.SUBMIT_GRACE_MS", 0), patch("pop_sipgn_input.POLL_INTERVAL_MS", 1):
            with self.assertRaisesRegex(RuntimeError, "Save was rejected by the form: Menu wajib diisi"):
                submit_form(page, timeout_ms=50)

    def test_submit_form_rejects_server_500_even_after_200(self):
        page = FakePage()

        def click_action():
            page.emit_response(200, "https://pop-sipgn.bgn.go.id/api/draft")
            page.emit_response(500, "https://pop-sipgn.bgn.go.id/api/work-orders")

        page.buttons = [FakeNode("Simpan", on_click=click_action)]
        with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
            submit_form(page, timeout_ms=200)

    def test_submit_form_accepts_same_origin_post_201(self):
        page = FakePage()
        page.buttons = [
            FakeNode(
                "Simpan",
                on_click=lambda: page.emit_response(201, "https://pop-sipgn.bgn.go.id/api/work-orders"),
            )
        ]
        final_url, status, evidence = submit_form(page, timeout_ms=200)
        self.assertEqual(status, 201)
        self.assertEqual(final_url, "https://pop-sipgn.bgn.go.id/cooking/new")
        self.assertIn("HTTP 201", evidence)

    def test_fill_form_populates_all_fields_end_to_end_on_fake_page(self):
        page = FakePage()
        date_inp = FakeNode()
        batch_inp = FakeNode()
        menu_inp = FakeNode()
        desc_inp = FakeNode()
        page.labels = {
            "Tanggal Menerima MBG": date_inp,
            "Batch": batch_inp,
            "Nama Menu": menu_inp,
            "Komposisi Menu": desc_inp,
        }

        def make_card():
            fields = {
                "Total": FakeNode(),
                "Energi": FakeNode(),
                "Protein": FakeNode(),
                "Lemak": FakeNode(),
                "Karbohidrat": FakeNode(),
                "Serat": FakeNode(),
            }
            return FakeCard(label_map=fields, numbers=list(fields.values()))

        cards = [make_card(), make_card()]

        def choose_category(p, card, label):
            card.category_text = label

        page.text_nodes = [FakeNode("Total 2.000 porsi", inside_card=False)]

        with patch("pop_sipgn_input._portion_cards", return_value=cards), patch(
            "pop_sipgn_input._choose_category", side_effect=choose_category
        ):
            fill_form(page, self.sample_order())

        self.assertEqual(date_inp.input_value(), "2026-08-05")
        self.assertEqual(batch_inp.input_value(), "1")
        self.assertEqual(menu_inp.input_value(), "Nasi Ayam Kecap")
        self.assertEqual(desc_inp.input_value(), "Nasi + ayam kecap + sayur + buah")
        self.assertEqual(cards[0].category_text, "Porsi Kecil")
        self.assertEqual(cards[1].category_text, "Porsi Besar")
        self.assertEqual(cards[0].numbers[0].input_value(), "800")
        self.assertEqual(cards[1].numbers[0].input_value(), "1200")


if __name__ == "__main__":
    unittest.main()
