"""
Local access guard for the OCR API when it runs as the desktop app's private engine (or inside an HIS host).

Off unless MEDINTEL_API_TOKEN is set, so an HIS that already calls the API keeps working unchanged. When set
(the desktop app sets a fresh random token on every launch):
  - every request must carry `X-MedIntel-Token: <token>` (constant-time compare), except
      GET /health            liveness, no patient data
      GET /health/ready      which models loaded, no patient data
      GET /shares/{token}    a share link is itself an unguessable capability URL
      OPTIONS preflights     the browser sends them without custom headers
  - the Host header must name the loopback address, so a web page cannot reach the engine through
    DNS rebinding (evil.example resolving to 127.0.0.1)
  - a request that carries an Origin must come from an allowed origin; CORS alone only stops a page from
    reading the answer, not the request (an upload) from running
Rejections are 401 / 403 JSON in the API's error shape and are logged without request contents.
"""
import hmac
import json
import os
from typing import Iterable, Optional

TOKEN_HEADER = b"x-medintel-token"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
PUBLIC_GET = ("/health", "/health/ready")


def _error(status: int, code: str, message: str):
    body = json.dumps({"success": False, "error": {"code": code, "message": message, "details": {}}}).encode()
    return status, body


class LocalAccessMiddleware:
    def __init__(self, app, token: Optional[str] = None, allowed_origins: Iterable[str] = ()):
        self.app = app
        self.token = (token if token is not None else os.getenv("MEDINTEL_API_TOKEN", "")).strip()
        self.origins = {o.strip().rstrip("/") for o in allowed_origins if o and o.strip()}

    def _check(self, scope) -> Optional[tuple]:
        if not self.token:
            return None
        method = scope.get("method", "GET")
        path = scope.get("path", "")
        headers = {k.lower(): v for k, v in scope.get("headers") or []}
        host = headers.get(b"host", b"").decode("latin-1").lower()
        hostname = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
        if hostname not in LOOPBACK_HOSTS:
            return _error(403, "HOST_NOT_ALLOWED", "The OCR engine only answers on the loopback address.")
        origin = headers.get(b"origin", b"").decode("latin-1").rstrip("/")
        if origin and origin != "null" and origin not in self.origins:
            return _error(403, "ORIGIN_NOT_ALLOWED", "This origin may not call the OCR engine.")
        if method == "OPTIONS":
            return None
        if method == "GET" and (path in PUBLIC_GET or path.startswith("/shares/")):
            return None
        sent = headers.get(TOKEN_HEADER, b"")
        if not sent or not hmac.compare_digest(sent, self.token.encode()):
            return _error(401, "LOCAL_TOKEN_REQUIRED", "Missing or wrong local access token.")
        return None

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        rejected = self._check(scope)
        if rejected is None:
            return await self.app(scope, receive, send)
        status, body = rejected
        from app.core.logging import logger
        logger.warning("Local access refused: %s %s (%s)", scope.get("method"), scope.get("path"), status)
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
