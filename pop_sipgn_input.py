#!/usr/bin/env python3
"""Populate a POP SIPGN Work Order form from a JSON file.

The operator logs in manually in a persistent browser profile. The script then
fills the form, validates the values, and stops before final submission unless
--submit is explicitly supplied.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import (
    Error as PlaywrightError,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

APP_URL = "https://pop-sipgn.bgn.go.id/cooking/new"
DEFAULT_DATA_PATH = Path(__file__).resolve().parent / "examples" / "work-order.json"
CATEGORY_LABELS = {
    "balita": "Balita",
    "porsi_kecil": "Porsi Kecil",
    "porsi_besar": "Porsi Besar",
    "ibu_hamil": "Ibu Hamil",
    "ibu_menyusui": "Ibu Menyusui",
}
NUTRIENT_LABELS = {
    "energy": "Energi",
    "protein": "Protein",
    "fat": "Lemak",
    "carbohydrate": "Karbohidrat",
    "fiber": "Serat",
}

# Numeric fields on a portion card, in the order they appear in the markup.
# Each field is looked up by label first and only falls back to its position.
CARD_FIELDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("total", re.compile(r"^\s*(?:total|jumlah)", re.I)),
    ("energy", re.compile(r"^\s*(?:energi|energy)", re.I)),
    ("protein", re.compile(r"^\s*protein", re.I)),
    ("fat", re.compile(r"^\s*(?:lemak|fat)", re.I)),
    ("carbohydrate", re.compile(r"^\s*(?:karbohidrat|carbohydrate|karbo)", re.I)),
    ("fiber", re.compile(r"^\s*(?:serat|fiber)", re.I)),
)
CARD_SELECTOR = "div.rounded-2xl, div.rounded-xl"
NUMBER_INPUT = 'input[type="number"]'
# True when the element sits inside a portion card, i.e. one of the cards that
# hold numeric inputs, rather than in the summary area.
INSIDE_CARD_JS = f"""(element) => {{
    const card = element.closest('{CARD_SELECTOR}');
    return !!card && !!card.querySelector('{NUMBER_INPUT}');
}}"""
PORTION_SECTION_TEXT = re.compile(r"Kategori Porsi", re.I)
ADD_CARD_BUTTON = re.compile(r"Tambah.*Kategori", re.I)
CATEGORY_TRIGGER = re.compile(
    r"Balita|Porsi Kecil|Porsi Besar|Ibu Hamil|Ibu Menyusui|Pilih Kategori", re.I
)

MUTATION_METHODS = frozenset({"POST", "PUT", "PATCH"})
IGNORED_MUTATION_URL = re.compile(
    r"google-analytics|googletagmanager|analytics\.google|sentry\.io|clarity\.ms|hotjar|/cdn-cgi/rum|/telemetry|/metrics",
    re.I,
)
ERROR_NODES = (
    "[role=alert], [aria-live=assertive], [data-error], "
    ".text-red-500, .text-red-600, .text-red-700, .text-danger, .text-error, .bg-red-50"
)
ERROR_TEXT = re.compile(r"gagal|kesalahan|tidak valid|invalid|wajib|error", re.I)

SAVE_TIMEOUT_MS = 30_000
LOAD_TIMEOUT_MS = 30_000
POLL_INTERVAL_MS = 250
# The form may reformat a value or recompute a total a moment after the fill,
# so reads are retried instead of failing on the first look.
VALUE_SETTLE_MS = 3_000
TOTAL_SETTLE_MS = 5_000
# Give the save request time to leave before trusting what the page shows.
SUBMIT_GRACE_MS = 1_500
# The form may round a value it accepts, so compare with a small tolerance.
VALUE_TOLERANCE = 0.01


@dataclass(frozen=True)
class Portion:
    category: str
    total: int
    energy: float
    protein: float
    fat: float
    carbohydrate: float
    fiber: float

    def form_values(self) -> dict[str, float]:
        return {
            "total": float(self.total),
            "energy": self.energy,
            "protein": self.protein,
            "fat": self.fat,
            "carbohydrate": self.carbohydrate,
            "fiber": self.fiber,
        }


@dataclass(frozen=True)
class WorkOrder:
    date: str
    batch: int
    menu_name: str
    menu_description: str
    portions: tuple[Portion, ...]

    @property
    def total_portions(self) -> int:
        return sum(item.total for item in self.portions)


def _number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be numeric")
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError(f"{field} must be a finite number")
    if value < 0:
        raise ValueError(f"{field} cannot be negative")
    return float(value)


def _whole_number(value: Any, field: str) -> int:
    number = _number(value, field)
    if not number.is_integer():
        raise ValueError(f"{field} must be a whole number")
    return int(number)


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    text = value.strip()
    if not text:
        raise ValueError(f"{field} cannot be empty")
    return text


def load_work_order(path: Path) -> WorkOrder:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ValueError(f"Data file not found: {path}") from exc
    except OSError as exc:
        raise ValueError(f"Data file could not be read: {path} ({exc})") from exc

    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Data file is not valid JSON: {path} ({exc})") from exc
    if not isinstance(raw, dict):
        raise ValueError("Work order must be a JSON object")

    required = ("date", "batch", "menu_name", "menu_description", "portions")
    missing = [key for key in required if key not in raw]
    if missing:
        raise ValueError(f"Missing fields: {', '.join(missing)}")

    raw_date = raw["date"]
    if not isinstance(raw_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date):
        raise ValueError("date must be a string in YYYY-MM-DD format")
    try:
        parsed_date = date.fromisoformat(raw_date)
    except ValueError as exc:
        raise ValueError(f"date is not a real calendar date: {raw_date}") from exc

    batch = _whole_number(raw["batch"], "batch")
    if not 1 <= batch <= 10:
        raise ValueError("batch must be between 1 and 10")

    menu_name = _text(raw["menu_name"], "menu_name")
    menu_description = _text(raw["menu_description"], "menu_description")

    items = raw["portions"]
    if not isinstance(items, list) or not items:
        raise ValueError("portions must be a non-empty array")

    allowed = ", ".join(CATEGORY_LABELS)
    portions: list[Portion] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        prefix = f"portions[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{prefix} must be an object")
        category = item.get("category")
        if not isinstance(category, str) or category not in CATEGORY_LABELS:
            raise ValueError(f"{prefix}.category must be one of: {allowed}")
        if category in seen:
            raise ValueError(f"Duplicate category: {category}")
        seen.add(category)
        nutrition = item.get("nutrition")
        if not isinstance(nutrition, dict):
            raise ValueError(f"{prefix}.nutrition must be an object")
        total = _whole_number(item.get("total"), f"{prefix}.total")
        if total <= 0:
            raise ValueError(f"{prefix}.total must be greater than zero")
        values = {
            key: _number(nutrition.get(key), f"{prefix}.nutrition.{key}")
            for key in NUTRIENT_LABELS
        }
        portions.append(Portion(category=category, total=total, **values))

    return WorkOrder(
        date=parsed_date.isoformat(),
        batch=batch,
        menu_name=menu_name,
        menu_description=menu_description,
        portions=tuple(portions),
    )


def _summary(order: WorkOrder) -> dict[str, Any]:
    return {
        "date": order.date,
        "batch": order.batch,
        "menu_name": order.menu_name,
        "menu_description": order.menu_description,
        "total_portions": order.total_portions,
        "portions": [
            {
                "category": item.category,
                "label": CATEGORY_LABELS[item.category],
                "total": item.total,
            }
            for item in order.portions
        ],
    }


def _format_value(value: float) -> str:
    """Render a number for a form field without a meaningless trailing .0."""
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _total_patterns(total: int) -> tuple[re.Pattern[str], ...]:
    """Text shapes that represent the work order's total portion count."""
    formatted = {f"{total}", f"{total:,}".replace(",", "."), f"{total:,}"}
    body = "|".join(re.escape(text) for text in sorted(formatted))
    return (
        re.compile(rf"(?<!\d)(?:{body})(?!\d)\s*porsi", re.I),
        re.compile(rf"total[^0-9]{{0,20}}(?<!\d)(?:{body})(?!\d)", re.I),
    )


