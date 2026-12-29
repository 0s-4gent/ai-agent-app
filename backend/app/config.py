"""Environment-based configuration for AuraAI.

No secret is hard-coded. The same settings work locally, in Docker, on a free
VPS, or on a notebook. Set PUBLIC_BASE_URL to the public HTTPS origin when
deploying so OAuth redirects and secure cookies work correctly.
"""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = Path(os.environ.get("FRONTEND_DIR", str(BASE_DIR.parent / "frontend"))).expanduser()
DATA_DIR = Path(os.environ.get("DATA_DIR", str(BASE_DIR / "data"))).expanduser()
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "app.db"

APP_NAME = "AuraAI"
APP_VERSION = "1.0.0"
# Use a stable generated development key rather than invalidating every session
# on restart. Production deployments should still set SECRET_KEY explicitly.
def _session_secret() -> str:
    configured = os.environ.get("SECRET_KEY")
    if configured:
        return configured
    path = DATA_DIR / ".secret_key"
    try:
        existing = path.read_text().strip()
        if existing:
            return existing
    except FileNotFoundError:
        pass
    generated = secrets.token_hex(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(generated)
        return generated
    except FileExistsError:
        try:
            return path.read_text().strip() or generated
        except FileNotFoundError:
            return generated


def _public_base_url() -> str:
    """Resolve the public origin used for OAuth redirects and secure cookies.

    PUBLIC_BASE_URL always wins. When it is not set, the platform's own address
    is used, so a first deploy on Render works before you copy the URL into the
    environment. The final fallback is local development.
    """
    configured = os.environ.get("PUBLIC_BASE_URL", "").strip()
    if configured:
        return configured.rstrip("/")
    for name in ("RENDER_EXTERNAL_URL", "AURAAI_PUBLIC_URL"):
        value = os.environ.get(name, "").strip()
        if value:
            return value.rstrip("/")
    return "http://localhost:8000"


def _platform() -> str:
    """Report the hosting platform so /api/health identifies a backup host."""
    if os.environ.get("RENDER"):
        return "render"
    if os.environ.get("BLITZ") or os.environ.get("BLITZ_CLOUD"):
        return "blitz.cloud"
    return os.environ.get("AURAAI_PLATFORM", "self-hosted")


SECRET_KEY = _session_secret()
SESSION_MAX_AGE = 60 * 60 * 24 * 30
PUBLIC_BASE_URL = _public_base_url()
PLATFORM = _platform()
# primary | backup | "" — a label for your own deployment order. It changes
# nothing in the app's behaviour; it only appears in /api/health.
DEPLOY_ROLE = os.environ.get("AURAAI_DEPLOY_ROLE", "").strip().lower()

# Android wrapper (Trusted Web Activity). Set both values to serve
# /.well-known/assetlinks.json so the wrapper opens without a browser bar.
ANDROID_PACKAGE_NAME = os.environ.get("ANDROID_PACKAGE_NAME", "").strip()
ANDROID_SHA256_CERT_FINGERPRINT = os.environ.get("ANDROID_SHA256_CERT_FINGERPRINT", "").strip()
ANDROID_ASSETLINKS_JSON = os.environ.get("ANDROID_ASSETLINKS_JSON", "").strip()

# Google sign-in and Google Workspace plugins share one OAuth client.
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "")
GOOGLE_REDIRECT_URI = f"{PUBLIC_BASE_URL}/api/auth/google/callback"
GOOGLE_PLUGIN_REDIRECT_URI = f"{PUBLIC_BASE_URL}/api/plugins/oauth/callback"

# Optional OAuth clients for the other plugins.
DROPBOX_CLIENT_ID = os.environ.get("DROPBOX_CLIENT_ID", "")
DROPBOX_CLIENT_SECRET = os.environ.get("DROPBOX_CLIENT_SECRET", "")
NOTION_CLIENT_ID = os.environ.get("NOTION_CLIENT_ID", "")
NOTION_CLIENT_SECRET = os.environ.get("NOTION_CLIENT_SECRET", "")
LINEAR_CLIENT_ID = os.environ.get("LINEAR_CLIENT_ID", "")
LINEAR_CLIENT_SECRET = os.environ.get("LINEAR_CLIENT_SECRET", "")
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "")

# Optional custom main model. Built-in real provider routes are enabled separately
# by FREE_ROUTING_ENABLED. For a local model server, set LLM_BASE_URL and
# LLM_ALLOW_NO_KEY=true.
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "qwen3-8b")
LLM_ALLOW_NO_KEY = os.environ.get("LLM_ALLOW_NO_KEY", "false").lower() == "true"
LLM_ENABLED = os.environ.get(
    "LLM_ENABLED", "true"
).lower() == "true" or (LLM_ALLOW_NO_KEY and bool(LLM_BASE_URL))
# The normal path uses real providers. A keyword demo is opt-in only.
OFFLINE_DEMO = os.environ.get("OFFLINE_DEMO", "false").lower() == "true"
FREE_ROUTING_ENABLED = os.environ.get("FREE_ROUTING_ENABLED", "true").lower() == "true"

# Optional self-hosted TTS. Browser speech is the zero-cost default.
TTS_BASE_URL = os.environ.get("TTS_BASE_URL", "")
TTS_API_KEY = os.environ.get("TTS_API_KEY", "")
TTS_VOICE = os.environ.get("TTS_VOICE", "af_heart")

ENABLE_DEV_LOGIN = os.environ.get("ENABLE_DEV_LOGIN", "true").lower() == "true"
MAX_MESSAGE_CHARS = int(os.environ.get("MAX_MESSAGE_CHARS", "12000"))
LOG_LEVEL = os.environ.get("LOG_LEVEL", "info")
