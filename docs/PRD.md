# MedIntel product requirements

The original requirement list is in
[design/Backend-and-Frontend-requirements.pdf](../design/Backend-and-Frontend-requirements.pdf). This page states
the current requirements and where each one stands.

## Purpose

Hospital staff retype prescriptions, lab reports and notes into the HIS by hand. MedIntel reads those documents,
proposes the text and the clinical fields, and shows exactly what needs a person's attention. It should work
inside the staff's normal HIS workflow, the way a writing assistant works inside an editor.

## Users

| User | Need |
| :--- | :--- |
| Doctors and nurses | Get a prescription or note into the record without retyping it |
| Medical records staff | Digitise referral letters, discharge summaries and reports |
| HIS developers | One local API that returns text, fields and what to check |

## Requirements

| Area | Requirement | Status |
| :--- | :--- | :--- |
| Input | PNG, JPEG, WEBP, TIFF, BMP and multi-page PDF; sideways photos corrected | Done |
| Input | Region selection on a page | Done |
| Input | Screen capture | Not working in the desktop app (permission refused by the shell) |
| Reading | Print and cursive handwriting on the same page | Done |
| Reading | Hospital drug list and clinical vocabulary | Done |
| Layout | Clinical sections in a fixed order even when the page is messy | Done |
| Layout | The hospital's own format | Supported by a template file; the hospital's format is still to come |
| Safety | Every critical field shows its source on the page and why it needs checking | Done |
| Safety | The as-read text is always kept, and every correction can be undone | Done |
| Safety | Numbers (doses, ages, dates) are never changed by the AI | Done |
| Review | Flagged words with suggestions, and field confirmation | Done |
| Export | Copy, TXT, JSON and expiring share links | Done |
| Integration | Local HTTP API with token access | Done |
| Integration | HIS plugin: floating button, overlay, hotkeys | Not started |
| Delivery | Installer that includes the OCR engine | Not started |

## Quality targets

| Measure | Target | Latest |
| :--- | :--- | :--- |
| Wrong critical fields that pass unflagged | 0 | 0 of 10 with the AI check, 2 of 10 without (21 pages, 20 synthetic) |
| Character error, printed pages | under 5% | 0.5% |
| Character error, handwriting | as low as possible, never hidden from the reviewer | 13.6% cursive notes, 21.5% GNHK |

Full results are in [BENCHMARK.md](BENCHMARK.md).

## Privacy

All processing is local. Patient pages are stored for training only if the hospital turns that on. See
[SECURITY.md](../SECURITY.md).