def _wait_for_login(page: Page, timeout_ms: int = LOAD_TIMEOUT_MS) -> None:
    deadline = time.monotonic() + timeout_ms / 1000
    auth_deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        url = page.url
        if "/auth/" in url:
            if time.monotonic() >= auth_deadline:
                raise RuntimeError(
                    "Not logged in. Run with --login first and complete SSO manually."
                )
        elif "/cooking" in url:
            page.wait_for_timeout(600)
            if "/cooking" in page.url and "/auth/" not in page.url:
                return
        page.wait_for_timeout(POLL_INTERVAL_MS)
    raise RuntimeError(f"POP SIPGN work order form did not load in time: {page.url}")


def _fill_by_label(page: Page, label: str, value: str) -> None:
    field = page.get_by_label(re.compile(rf"^\s*{re.escape(label)}", re.I))
    if not field.count():
        field = page.get_by_label(label, exact=False)
    if not field.count():
        raise RuntimeError(f"Input not found: {label}")
    target = field.first
    target.fill(value)
    actual = target.input_value().strip()
    if actual != value.strip():
        raise RuntimeError(f"{label} holds {actual!r} but {value.strip()!r} was expected")


def _pick_visible_option(page: Page, name: re.Pattern[str], exclude_inside_cards: bool = False) -> Any | None:
    option = page.get_by_role("option", name=name)
    if option.count():
        return option.first
    popover = page.locator(
        '[role="listbox"], [role="menu"], [data-radix-popper-content-wrapper], [data-state="open"]'
    )
    if popover.count():
        scoped = popover.last.get_by_text(name)
        if scoped.count():
            return scoped.first
    candidates = page.get_by_text(name)
    for index in range(candidates.count() - 1, -1, -1):
        node = candidates.nth(index)
        try:
            if not node.is_visible():
                continue
        except PlaywrightError:
            continue
        if exclude_inside_cards and _inside_portion_card(node):
            continue
        return node
    return None


