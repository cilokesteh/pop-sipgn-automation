# POP SIPGN Automation

Browser automation for populating **POP SIPGN** MBG/SPPG Work Orders from JSON data.

The script deliberately defaults to **preview mode**: it fills and validates the form, captures a screenshot, and does not click the final Save button. Submission requires the explicit `--submit` flag.

## Features

- Persistent browser profile for operator-assisted SIPGN SSO login
- Input validation before opening the browser
- Supports Balita, Porsi Kecil, Porsi Besar, Ibu Hamil, and Ibu Menyusui
- Fills portion totals and nutritional composition
- Checks the total portions rendered by the form
- Preview screenshot before submission
- Explicit opt-in final submission
- No passwords, tokens, or cookies stored in this repository

## Installation

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
```

## Usage

Validate the input file without opening a browser:

```bash
.venv/bin/python pop_sipgn_input.py --data examples/work-order.json --validate-only
```

Open a persistent browser and complete SIPGN login manually:

```bash
.venv/bin/python pop_sipgn_input.py --login
```

Populate the form in preview mode:

```bash
.venv/bin/python pop_sipgn_input.py --data examples/work-order.json
```

After reviewing the data, explicitly submit it:

```bash
.venv/bin/python pop_sipgn_input.py --data examples/work-order.json --submit
```

## Input schema

```json
{
  "date": "2026-08-05",
  "batch": 1,
  "menu_name": "Menu name",
  "menu_description": "Staple + plant protein + animal protein + vegetables + fruit",
  "portions": [
    {
      "category": "porsi_kecil",
      "total": 800,
      "nutrition": {
        "energy": 450,
        "protein": 18,
        "fat": 14,
        "carbohydrate": 62,
        "fiber": 6
      }
    }
  ]
}
```

Allowed categories:

- `balita`
- `porsi_kecil`
- `porsi_besar`
- `ibu_hamil`
- `ibu_menyusui`

## Safety and privacy

- Log in manually; never put SIPGN credentials in JSON or source code.
- The persistent browser profile defaults to `~/.pop-sipgn-profile` and is outside the repository.
- Preview screenshots and local artifacts are ignored by Git.
- Always verify menu, nutrition, portions, and date before using `--submit`.

## Current status

The JSON validator and dry-run path are tested. Live form execution requires an authorized SIPGN account with the appropriate POP role. Because the government application can change its markup, selectors may require maintenance after UI updates.
