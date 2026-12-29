from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.core.config import settings
from app.core.logging import logger

import os
import tempfile
from fastapi.staticfiles import StaticFiles

app = FastAPI(
    title="MedIntel AI OCR Studio API",
    version="1.0.0",
    description="Production Document OCR Engine combining OpenCV preprocessing, RapidOCR layout detection, and TrOCR handwriting extraction.",
)

# CORS Setup
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:3000", "*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount temporary directory safely for read-only serverless environments
temp_dir = os.path.join(tempfile.gettempdir(), "medintel_temp")
try:
    os.makedirs(temp_dir, exist_ok=True)
    app.mount("/temp", StaticFiles(directory=temp_dir), name="temp")
except Exception as e:
    logger.warning(f"Could not mount static temp directory: {e}")

@app.get("/health", tags=["System"])
async def health_check():
    """Returns 200 OK if MedIntel AI OCR Studio server is running."""
    logger.info("Health check endpoint pinged")
    return {"status": "ok", "system": "MedIntel AI OCR Studio", "version": "1.0.0"}

from app.api.ocr import router as ocr_router
app.include_router(ocr_router, prefix="/ocr", tags=["MedIntel AI OCR Studio"])



