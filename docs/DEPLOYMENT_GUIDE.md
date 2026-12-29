# HIS integration and packaging

For running the desktop app, see [DEPLOYMENT.md](../DEPLOYMENT.md).

## Calling the engine from an HIS

1. Run the engine on the same machine as the HIS service that calls it, from `backend/`:

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```

2. Set these variables for that process:

   | Variable | Purpose |
   | :--- | :--- |
   | `MEDINTEL_API_TOKEN` | Secret the HIS sends as `X-MedIntel-Token` on every request |
   | `CORS_ORIGINS` | Allowed page origins, comma separated, if a browser page calls the engine |
   | `MEDINTEL_DATA_DIR` | A protected folder for results |
   | `OCR_FORMAT_TEMPLATE` | The hospital's section template (JSON) |
   | `OCR_FORMULARY` | The hospital's drug list, one name per line or CSV |
   | `HTR_FIELD_CHECK`, `HTR_AI_SUGGESTIONS`, `HTR_AI_CORRECT` | `1` turns on the local AI; off by default outside the desktop app |

3. Wait for `GET /health/ready` to return `"ready": true`.
4. Send the document:

   ```powershell
   curl.exe -H "X-MedIntel-Token: $env:MEDINTEL_API_TOKEN" -F "file=@scan.jpg" http://127.0.0.1:8000/ocr/extract
   ```

Use these parts of the response:

| Key | Use |
| :--- | :--- |
| `formatted_text`, `sections` | Text to show, and the same content by section for an HIS form |
| `fields` | Facts to file, each with its evidence and `verification_status` |
| `reliability` | Whether the page needs a person before anything is filed |
| `blocks[].review`, `unread_lines` | Words and lines to check |

Do not file a critical field on its own. The engine never marks a field `confirmed`; that needs a person. See
[FIELD_EVIDENCE.md](FIELD_EVIDENCE.md).

## Building the Windows installer

```powershell
cmd /c build-windows-installer.cmd
```

The installer is written to `release/`. It contains only the studio and the desktop shell. **It does not include
the Python engine or the models**, so an installed copy needs `MEDINTEL_API_URL` set to a running engine (and
`MEDINTEL_API_TOKEN` if that engine has one). Bundling the engine is still to be done.

There is no packaged SDK or in-HIS overlay yet; the HTTP API is the integration point.
