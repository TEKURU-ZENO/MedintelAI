# MedIntel test plan

## Automated checks

From `backend/`:

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

From the project folder:

```powershell
npm run build
```

| Tests in `backend/tests/` | Cover |
| :--- | :--- |
| `test_local_access.py` | Token, Host and Origin checks |
| `test_document_intelligence.py`, `test_preprocessing_modes.py` | Orientation, layout, extraction and preprocessing |
| `test_htr_pipeline.py`, `test_cursive_layout.py`, `test_trocr_model_path.py` | Handwriting lines, ensemble and checkpoint choice |
| `test_spell_image.py`, `test_review_and_format.py` | Spelling, review flags, formatting and sections |
| `test_field_evidence.py`, `test_field_ranker.py`, `test_ai_word_review.py` | Field evidence, AI ranking and the rules on what the AI may change |
| `test_regression_gate.py` | The benchmark comparison |
| `test_api.py` | The Tesseract fallback API and share links (needs `requirements.txt`) |

The root `tests/` folder checks the copy of the pipeline that the training scripts use:
`python -m pytest tests -q` from the project folder.

## Accuracy

Run the gold pages after any change to reading, correction or extraction, then compare with the baseline. From
`backend/`:

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_gold.py --label current
```

```powershell
.\.venv\Scripts\python.exe scripts/check_regression.py current
```

Read the changed prescription text as well as the scores: a better average can hide a changed drug name. After
any change to field checks, also run `scripts/evaluate_evidence.py`; no wrong field may pass unflagged. Run one
GPU job at a time.

## Manual checks in the desktop app

1. The app starts its engine, and closing the window ends it.
2. An image, a multi-page PDF and a region each return text.
3. A wrong file type and an oversized file show a clear error.
4. Accepting, undoing and editing flagged words updates the text.
5. Confirming a field shows in the JSON export.
6. TXT, JSON and share links work, and a revoked link stops working.
7. Restart OCR engine (Settings, API configuration) brings the engine back.

## Not covered

Accuracy on this hospital's own documents. That needs consented, labelled pages; the current labelled
prescriptions are almost all synthetic.
