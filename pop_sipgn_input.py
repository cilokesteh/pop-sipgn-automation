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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError, sync_playwright

APP_URL = "https://pop-sipgn.bgn.go.id/cooking/new"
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


@dataclass(frozen=True)
class Portion:
    category: str
    total: int
    energy: float
    protein: float
    fat: float
    carbohydrate: float
    fiber: float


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
    if value < 0:
        raise ValueError(f"{field} cannot be negative")
    return float(value)


def load_work_order(path: Path) -> WorkOrder:
    raw = json.loads(path.read_text(encoding="utf-8"))
    required = ("date", "batch", "menu_name", "menu_description", "portions")
    missing = [key for key in required if key not in raw]
    if missing:
        raise ValueError(f"Missing fields: {', '.join(missing)}")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(raw["date"])):
        raise ValueError("date must use YYYY-MM-DD")
    batch = int(raw["batch"])
    if not 1 <= batch <= 10:
        raise ValueError("batch must be between 1 and 10")
    if not str(raw["menu_name"]).strip():
        raise ValueError("menu_name cannot be empty")
    if not isinstance(raw["portions"], list) or not raw["portions"]:
        raise ValueError("portions must be a non-empty array")

    portions: list[Portion] = []
    seen: set[str] = set()
    for index, item in enumerate(raw["portions"]):
        prefix = f"portions[{index}]"
        category = str(item.get("category", ""))
        if category not in CATEGORY_LABELS:
            allowed = ", ".join(CATEGORY_LABELS)
            raise ValueError(f"{prefix}.category must be one of: {allowed}")
        if category in seen:
            raise ValueError(f"Duplicate category: {category}")
        seen.add(category)
        nutrition = item.get("nutrition")
        if not isinstance(nutrition, dict):
            raise ValueError(f"{prefix}.nutrition must be an object")
        total = int(_number(item.get("total"), f"{prefix}.total"))
        if total <= 0:
            raise ValueError(f"{prefix}.total must be greater than zero")
        values = {
            key: _number(nutrition.get(key), f"{prefix}.nutrition.{key}")
            for key in NUTRIENT_LABELS
        }
        portions.append(Portion(category=category, total=total, **values))

    return WorkOrder(
        date=str(raw["date"]),
        batch=batch,
        menu_name=str(raw["menu_name"]).strip(),
        menu_description=str(raw["menu_description"]).strip(),
        portions=tuple(portions),
    )


def _fill_by_label(page: Page, label: str, value: str) -> None:
    field = page.get_by_label(label, exact=False)
    if field.count():
        field.first.fill(value)
        return
    raise RuntimeError(f"Input not found: {label}")


def _choose_category(card: Any, label: str) -> None:
    select = card.locator("select")
    if select.count():
        select.first.select_option(label=label)
        return
    trigger = card.get_by_text(re.compile(r"Balita|Porsi Kecil|Porsi Besar|Ibu Hamil|Ibu Menyusui")).first
    trigger.click()
    trigger.page.get_by_text(label, exact=True).last.click()


def fill_form(page: Page, work_order: WorkOrder) -> None:
    page.goto(APP_URL, wait_until="domcontentloaded", timeout=60_000)
    page.wait_for_timeout(1_500)
    if "/auth/" in page.url:
        raise RuntimeError("Not logged in. Run with --login first and complete SSO manually.")

    _fill_by_label(page, "Tanggal Menerima MBG", work_order.date)

    batch = page.get_by_label("Batch", exact=False)
    if batch.count():
        try:
            batch.first.select_option(str(work_order.batch))
        except Exception:
            batch.first.fill(str(work_order.batch))
    else:
        page.get_by_text(re.compile(r"Batch ke"), exact=False).first.click()
        page.get_by_text(str(work_order.batch), exact=True).last.click()

    _fill_by_label(page, "Nama Menu", work_order.menu_name)
    _fill_by_label(page, "Komposisi Menu", work_order.menu_description)

    cards = page.locator("section").filter(has_text="Kategori Porsi").locator(
        "div.rounded-2xl, div.rounded-xl"
    )
    for index, portion in enumerate(work_order.portions):
        if index > 0:
            page.get_by_role("button", name=re.compile(r"Tambah.*Kategori", re.I)).click()
        card = cards.nth(index)
        _choose_category(card, CATEGORY_LABELS[portion.category])
        numbers = card.locator('input[type="number"]')
        values = [
            portion.total,
            portion.energy,
            portion.protein,
            portion.fat,
            portion.carbohydrate,
            portion.fiber,
        ]
        if numbers.count() < len(values):
            raise RuntimeError(f"Numeric fields not found for {portion.category}")
        for field_index, value in enumerate(values):
            numbers.nth(field_index).fill(str(value))

    displayed_total = page.get_by_text(re.compile(rf"{work_order.total_portions}\s*porsi", re.I))
    if not displayed_total.count():
        raise RuntimeError("Total portions shown by the form do not match input data")


def login(profile_dir: Path) -> None:
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            str(profile_dir), headless=False, viewport={"width": 1280, "height": 900}
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(APP_URL, wait_until="domcontentloaded", timeout=60_000)
        print("Complete SIPGN SSO login in the browser, then press Enter here.")
        input()
        if "/auth/" in page.url:
            raise RuntimeError("Login is not complete")
        context.close()


def run(args: argparse.Namespace) -> None:
    order = load_work_order(args.data)
    print(json.dumps({
        "date": order.date,
        "batch": order.batch,
        "menu_name": order.menu_name,
        "total_portions": order.total_portions,
        "categories": [item.category for item in order.portions],
    }, indent=2))
    if args.validate_only:
        return

    args.profile.mkdir(parents=True, exist_ok=True)
    if args.login:
        login(args.profile)
        return

    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            str(args.profile), headless=args.headless, viewport={"width": 1280, "height": 900}
        )
        page = context.pages[0] if context.pages else context.new_page()
        try:
            fill_form(page, order)
            screenshot = args.screenshot.resolve()
            screenshot.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(screenshot), full_page=True)
            print(f"Form populated. Screenshot: {screenshot}")
            if args.submit:
                page.get_by_role("button", name=re.compile(r"Simpan", re.I)).click()
                page.wait_for_url(re.compile(r"/cooking(?:/.*)?$"), timeout=30_000)
                print(f"Submitted successfully: {page.url}")
            else:
                print("Preview only: final Save button was not clicked.")
                if not args.headless:
                    print("Review the browser and press Enter to close.")
                    input()
        except PlaywrightTimeoutError as exc:
            raise RuntimeError(f"POP SIPGN page timed out: {exc}") from exc
        finally:
            context.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("examples/work-order.json"))
    parser.add_argument("--profile", type=Path, default=Path.home() / ".pop-sipgn-profile")
    parser.add_argument("--screenshot", type=Path, default=Path("artifacts/preview.png"))
    parser.add_argument("--login", action="store_true", help="Open a browser for manual SSO login")
    parser.add_argument("--submit", action="store_true", help="Click Save after validation")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--validate-only", action="store_true")
    return parser


if __name__ == "__main__":
    try:
        run(build_parser().parse_args())
    except (ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
