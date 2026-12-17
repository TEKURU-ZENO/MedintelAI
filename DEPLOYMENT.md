# Local desktop runtime operations

This repository is currently maintained as a Windows Electron desktop application with a local FastAPI service. Web hosting, Docker Compose, Vercel, and installer delivery are outside this branch's current scope.

## Runtime prerequisites

- Windows 10/11, Python 3.11 64-bit, Node.js 20+
- Python dependencies in `backend/requirements-original.txt` and `backend/requirements.txt`
- Node dependencies in the root `package-lock.json`
- Sufficient local disk for Python packages and downloaded OCR model weights; TrOCR base weights are fetched from Hugging Face if not cached.

## First-time setup and launch

```powershell
cmd /c setup-windows.cmd
cmd /c run-medintel.cmd
```

The desktop app starts its own private OCR engine and opens the Electron UI. It stops the engine when the
window closes. See "Desktop engine and access" below.

## Desktop engine and access

On every launch the app does the following:

- It picks a free port on `127.0.0.1` and generates a random 256-bit access token. The engine never listens on
  another network interface.
- It starts the API with `MEDINTEL_API_TOKEN`, `CORS_ORIGINS=app://medintel` and `MEDINTEL_DATA_DIR`. The data
  folder is under the app's user-data folder, not the shared temp folder.
- It waits for `GET /health/ready`, which reports whether the printed and handwriting models actually loaded and
  whether the GPU is in use. It shows the elapsed time and the current loading step meanwhile.
- It gives the studio page the engine address and token through a restricted preload bridge (`preload.cjs`).
  Only pages served from `app://medintel/` receive them.
- It serves the page with a Content-Security-Policy that allows connections only to that engine.
- If the engine crashes, the window offers a restart. Settings → API configuration also has
  **Restart OCR engine**.
- On quit, it ends the engine's whole process tree (`taskkill /T` on Windows).

With `MEDINTEL_API_TOKEN` set, the API checks every request:

- Calls without the `X-MedIntel-Token` header get 401.
- A Host other than loopback gets 403, which blocks DNS rebinding.
- An `Origin` outside `CORS_ORIGINS` gets 403.
- `GET /health`, `GET /health/ready`, share downloads (`GET /shares/{token}`) and CORS preflights are exempt.

Without `MEDINTEL_API_TOKEN`, the API behaves as before. An HIS that hosts the engine itself can set its own
token and send it in the header.

To point the desktop app at an engine started elsewhere (development, or an HIS-hosted engine), set
`MEDINTEL_API_URL` (and `MEDINTEL_API_TOKEN` if that engine needs one). Check status with `GET /health/ready`.
The active API schema is at `/openapi.json`, which needs the token when one is set.

## Model configuration

- `TROCR_FINETUNED_MODEL_PATH`: optional local Transformers checkpoint directory. The default is the root training output `app/ai/models/trocr_medical_finetuned`, followed by the legacy `backend/app/ai/models/trocr_medical_finetuned` directory.
- `TROCR_MODEL_NAME`: base TrOCR model identifier or local directory; defaults to `microsoft/trocr-base-handwritten`.

The fine-tuned checkpoint is used only when files are present and the Transformers processor and model load successfully. Otherwise the service logs a warning and attempts the configured base model followed by its existing small-model fallback. Keep trained weights local unless separately approved for repository distribution.

## Troubleshooting

- Backend startup failures: run the command from `backend/` so `app.main:app` resolves correctly; check the installed dependencies and model download/cache.
- Engine did not start: the window names the log file (`backend.log` in the app's user-data folder). Use **Restart
  the OCR engine** after fixing the cause.
- Missing model: verify local cache/network access or set `TROCR_MODEL_NAME` to a valid local model directory.
- Linux OpenCV runtime errors: install the platform's OpenGL and GLib runtime libraries.

Do not treat health or API connectivity as evidence of OCR quality. Validate extracted content against labeled examples for each supported document type.
