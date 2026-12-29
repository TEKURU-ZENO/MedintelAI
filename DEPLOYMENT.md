# Running MedIntel on a desktop

MedIntel AI OCR Studio is a Windows desktop app with its own local OCR engine. Install it with
[setup.md](setup.md) and start it with `run-medintel.cmd`. To call the engine from an HIS or build the installer,
see [docs/DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md).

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

Without `MEDINTEL_API_TOKEN`, the API accepts every caller. An HIS that hosts the engine itself should set its
own token and send it in the header.

To point the desktop app at an engine started elsewhere (development, or an HIS-hosted engine), set
`MEDINTEL_API_URL` (and `MEDINTEL_API_TOKEN` if that engine needs one). Check status with `GET /health/ready`.
The active API schema is at `/openapi.json`, which needs the token when one is set.

## Models

| Model | Where it comes from |
| :--- | :--- |
| PP-OCRv6 (finds lines, reads print) | `app/ai/models/rapidocr`, in Git LFS |
| Fine-tuned TrOCR-large (reads handwriting) | `app/ai/models/trocr_medical_finetuned`, in Git LFS |
| DistilGPT-2 (spelling context) | Hugging Face cache, downloaded on first use |
| Qwen3-VL (local AI check, optional) | Hugging Face cache; never downloaded automatically |

- `TROCR_FINETUNED_MODEL_PATH` selects another handwriting checkpoint. Without it the engine looks in
  `app/ai/models/trocr_medical_finetuned`, then in the same path under `backend/`.
- If no fine-tuned checkpoint loads, the engine logs a warning and uses `TROCR_MODEL_NAME` (default
  `microsoft/trocr-base-handwritten`), then the small base model. Handwriting accuracy is much lower then.
- The desktop app sets `HTR_FIELD_CHECK`, `HTR_AI_SUGGESTIONS` and `HTR_AI_CORRECT` to `1`. Set one to `0`
  before starting the app to turn it off. Every other OCR setting is listed in
  [docs/HTR_TRAINING.md](docs/HTR_TRAINING.md).

## Troubleshooting

- "No Python environment" message: run `setup-windows.cmd`, or set `MEDINTEL_PYTHON` to a Python that has
  `backend/requirements-original.txt` installed.
- Backend started by hand fails: run it from `backend/` so that `app.main:app` resolves.
- Engine did not start: the window names the log file (`backend.log` in the app's user-data folder). Use **Restart
  the OCR engine** after fixing the cause.
- Handwriting comes out garbled: check that the weights are real files and not Git LFS pointers of about 130
  bytes. Run `git lfs pull`.
- Pages take minutes on a GPU: another program (a game launcher, a browser) may be using the card. Close it, or
  turn the local AI off.
- Linux OpenCV runtime errors: install the platform's OpenGL and GLib runtime libraries.

Do not treat health or API connectivity as evidence of OCR quality. Validate extracted content against labeled examples for each supported document type.