def _set_batch(page: Page, batch: int) -> None:
    field = page.get_by_label(re.compile(r"^\s*batch", re.I))
    if field.count():
        target = field.first
        if target.locator("option").count():
            options = target.locator("option")
            for index in range(options.count()):
                try:
                    text = (options.nth(index).inner_text() or "").strip()
                except PlaywrightError:
                    continue
                if re.fullmatch(rf"(?:batch\s*)?0*{batch}", text, re.I):
                    target.select_option(index=index)
                    return
            raise RuntimeError(f"Batch {batch} is not available in the Batch selector")
        target.fill(str(batch))
        actual = target.input_value().strip()
        if not re.fullmatch(rf"0*{batch}", actual):
            raise RuntimeError(f"Batch field holds {actual!r} but {batch} was expected")
        return

    trigger = page.get_by_text(re.compile(r"Batch ke", re.I)).first
    if not trigger.count():
        raise RuntimeError("Batch field not found")
    trigger.click()
    name = re.compile(rf"^\s*(?:batch\s*)?0*{batch}\s*$", re.I)
    option = _pick_visible_option(page, name)
    if option is None:
        raise RuntimeError(f"Batch {batch} is not available in the Batch selector")
    option.click()


def _choose_category(page: Page, card: Any, label: str) -> None:
    select = card.locator("select")
    if select.count():
        options = select.first.locator("option")
        for index in range(options.count()):
            try:
                text = (options.nth(index).inner_text() or "").strip()
            except PlaywrightError:
                continue
            if text.lower() == label.lower():
                select.first.select_option(index=index)
                return
        raise RuntimeError(f"Category {label} is not available in the category selector")

    trigger = card.get_by_role("combobox").first
    if not trigger.count():
        trigger = card.get_by_text(CATEGORY_TRIGGER).first
    if not trigger.count():
        raise RuntimeError("Category selector not found in the portion card")
    trigger.click()

    name = re.compile(rf"^\s*{re.escape(label)}\s*$", re.I)
    option = _pick_visible_option(page, name, exclude_inside_cards=True)
    if option is None:
        raise RuntimeError(f"Category option not found: {label}")
    option.click()
    try:
        card.get_by_text(name).first.wait_for(state="visible", timeout=2000)
    except PlaywrightTimeoutError as exc:
        raise RuntimeError(f"Category selection did not apply: {label}") from exc


def _portion_scope(page: Page) -> Any:
    section = page.locator("section").filter(has_text=PORTION_SECTION_TEXT)
    return section.first if section.count() else page


