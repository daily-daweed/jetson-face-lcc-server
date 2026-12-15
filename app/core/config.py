import os
import secrets
from pathlib import Path

# Root directories
APP_DIR = Path(__file__).resolve().parent.parent
BASE_DIR = APP_DIR.parent
STORAGE_DIR = Path(os.getenv("LCC_STORAGE_DIR", str(BASE_DIR / "storage")))
SNAPS_DIR = STORAGE_DIR / "snaps"
GALLERY_DIR = STORAGE_DIR / "gallery"
EXPORTS_DIR = STORAGE_DIR / "exports"

# Ensure runtime directories exist
for path in [STORAGE_DIR, SNAPS_DIR, GALLERY_DIR, EXPORTS_DIR]:
    path.mkdir(parents=True, exist_ok=True)


class Settings:
    PROJECT_NAME: str = "LCC Smart Surveillance Hub"
    VERSION: str = "1.0.0"
    API_V1_STR: str = "/api/v1"
    
    # Server network bindings
    WEB_HOST: str = os.getenv("LCC_WEB_HOST", "0.0.0.0")
    WEB_PORT: int = int(os.getenv("LCC_WEB_PORT", "8000"))
    
    TCP_INGEST_HOST: str = os.getenv("LCC_TCP_HOST", "0.0.0.0")
    TCP_INGEST_PORT: int = int(os.getenv("LCC_TCP_PORT", "9000"))
    
    # Database
    DATABASE_PATH: Path = STORAGE_DIR / "lcc.db"
    DATABASE_URL: str = f"sqlite+aiosqlite:///{DATABASE_PATH}"
    
    # JWT Security (set LCC_SECRET_KEY in production to persist sessions across restarts)
    SECRET_KEY: str = os.getenv("LCC_SECRET_KEY") or secrets.token_hex(32)
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 24 hours
    
    # Paths
    APP_DIR: Path = APP_DIR
    BASE_DIR: Path = BASE_DIR
    STORAGE_DIR: Path = STORAGE_DIR
    SNAPS_DIR: Path = SNAPS_DIR
    GALLERY_DIR: Path = GALLERY_DIR
    EXPORTS_DIR: Path = EXPORTS_DIR
    
    # Jetson Edge Gateway settings
    JETSON_GATEWAY_URL: str = os.getenv("JETSON_GATEWAY_URL", "http://127.0.0.1:8080")


settings = Settings()
