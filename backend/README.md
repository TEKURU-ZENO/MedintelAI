# MedIntel OCR backend

The OCR engine and API behind MedIntel AI OCR Studio. The desktop app starts it by itself; run it directly for
development or to host it for an HIS.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## Endpoints

| Endpoint | Purpose |
| :--- | :--- |
| `GET /health` | The process is running |
| `GET /health/ready` | Which recognisers loaded, and whether the GPU is in use |
| `POST /ocr/extract` | Read an image or PDF: text, formatted text, blocks, fields, review flags, page check |
| `POST /ocr/extract-region` | Read one rectangle of the first page |
| `POST /ocr/correct` | Normalise medical text, or record a reviewer's correction |
| `POST /ocr/export/txt` | Return text as a `.txt` download |
| `POST /ocr/benchmark`, `GET /ocr/benchmark` | Score up to 10 images; read a stored benchmark report |
| `POST /shares`, `GET` / `DELETE /shares/{token}` | Expiring download links |

The exact schema is at `/docs` and `/openapi.json` on a running engine. Accepted files are PNG, JPEG, WEBP, TIFF,
BMP and PDF, up to 25 MB and 20 pages by default.

## Settings

- API limits and allowed origins: copy `.env.example` to `.env`. Every setting is in `app/core/config.py`.
- `MEDINTEL_API_TOKEN`: when set, every request must send it as `X-MedIntel-Token`. See
  [DEPLOYMENT.md](../DEPLOYMENT.md).
- `MEDINTEL_DATA_DIR`: where results are saved (default: the system temp folder).
- OCR and AI settings (`HTR_*`, `OCR_*`, `TROCR_*`, `RAPIDOCR_*`): [docs/HTR_TRAINING.md](../docs/HTR_TRAINING.md).

There are no user accounts and no database server. An HIS keeps its own login and calls the engine with the
token.

## Share links

`sharing.py` creates expiring TXT/JSON links (1 to 168 hours, 24 by default) and stores the shared text in
`data/medintel_shares.sqlite3`. Only hashes of the link and revocation tokens are kept, but the text itself is
not encrypted. Read [SECURITY.md](../SECURITY.md) before using links with patient data.

## Tesseract fallback

`tesseract_api.py` is a separate, simpler API for machines that cannot run the main engine. It needs
`requirements.txt` and the Tesseract program. `start-tesseract-api.cmd` runs it on port 8001. It has none of the
handwriting, field or review features.

## Tests and evaluation

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

| Script | What it measures |
| :--- | :--- |
| `scripts/evaluate_gold.py` | Full-page accuracy on the 71 gold pages |
| `scripts/check_regression.py` | Compares a run with `datasets/gold_baseline.json` |
| `scripts/evaluate_evidence.py` | Whether wrong fields are sent to review |