def _portion_cards(page: Page) -> list[Any]:
    """Innermost portion cards: containers that hold numeric inputs, not their parents."""
    scope = _portion_scope(page)
    number_input = page.locator(NUMBER_INPUT)
    candidates = scope.locator(CARD_SELECTOR).filter(has=number_input)
    cards: list[Any] = []
    for index in range(candidates.count()):
        node = candidates.nth(index)
        if node.locator(CARD_SELECTOR).filter(has=number_input).count():
            continue
        cards.append(node)
    return cards


def _ensure_cards(page: Page, needed: int) -> list[Any]:
    cards = _portion_cards(page)
    if not cards:
        raise RuntimeError("Portion cards not found; the SIPGN form markup may have changed")
    while len(cards) < needed:
        button = page.get_by_role("button", name=ADD_CARD_BUTTON).first
        if not button.count():
            raise RuntimeError(
                f"The form shows {len(cards)} portion card(s) but the input defines {needed} categories"
            )
        button.click()
        page.wait_for_timeout(400)
        updated = _portion_cards(page)
        if len(updated) <= len(cards):
            raise RuntimeError(
                "Adding a portion card had no effect; the SIPGN form markup may have changed"
            )
        cards = updated
    if len(cards) > needed:
        raise RuntimeError(
            f"The form shows {len(cards)} portion card(s) but the input defines {needed} categories; "
            "remove the extra cards in the browser before submitting"
        )
    return cards


def _verify_number(page: Page, field: Any, expected: float, name: str) -> None:
    """Wait briefly for a value to stick: the form may reformat it after a tick."""
    deadline = time.monotonic() + VALUE_SETTLE_MS / 1000
    actual = ""
    while True:
        actual = field.input_value().strip()
        try:
            if abs(float(actual) - expected) <= VALUE_TOLERANCE:
                return
        except ValueError:
            pass
        if time.monotonic() >= deadline:
            break
        page.wait_for_timeout(100)
    try:
        actual_value = float(actual)
    except ValueError as exc:
        raise RuntimeError(f"{name} did not accept a numeric value (got {actual!r})") from exc
    raise RuntimeError(f"{name} holds {actual_value:g} but {expected:g} was expected")


def _fill_portion_card(page: Page, card: Any, portion: Portion) -> None:
    numbers = card.locator(NUMBER_INPUT)
    available = numbers.count()
    if available < len(CARD_FIELDS):
        raise RuntimeError(
            f"Numeric fields not found for {portion.category}: "
            f"expected {len(CARD_FIELDS)}, found {available}"
        )
    values = portion.form_values()
    for position, (key, label) in enumerate(CARD_FIELDS):
        by_label = card.get_by_label(label)
        target = by_label.first if by_label.count() else numbers.nth(position)
        target.fill(_format_value(values[key]))
        _verify_number(page, target, values[key], f"{portion.category}.{key}")


def _inside_portion_card(node: Any) -> bool:
    try:
        return bool(node.evaluate(INSIDE_CARD_JS))
    except PlaywrightError:
        return False


def _displayed_total_found(page: Page, total: int) -> bool:
    for pattern in _total_patterns(total):
        matches = page.get_by_text(pattern)
        for index in range(matches.count()):
            node = matches.nth(index)
            try:
                text = node.inner_text().strip()
            except PlaywrightError:
                continue
            if not text or len(text) > 40 or not pattern.search(text):
                continue
            if _inside_portion_card(node):
                continue
            return True
    return False


def _verify_displayed_total(page: Page, total: int) -> None:
    """Require the form itself to show the expected total outside the portion cards."""
    deadline = time.monotonic() + TOTAL_SETTLE_MS / 1000
    while True:
        if _displayed_total_found(page, total):
            return
        if time.monotonic() >= deadline:
            break
        page.wait_for_timeout(POLL_INTERVAL_MS)
    raise RuntimeError(
        f"The form does not display the expected total of {total} porsi; "
        "check the portion inputs before submitting"
    )


def fill_form(page: Page, work_order: WorkOrder) -> None:
    page.goto(APP_URL, wait_until="domcontentloaded", timeout=60_000)
    _wait_for_login(page)

    _fill_by_label(page, "Tanggal Menerima MBG", work_order.date)
    _set_batch(page, work_order.batch)
    _fill_by_label(page, "Nama Menu", work_order.menu_name)
    _fill_by_label(page, "Komposisi Menu", work_order.menu_description)

    cards = _ensure_cards(page, len(work_order.portions))
    for card, portion in zip(cards, work_order.portions):
        _choose_category(page, card, CATEGORY_LABELS[portion.category])
        _fill_portion_card(page, card, portion)

    _verify_displayed_total(page, work_order.total_portions)


