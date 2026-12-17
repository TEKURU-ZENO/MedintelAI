from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.core.config import settings
from app.core.logging import logger
from app.core.errors import install_error_handlers

import os
import tempfile
from fastapi.staticfiles import StaticFiles

app = FastAPI(
    title="OCR Document Reading System API",
    version="1.0.0",
    description="Production Document OCR Engine combining OpenCV preprocessing, RapidOCR layout detection, and TrOCR handwriting extraction.",
)
install_error_handlers(app)

# CORS Setup
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.CORS_ORIGINS.split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Added last, so it runs first: with MEDINTEL_API_TOKEN set (the desktop app sets one per launch) only callers
# holding the token, on the loopback address, from an allowed origin reach the engine. Unset, nothing changes.
from app.core.local_access import LocalAccessMiddleware
app.add_middleware(LocalAccessMiddleware,
                   allowed_origins=[origin.strip() for origin in settings.CORS_ORIGINS.split(",") if origin.strip()])

# Mount temporary directory safely for read-only serverless environments
temp_dir = os.path.join(tempfile.gettempdir(), "medintel_temp")
try:
    os.makedirs(temp_dir, exist_ok=True)
    app.mount("/temp", StaticFiles(directory=temp_dir), name="temp")
except Exception as e:
    logger.warning(f"Could not mount static temp directory: {e}")

@app.get("/health", tags=["System"])
async def health_check():
    """Returns 200 OK if OCR Document Reading System server is running."""
    logger.info("Health check endpoint pinged")
    return {"status": "ok", "system": "OCR Document Reading System", "version": "1.0.0"}

@app.get("/health/ready", tags=["System"])
async def readiness():
    """Which recognisers actually loaded (not just that Python started): the desktop app shows this at start-up."""
    try:
        from app.api.ocr import ocr_service
        engine = ocr_service.controller.ocr_engine
        models = {
            "printed_ocr": getattr(engine, "_rapid_ocr", None) is not None,
            "handwriting_ocr": getattr(engine, "_trocr_model", None) is not None,
            "gpu": bool(getattr(engine, "use_gpu", False)),
        }
    except Exception as e:  # the OCR router failed to import: report it instead of a bare 500
        logger.warning(f"Readiness check failed: {e}")
        return {"ready": False, "models": {}, "detail": "The OCR engine failed to load; see the backend log."}
    return {"ready": models["printed_ocr"], "models": models}

from app.api.ocr import router as ocr_router
app.include_router(ocr_router, prefix="/ocr", tags=["OCR Document Reading System"])

# Share-link endpoints are added without replacing the existing OCR engine.
try:
    from sharing import router as sharing_router
    app.include_router(sharing_router)
except ImportError as exc:
    logger.warning(f"Share-link router not mounted: {exc}")

try:
    from app.api.auth import router as auth_router
    app.include_router(auth_router, prefix="/auth", tags=["Authentication"])
except Exception as e:
    logger.warning(f"Auth router not mounted: {e}")
