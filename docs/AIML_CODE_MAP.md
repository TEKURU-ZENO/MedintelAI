# MedIntel OCR and AI code map

Paths are under `backend/app/`, the code the desktop app and API run. Modules marked * also exist under the
root `app/`, where the training scripts import them. For how the parts fit together, see
[ARCHITECTURE.md](ARCHITECTURE.md).

**The backend copy is the current one.** The root copies of `ocr_engine.py`, `pipeline_controller.py`,
`vlm_reader.py`, `ai_word_review.py`, `medical_postprocessor.py`, `preprocessing_pipeline.py` and `pdf_handler.py`
are older and lack later work such as field checks and correct-then-flag. Scripts in `scripts/` that run the whole
pipeline therefore measure the older engine; use `backend/scripts/evaluate_gold.py` for current accuracy.

## Reading (`ai/ocr/`)

| File | What it does |
| :--- | :--- |
| `ocr_engine.py` * | `MedIntelOCREngine`: loads the models, routes lines to print or handwriting, groups lines, sets reading order |
| `rapid_adapter.py` * | Loads PP-OCRv6 through RapidOCR, with older model sets as fallback |
| `htr_engine.py` * | `MedicalHTREngine`: runs the fine-tuned TrOCR, with beam search, calibrated confidence and drug-list correction |
| `htr_layout.py` * | Splits, merges and straightens handwritten lines |
| `htr_ensemble.py` * | Chooses between the PP-OCR and TrOCR readings of a line |
| `page_orientation.py` * | Turns sideways and upside-down pages upright |
| `document_layout.py` * | Margin notes, signatures, headers and footers |

## Correcting and reviewing (`ai/ocr/`)

| File | What it does |
| :--- | :--- |
| `htr_language_model.py` * | Context spelling correction, and choosing or fusing words from the two readings |
| `text_review.py` * | Flags doubtful words, with suggestions |
| `vlm_reader.py` * | Loads the local Qwen3-VL model, picks one that fits the GPU, and guards its memory |
| `ai_word_review.py` * | AI re-reading of unsure lines: suggestions, or correct-then-flag |
| `field_evidence.py` | Evidence and review reasons for each field, and the page verdict |
| `field_ranker.py` | AI ranking of a field's possible readings |

## Medical content (`ai/ocr/`)

| File | What it does |
| :--- | :--- |
| `medical_postprocessor.py` * | Units, abbreviations and medical vocabulary |
| `medical_structurer.py` * | Patient details, medicines, lab results and key-values |
| `document_formatter.py` * | The formatted reading and the section template |
| `format_template.json`, `clinical_terms.txt`, `drug_names_india.txt` * | Default template, clinical words and common Indian brands |

## Pipeline, preprocessing and services

| File | What it does |
| :--- | :--- |
| `ai/pipeline/pipeline_controller.py` * | Runs every page through the steps and builds the response |
| `ai/pipeline/batch_processor.py` * | Folder processing for `run_pipeline.py` |
| `ai/preprocessing/` * | Preprocessing modes, deskew, contrast, noise and size limits |
| `ai/utils/` * | Logging, file, image, PDF and coordinate helpers |
| `services/document_processing_service.py` | Decodes images and PDFs into pages with metadata |
| `services/ocr_service.py`, `crop_service.py` | Full-page and region requests |
| `services/feedback_service.py` | Turns reviewer corrections into training pairs (opt-in) |
| `services/benchmark_service.py` | Scores sample images sent to the API |
| `core/` | Settings, upload checks, error responses, logging and access control |

## Only in the root `app/`

| File | What it does |
| :--- | :--- |
| `ai/ocr/lens_engine.py` | Screen-capture and snippet OCR experiments, used by `scripts/evaluate_google_lens_ocr.py` |
| `ai/layout/layout_intelligence.py` | Column, table and form detection experiments, used by `scripts/evaluate_layout_intelligence.py` |
| `ai/models/` | PP-OCRv6 and fine-tuned TrOCR weights |