def _save_button(page: Page) -> Any:
    exact = page.get_by_role("button", name=re.compile(r"^\s*Simpan\s*$", re.I))
    if exact.count():
        return exact.first
    loose = page.get_by_role("button", name=re.compile(r"^\s*Simpan", re.I))
    for index in range(loose.count()):
        candidate = loose.nth(index)
        try:
            text = candidate.inner_text().strip()
        except PlaywrightError:
            continue
        if re.search(r"draft|sementara|batal|hapus", text, re.I):
            continue
        return candidate
    if loose.count():
        return loose.first
    raise RuntimeError("Save button not found")


def _detect_form_errors(page: Page) -> list[str]:
    nodes = page.locator(ERROR_NODES)
    found: list[str] = []
    for index in range(min(nodes.count(), 5)):
        try:
            text = " ".join(nodes.nth(index).inner_text().split())
        except PlaywrightError:
            continue
        if text and ERROR_TEXT.search(text) and text[:200] not in found:
            found.append(text[:200])
    return found


def _is_relevant_mutation_url(response_url: str, page_url: str) -> bool:
    if IGNORED_MUTATION_URL.search(response_url):
        return False
    resp_host = (urlparse(response_url).hostname or "").lower()
    page_host = (urlparse(page_url).hostname or "").lower()
    if not resp_host or not page_host:
        return True
    if resp_host == page_host:
        return True
    resp_parts = resp_host.split(".")
    page_parts = page_host.split(".")
    # Indonesian public second-level domains (e.g. bgn.go.id) require 3 labels.
    min_labels = 3 if len(page_parts) >= 3 and page_parts[-2] in {"go", "co", "ac", "or", "web", "sch", "mil"} else 2
    return len(resp_parts) >= min_labels and len(page_parts) >= min_labels and resp_parts[-min_labels:] == page_parts[-min_labels:]


def _resolve_executable_path(playwright: Any, explicit: Path | None = None) -> str | None:
    if explicit is not None:
        if not explicit.is_file():
            raise ValueError(f"Browser executable not found: {explicit}")
        return str(explicit)
    default_path = Path(playwright.chromium.executable_path)
    if default_path.exists():
        return None
    cache_root = Path.home() / ".cache" / "ms-playwright"
    if cache_root.is_dir():
        candidates: list[tuple[int, Path]] = []
        for entry in cache_root.glob("chromium-*"):
            match = re.fullmatch(r"chromium-(\d+)", entry.name)
            rev = int(match.group(1)) if match else 0
            for rel in ("chrome-linux64/chrome", "chrome-linux/chrome"):
                binary = entry / rel
                if binary.is_file():
                    candidates.append((rev, binary))
        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            return str(candidates[0][1])
    return None


def submit_form(
    page: Page, timeout_ms: int = SAVE_TIMEOUT_MS
) -> tuple[str, int | None, str]:
    """Click Save and return once the server or the page confirms it.

    Returns (final URL, HTTP status or None, evidence). Raises unless there is
    real evidence that the save was accepted: a relevant POST/PUT/PATCH response
    without an error status, or a navigation away from the create page.
    """
    button = _save_button(page)
    url_before = page.url
    responses: list[tuple[int, str]] = []

    def record(response: Any) -> None:
        try:
            if (
                response.request.method.upper() in MUTATION_METHODS
                and _is_relevant_mutation_url(response.url, url_before)
            ):
                responses.append((response.status, response.url))
        except PlaywrightError:
            pass

    def failures() -> list[tuple[int, str]]:
        return [item for item in responses if item[0] >= 400]

    page.on("response", record)
    clicked_at = time.monotonic()
    try:
        button.click()
        deadline = clicked_at + timeout_ms / 1000
        errors_check_at = clicked_at + SUBMIT_GRACE_MS / 1000
        while time.monotonic() < deadline:
            if failures():
                status, url = failures()[0]
                raise RuntimeError(f"Save was rejected by the server (HTTP {status}): {url}")
            if responses:
                # A save can be followed by other requests; let them settle
                # before calling it a success.
                page.wait_for_timeout(700)
                if failures():
                    status, url = failures()[0]
                    raise RuntimeError(f"Save was rejected by the server (HTTP {status}): {url}")
                status, url = responses[-1]
                return page.url, status, f"HTTP {status} from {url}"
            if time.monotonic() >= errors_check_at:
                errors = _detect_form_errors(page)
                if errors:
                    raise RuntimeError("Save was rejected by the form: " + " | ".join(errors))
            if page.url != url_before and "/cooking/new" not in page.url:
                page.wait_for_timeout(700)
                return page.url, None, f"navigation to {page.url}"
            page.wait_for_timeout(POLL_INTERVAL_MS)

        errors = _detect_form_errors(page)
        detail = f" The form reported: {' | '.join(errors)}" if errors else ""
        raise RuntimeError(
            "Save could not be confirmed: no relevant response and no navigation within "
            f"{timeout_ms // 1000}s.{detail} Check the browser, then retry with --submit."
        )
    finally:
        page.remove_listener("response", record)


