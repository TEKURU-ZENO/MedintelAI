# MedIntel AI OCR Studio

MedIntel reads medical documents (prescriptions, lab reports, notes, forms, printed or handwritten) and returns
the text, the clinical facts in it, and what a person should check before trusting them. It runs on the
hospital's own computer: a local FastAPI OCR engine that an HIS can call, and an Electron desktop studio for
upload, review and correction.

## What it does

- **Reads print and handwriting.** PP-OCRv6 (RapidOCR) finds the lines and reads print. A fine-tuned TrOCR model
  reads handwriting, and a fitted rule keeps the better of the two readings.
- **Lays the page out for a clinician.** Patient line, numbered medicines, lab rows and sections in a fixed
  order, using the hospital's own template if it has one. The text as read is always kept.
- **Extracts fields with evidence.** Each drug, strength, frequency, lab value and patient detail comes with its
  place on the page, its confidence and the reasons it needs checking.
- **Checks itself with a local AI model** (optional, NVIDIA GPU). Jumbled words are corrected, then flagged
  "Is this correct?" with one-click undo. Doses, ages and dates are never changed automatically.
- **Keeps patient data on the machine.** No page is sent to an outside service.

Measured accuracy is in [docs/BENCHMARK.md](docs/BENCHMARK.md). Extracted text is an aid, not a verified record:
a person must confirm critical fields.

## Quick start (Windows)

You need Windows 10/11, Python 3.11 (64-bit), Node.js 20 or newer, and Git LFS for the model weights.

```powershell
git lfs pull
```

```powershell
cmd /c setup-windows.cmd
```

```powershell
cmd /c run-medintel.cmd
```

The first command fetches the OCR weights, the second installs everything, and the third opens the studio, which
starts and stops its own OCR engine. GPU setup, the local AI model and backend-only development are in
[setup.md](setup.md).

## Project map

| Path | What it is |
| :--- | :--- |
| `src/`, `index.html` | Studio user interface (React, built with Vite) |
| `electron-main.cjs`, `preload.cjs` | Desktop shell: starts the engine, hands its address and token to the studio |
| `backend/` | The OCR engine and API the desktop app and an HIS use, with its tests and evaluation scripts |
| `app/ai/` | Copy of the OCR modules used by the training scripts, and the model weights in `app/ai/models/` |
| `scripts/` | Model training, fitting and benchmark scripts |
| `datasets/` | Dataset loaders, sample documents and the hand-checked gold pages |
| `config/` | Settings for `run_pipeline.py` (command-line OCR) |
| `design/` | Product requirements and the desktop mockup |
| `docs/` | The documents below |

## Documentation

| Document | Read it for |
| :--- | :--- |
| [setup.md](setup.md) | Installing, running and testing |
| [DEPLOYMENT.md](DEPLOYMENT.md) | How the desktop engine runs, settings, troubleshooting |
| [docs/DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md) | Calling the engine from an HIS, and building the installer |
| [SECURITY.md](SECURITY.md) | Access control and where data is stored |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | How a page moves through the system |
| [docs/AIML_CODE_MAP.md](docs/AIML_CODE_MAP.md) | Which file does what in the OCR and AI code |
| [docs/FIELD_EVIDENCE.md](docs/FIELD_EVIDENCE.md) | Field evidence, review routing and the local AI check |
| [docs/HTR_TRAINING.md](docs/HTR_TRAINING.md) | Handwriting model training, tuning and every OCR setting |
| [docs/BENCHMARK.md](docs/BENCHMARK.md) | Accuracy on the gold pages |
| [docs/PRD.md](docs/PRD.md) | Product requirements and their status |
| [docs/PHASES.md](docs/PHASES.md) | Development history |
| [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md), [docs/TEST_PLAN.md](docs/TEST_PLAN.md) | Demo walkthrough and test plan |

## License

See [LICENSE](LICENSE).
