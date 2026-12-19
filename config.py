import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv


load_dotenv(Path(__file__).resolve().parent / ".env", override=True)


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY") or os.urandom(32)
    MONGODB_URI = os.environ.get("MONGODB_URI", "")
    MONGODB_DB_NAME = os.environ.get("MONGODB_DB_NAME", "")
    MONGODB_DEFER_INITIALIZATION = False
    MONGODB_SERVER_SELECTION_TIMEOUT_MS = 3000
    MONGODB_CONNECT_TIMEOUT_MS = 3000
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    PERMANENT_SESSION_LIFETIME = timedelta(days=30)
