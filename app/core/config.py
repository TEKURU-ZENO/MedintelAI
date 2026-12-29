import os
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    PROJECT_NAME: str = "MedIntel AI OCR Studio"
    VERSION: str = "1.0.0"
    API_V1_STR: str = "/api/v1"
    
    
    
    class Config:
        env_file = ".env"
        extra = "ignore"

settings = Settings()

