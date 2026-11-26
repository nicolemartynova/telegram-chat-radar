import os
from pathlib import Path
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent.parent


def load_env(path=BASE_DIR / ".env"):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env()
API_ID = int(os.environ.get("API_ID") or 0)
API_HASH = os.environ.get("API_HASH", "")
WEB_USER = os.environ.get("WEB_USER", "radar")
WEB_PASSWORD = os.environ.get("WEB_PASSWORD", "")
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8080"))
TZ = ZoneInfo(os.environ.get("TIMEZONE", "UTC"))
DATA_DIR = Path(os.environ.get("DATA_DIR") or BASE_DIR / "data").expanduser()
SESSIONS_DIR = DATA_DIR / "sessions"
DB_PATH = DATA_DIR / "radar.sqlite3"
