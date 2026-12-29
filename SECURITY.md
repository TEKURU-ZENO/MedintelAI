# Security notes

## Desktop engine

- The OCR engine accepts only the desktop app. It listens on loopback only, uses a new random access token on
  every launch that is never written to disk or logs, and checks the Host and Origin of every request. Other
  programs and web pages on the computer cannot submit documents to it or read results.
- The studio page runs under a Content-Security-Policy that allows connections only to that engine. The shell
  refuses camera, location, notification and similar permissions.
- Details are in [DEPLOYMENT.md](DEPLOYMENT.md), "Desktop engine and access".

## Engine hosted for an HIS

- Set `MEDINTEL_API_TOKEN` and keep it in the HIS's own secret store. Without it the API accepts every caller.
- The engine has no user accounts, roles or audit log. The HIS must authenticate users, decide who may see which
  document, and log access.
- With the token set, the API accepts only loopback Host names, so the HIS service that calls it must run on the
  same machine. Put any network access behind that service, with HTTPS and rate limiting.

## Where patient data is stored

Nothing is sent to an outside service. On the machine itself:

| Data | Where | Notes |
| :--- | :--- | :--- |
| Results (JSON and text) | `MEDINTEL_DATA_DIR`: the app's user-data folder in the desktop app, otherwise the system temp folder | Not encrypted, not deleted automatically |
| Reviewer corrections | `medintel_temp/corrections.json` in the system temp folder | Not encrypted |
| Document history | The studio's local storage | "Clear history" removes it |
| Shared text | `backend/data/medintel_shares.sqlite3` | Not encrypted; expiry stops the download but does not delete the row |
| Page images for training | `OCR_FEEDBACK_DIR` | Only with `OCR_FEEDBACK_DATASET=1`; off by default |

Use disk encryption and set a retention rule for these locations before real use.

## Share links

- Treat every share URL as a secret: anyone who has it can download the text until it expires or is revoked.
- The revocation token is separate. Never put it in the shared message or in logs.

## Before using real patient data

Have your organisation approve the full data flow and the rules that apply to it. Add retention cleanup, backup
protection and dependency scanning.