def login(profile_dir: Path, executable_path: Path | None = None) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        resolved = _resolve_executable_path(playwright, executable_path)
        launch_kwargs: dict[str, Any] = {
            "headless": False,
            "viewport": {"width": 1280, "height": 900},
        }
        if resolved:
            launch_kwargs["executable_path"] = resolved
        context = playwright.chromium.launch_persistent_context(str(profile_dir), **launch_kwargs)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(APP_URL, wait_until="domcontentloaded", timeout=60_000)
            print(
                "Complete SIPGN SSO login in the browser, open the Work Order form, "
                "then press Enter here."
            )
            input()
            if "/auth/" in page.url:
                raise RuntimeError("Login is not complete")
            print(f"Session stored in {profile_dir}")
        except PlaywrightTimeoutError as exc:
            raise RuntimeError(f"POP SIPGN login page timed out: {exc}") from exc
        except PlaywrightError as exc:
            raise RuntimeError(f"POP SIPGN login failed: {exc}") from exc
        finally:
            context.close()


def run(args: argparse.Namespace) -> None:
    if args.login:
        login(args.profile, executable_path=args.executable_path)
        return

    order = load_work_order(args.data)
    print(json.dumps(_summary(order), indent=2, ensure_ascii=False))
    if args.validate_only:
        print("Validation OK.")
        return

    args.profile.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        resolved = _resolve_executable_path(playwright, args.executable_path)
        launch_kwargs: dict[str, Any] = {
            "headless": args.headless,
            "viewport": {"width": 1280, "height": 900},
        }
        if resolved:
            launch_kwargs["executable_path"] = resolved
        context = playwright.chromium.launch_persistent_context(str(args.profile), **launch_kwargs)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            fill_form(page, order)
            screenshot = args.screenshot.resolve()
            screenshot.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(screenshot), full_page=True)
            print(f"Form populated. Screenshot: {screenshot}")

            if not args.submit:
                print("Preview only: final Save button was not clicked.")
                if not args.headless:
                    print("Review the browser and press Enter to close.")
                    input()
                return

            final_url, _, evidence = submit_form(page)
            submitted = screenshot.with_name(f"{screenshot.stem}-submitted{screenshot.suffix}")
            page.screenshot(path=str(submitted), full_page=True)
            print(f"Save accepted ({evidence}). URL after save: {final_url}")
            print(f"Screenshot after save: {submitted}")
            if not args.headless:
                print("Verify the result in the browser, then press Enter to close.")
                input()
        except PlaywrightTimeoutError as exc:
            raise RuntimeError(f"POP SIPGN page timed out: {exc}") from exc
        except PlaywrightError as exc:
            raise RuntimeError(f"POP SIPGN automation failed: {exc}") from exc
        finally:
            context.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_PATH)
    parser.add_argument("--profile", type=Path, default=Path.home() / ".pop-sipgn-profile")
    parser.add_argument("--screenshot", type=Path, default=Path("artifacts/preview.png"))
    parser.add_argument("--executable-path", type=Path, default=None, help="Optional Chromium binary path")
    parser.add_argument("--login", action="store_true", help="Open a browser for manual SSO login")
    parser.add_argument("--submit", action="store_true", help="Click Save after validation")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--validate-only", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except PlaywrightError as exc:
        print(f"ERROR: POP SIPGN browser could not be opened: {exc}", file=sys.stderr)
        return 1
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
