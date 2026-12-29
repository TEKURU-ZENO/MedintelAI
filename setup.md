# Setup

## Prerequisites

- Windows 10/11
- Python 3.11, 64-bit (the setup script creates `backend/.venv` with `py -3.11`)
- Node.js 20 or newer, with npm
- Git LFS. The OCR weights in `app/ai/models/` are stored in LFS; run `git lfs pull` after cloning.
- Internet access while installing. DistilGPT-2, used for spelling context, and the optional AI model are
  downloaded from Hugging Face.

## Install

From the project folder in PowerShell:

```powershell
cmd /c setup-windows.cmd
```

This creates `backend/.venv`, installs `backend/requirements-original.txt` (the OCR engine) and
`backend/requirements.txt` (share links and the Tesseract fallback), and runs `npm ci` if `node_modules` is
missing.

## Run the desktop app

```powershell
cmd /c run-medintel.cmd
```

The app builds the studio, picks a free local port, starts its own OCR engine with a one-time access token, and
stops it when the window closes. You do not start the backend yourself. The first start can take about a minute
while the models load.

The app looks for Python in this order: `MEDINTEL_PYTHON`, `backend/.venv`, then `python` and `py -3`.

## Run the backend alone

For API development:

```powershell
cd backend
```

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Check `http://127.0.0.1:8000/health/ready` (which models loaded) and `http://127.0.0.1:8000/docs` (the API).
To point the desktop app at this engine, set `MEDINTEL_API_URL=http://127.0.0.1:8000` before starting it.

## GPU (recommended)

OCR works on the CPU but is several times slower on handwriting. For an NVIDIA GPU, install a CUDA build of
PyTorch into `backend/.venv`:

```powershell
backend\.venv\Scripts\python.exe -m pip install --upgrade --index-url https://download.pytorch.org/whl/cu130 torch torchvision
```

Pick the index that matches your driver from pytorch.org. The engine uses the GPU automatically; `OCR_USE_GPU=0`
turns that off.

### Local AI check (optional)

The desktop app turns on the AI field check and AI word correction by default. They run only when there is a
CUDA GPU **and** a Qwen3-VL model already in the Hugging Face cache; otherwise they are skipped. They never start
a download. To enable them, install the extra packages:

```powershell
backend\.venv\Scripts\python.exe -m pip install "transformers>=4.57" accelerate "bitsandbytes>=0.45"
```

Then download a model once. The 4B is the right one for an 8 GB card (about 9 GB of disk):

```powershell
backend\.venv\Scripts\hf.exe download Qwen/Qwen3-VL-4B-Instruct
```

The engine picks the largest downloaded model that fits the GPU. Set `HTR_FIELD_CHECK`, `HTR_AI_SUGGESTIONS` or
`HTR_AI_CORRECT` to `0` to turn a part off. See [docs/FIELD_EVIDENCE.md](docs/FIELD_EVIDENCE.md).

## Checks

```powershell
cd backend
```

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

From the project folder, build the studio:

```powershell
npm run build
```

`tests/test_api.py` covers the Tesseract fallback and needs the packages in `backend/requirements.txt`
(PyMuPDF, pytesseract). These checks cover software behaviour, not OCR accuracy; for that, see
[docs/BENCHMARK.md](docs/BENCHMARK.md).
