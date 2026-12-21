"""Settings, read once from the environment (backend/.env)."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _req(name: str, min_len: int = 0) -> str:
    v = os.environ.get(name, "")
    if len(v) < min_len:
        raise RuntimeError(f"{name} must be set in backend/.env (at least {min_len} characters)")
    return v


ENV = os.environ.get("TRACKER_ENV", "production")
DATABASE_URL = os.environ.get("TRACKER_DATABASE_URL", "")
SECRET_KEY = _req("TRACKER_SECRET_KEY", 32)
# Secret part of the Claude connector URL: https://<domain>/c/<MCP_TOKEN>/mcp
MCP_TOKEN = os.environ.get("TRACKER_MCP_TOKEN", "")
PUBLIC_URL = os.environ.get("TRACKER_PUBLIC_URL", "").rstrip("/")
# Hosts allowed to reach the MCP endpoint (comma separated), e.g. tracker.q1ssl.com
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("TRACKER_ALLOWED_HOSTS", "").split(",") if h.strip()]
COOKIE_SECURE = os.environ.get("TRACKER_COOKIE_SECURE", "true").lower() != "false"
SESSION_DAYS = int(os.environ.get("TRACKER_SESSION_DAYS", "7"))
# Screenshots and videos attached to tasks. Must be writable by the service user.
UPLOAD_DIR = Path(os.environ.get("TRACKER_UPLOAD_DIR", "/var/lib/q1-tracker/uploads" if ENV == "production" else str(BASE_DIR / "uploads")))
MAX_UPLOAD_MB = int(os.environ.get("TRACKER_MAX_UPLOAD_MB", "200"))
# Refuse uploads when the disk has less than this much free space left.
MIN_FREE_GB = float(os.environ.get("TRACKER_MIN_FREE_GB", "3"))
FRONTEND_DIR = Path(os.environ.get("TRACKER_FRONTEND_DIR", str(BASE_DIR.parent / "frontend")))

if not DATABASE_URL:
    raise RuntimeError("TRACKER_DATABASE_URL must be set in backend/.env")
if ENV == "production":
    if len(MCP_TOKEN) < 32:
        raise RuntimeError("TRACKER_MCP_TOKEN must be at least 32 random characters in production")
    if not COOKIE_SECURE:
        raise RuntimeError("TRACKER_COOKIE_SECURE=false is not allowed in production")
