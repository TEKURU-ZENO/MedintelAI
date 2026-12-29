# MedIntel architecture

## Runtime path

```text
Electron shell (electron-main.cjs)
  ├─ starts the OCR engine on a free loopback port with a one-time token
  └─ opens the studio (src/main.jsx), served from app://medintel
      └─ HTTP requests carrying the token
          └─ backend/app/main.py
              ├─ core/local_access.py       token, Host and Origin checks
              ├─ api/ocr.py                 /ocr endpoints
              │   └─ services/ocr_service.py
              │       └─ ai/pipeline/pipeline_controller.py
              └─ sharing.py                 /shares endpoints
```

An HIS uses the same API without the desktop shell. The API is the boundary: changes to the OCR engine add
response keys and do not change existing ones.

## How a page is read

1. **Decode.** `services/document_processing_service.py` turns images and PDF pages into upright page images. A
   page with no orientation tag is checked from its content.
2. **Preprocess.** `ai/preprocessing/` applies the chosen mode (`balanced`, `high-contrast`, `grayscale`,
   `none`). Screen and digital pages are never turned black and white.
3. **Find lines.** PP-OCRv6 detects text. On handwritten pages, slanted, curved and touching lines are separated
   and straightened.
4. **Read.** Lines PP-OCR reads confidently stay printed. The rest are read by both PP-OCR and TrOCR, and a rule
   fitted on validation data keeps the better reading.
5. **Correct spelling.** A context model fixes handwriting misspellings and protects drug names, doses and names.
   The original reading is kept.
6. **Review.** Doubtful words are flagged with suggestions. A line nobody can stand behind is left out of the
   text and returned in `unread_lines`.
7. **Local AI (optional).** A Qwen3-VL model re-reads unsure lines, corrects jumbled words and flags each change.
8. **Extract and format.** Patient details, medicines and lab rows are extracted, and the page is laid out in the
   hospital's section order.
9. **Evidence.** Each field gets its place on the page and its checks, the optional AI field check ranks its
   readings, and the page gets a verdict.

File-by-file details are in [AIML_CODE_MAP.md](AIML_CODE_MAP.md).

## Two copies of the OCR code

`backend/app/ai/` is what the desktop app and API run. `app/ai/` is a copy that the training and benchmark
scripts in `scripts/` import, and it also holds the model weights the backend loads. The
root copy of the main engine is older, so accuracy is measured with `backend/scripts/`. A change to a module that
training relies on (such as `htr_engine.py`) has to be made in both places. `app/main.py` and `app/api/ocr.py` are an earlier web API over that copy;
the desktop app does not use them.

## Training

`scripts/train_trocr_medical.py` writes a checkpoint to `app/ai/models/trocr_medical_finetuned` only when it beats
the installed one on held-out tests. The backend looks for `TROCR_FINETUNED_MODEL_PATH`, then that folder, then the
same path under `backend/`, and falls back to a base TrOCR model. See [HTR_TRAINING.md](HTR_TRAINING.md).
