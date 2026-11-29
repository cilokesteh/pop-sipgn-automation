# POP SIPGN Automation

Browser automation for populating **POP SIPGN** MBG/SPPG Work Orders from JSON data.

The script deliberately defaults to **preview mode**: it fills and validates the form, captures a screenshot, and does not click the final Save button. Submission requires the explicit `--submit` flag.

## Features

- Persistent browser profile for operator-assisted SIPGN SSO login
- Input validation before opening the browser
- Supports Balita, Porsi Kecil, Porsi Besar, Ibu Hamil, and Ibu Menyusui
- Fills portion totals and nutritional composition
- Reads every field back after filling and fails when the form changed the value
- Checks the total portions rendered by the form
- Preview screenshot before submission
- Explicit opt-in final submission, confirmed from the server response
- No passwords, tokens, or cookies stored in this repository

## Installation

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
```

If Playwright cannot find its bundled Chromium but a cached build exists under
`~/.cache/ms-playwright`, the script uses that build; pass `--executable-path` to point it
at a specific binary instead.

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

`--submit` only reports success when there is evidence that the save was accepted: a
POST/PUT/PATCH response from the same site (analytics and third-party hosts are ignored)
without an error status, or a navigation away from the create page. The response URL is
printed as the evidence, so the operator can see what the server accepted. Validation
messages are only read after a 1.5 s grace period, so a slow request is not mistaken for a
rejection. If there is no evidence within 30 seconds, or the form reports a problem, the
script exits with code 1 instead of claiming success. A screenshot is kept at
`artifacts/preview-submitted.png` once a save was accepted.

Exit code `0` means the script completed; exit code `1` means it stopped with an
`ERROR:` line explaining what to fix.

## Tests

The input validator and the form-total matcher need no browser:

```bash
.venv/bin/python -m unittest discover -v
```

Form filling and submission are not covered by tests, because they require an
authorized SIPGN session.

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

The JSON validator and the form-total matcher are covered by tests. Live form execution
requires an authorized SIPGN account with the appropriate POP role. Because the government
application can change its markup, selectors may require maintenance after UI updates; when
that happens the script stops with an explicit message instead of filling the wrong field.

Known limitation: the number of portion cards the form shows must match the number of
categories in the JSON. If the form renders every category up front, either list those
categories in the JSON or remove the unused cards in the browser first. While the counts
differ the script refuses to continue, rather than leaving empty cards in a saved work order.
