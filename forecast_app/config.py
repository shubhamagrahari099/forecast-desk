"""Every runtime setting, in one place.

The same code runs in three places; only the environment differs:

    local   Mac demo. SQLite queue, uploads straight to the API, passwordless demo users.
            ./start.sh            (loads config/local.env)
    live    Mac API and worker against the AWS data stack (real S3 + SQS).
            ./start-aws.sh        (scripts/live.py fills the stack outputs)
    aws     EC2 host. systemd loads /etc/forecast.env (see config/aws.env.example).

Values are read from the environment when used, never cached at import, so tests and scripts can
change them. bootstrap() optionally fills unset keys from config/<FORECAST_PROFILE>.env and from a
gitignored .env for secrets such as LLM_API_KEY. Variables already set always win.
"""



# This reads the application's settings.

# For example:
# - Which database to use
# - Which AWS region to use
# - Which AI model to use
# - Whether Bedrock is enabled
# - Whether chat is enabled
# - Where local models are stored
# - Which S3 bucket to use
# - Which SQS queue to use
# Imagine changing televisions using a remote control.

# The configuration changes application behavior without requiring you to rewrite the program.

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "GenAI_AWS_Developer_Pack" / "data"
INDEX_HTML = ROOT / "index.html"
LOCAL_MODELS_SCRIPT = Path(__file__).resolve().parent / "chat" / "local_models.py"

SLOTS = 8                     # forecast tasks in flight per worker (lab limit)
UPLOAD_LIMIT = 1_000_000      # bytes
SESSION_SECONDS = 8 * 3600
USERS = ("A", "B")
VISIBILITY_SECONDS = 60       # SQS visibility for one forecast task


# Loading ---------------------------------------------------------------------------------------

def load_env_file(path, override=False):
    """Read KEY=VALUE lines (an optional leading 'export ' and quotes are accepted)."""
    path = Path(path)
    if not path.is_file():
        return False
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        key, value = key.strip(), value.strip().strip("'\"")
        if override or key not in os.environ:
            os.environ[key] = value
    return True


def bootstrap():
    """Called by entry points only (app.py, forecast.py, scripts), never on import."""
    profile = os.getenv("FORECAST_PROFILE")
    if profile:
        if not load_env_file(ROOT / "config" / f"{profile}.env"):
            raise SystemExit(f"Unknown profile {profile!r}: config/{profile}.env not found")
    load_env_file(os.getenv("FORECAST_SECRETS", ROOT / ".env"))


# Accessors -------------------------------------------------------------------------------------

def get(name, default=None):
    value = os.getenv(name)
    return default if value in (None, "") else value


def flag(name, default=False):
    value = get(name)
    return default if value is None else value.lower() in ("1", "true", "yes", "on")


def aws():
    """S3 uploads, SQS queue and password login. Otherwise everything stays on this machine."""
    return get("FORECAST_MODE", "local") == "aws"


def db_path():
    """Relative paths are taken from the repo root, so scripts work from any directory."""
    return ROOT / get("FORECAST_DB", "local.sqlite")


def password(user):
    return get("PASSWORD_" + user)


def region():
    return get("AWS_DEFAULT_REGION", "ap-southeast-2")


def upload_bucket():
    return os.environ["UPLOAD_BUCKET"]


def queue_url():
    return os.environ["QUEUE_URL"]


def heartbeat_seconds():
    return float(get("VISIBILITY_HEARTBEAT", 20))


def worker_delay():
    """Artificial per-task delay so polling is visible in demos."""
    return float(get("WORKER_DELAY", 0.06))


def cloudwatch_export():
    return flag("CW_EXPORT")


# Chat ------------------------------------------------------------------------------------------

def chat_enabled():
    return flag("ENABLE_CHAT")


def use_bedrock():
    """Try Bedrock first. Default on in aws mode, off locally (no AWS calls from a laptop demo)."""
    return flag("USE_BEDROCK", aws())


def local_fallback():
    """When Bedrock is skipped or fails, use the external API and local models."""
    return flag("LOCAL_FALLBACK")


def bedrock_retry_seconds():
    """After Bedrock refuses a request (no quota, no access), skip it for this long."""
    return float(get("BEDROCK_RETRY_SECONDS", 300))


def local_chat():
    """Use the on-host chat model (Qwen). Default: only when no external API is configured."""
    return flag("LOCAL_CHAT", api() is None)


def chat_model():
    return get("CHAT_MODEL", "amazon.nova-micro-v1:0")


def embed_model():
    return get("EMBED_MODEL", "amazon.titan-embed-text-v2:0")


def chat_prompt():
    return get("CHAT_PROMPT", "v2")


def model_root():
    """Local model files: MODEL_ROOT, else ./.models in a checkout, else the EC2 install path."""
    configured = get("MODEL_ROOT")
    if configured:
        return Path(configured)
    checkout = ROOT / ".models"
    return checkout if checkout.exists() else Path("/opt/forecast-models")


def local_chat_file():
    return get("LOCAL_CHAT_MODEL", "qwen-chat.gguf")


def local_timeout():
    return int(get("LOCAL_TIMEOUT", 90))


def api():
    """External OpenAI-compatible chat API (Groq, xAI, ...). None unless key and model are set."""
    key, model = get("LLM_API_KEY"), get("LLM_API_MODEL")
    if not (key and model):
        return None
    return dict(key=key, model=model,
                base=get("LLM_API_BASE", "https://api.x.ai/v1").rstrip("/"),
                max_tokens=int(get("LLM_API_MAX_TOKENS", 1024)),
                timeout=float(get("LLM_API_TIMEOUT", 30)),
                reasoning_effort=get("LLM_API_REASONING_EFFORT"))


def summary():
    """Non-secret view of the active configuration, for /config and startup logs."""
    external = api()
    return dict(mode="aws" if aws() else "local", chat=chat_enabled(), bedrock=use_bedrock(),
                fallback=local_fallback(), api=external["model"] if external else None,
                models=str(model_root()))
