"""Configuration: environment variables, read once, here and nowhere else.

LGC_MODE picks the surroundings:
  local  - DAGs and transcripts are files under data/, the user is a fixed
           local identity, Postgres takes a password (see compose.yaml).
           Proves business logic only, never the auth chain.
  azure  - EasyAuth + OBO + ADLS + Cosmos, Postgres with a managed identity.

A setting that is required in the chosen mode stops the process at startup and
names itself. Nothing falls back to a guess.
"""

import os


def get(name, default=""):
    return os.environ.get(name, default).strip()


def require(name):
    value = get(name)
    if not value:
        raise RuntimeError(f"Missing required setting {name} (LGC_MODE={MODE})")
    return value


MODE = get("LGC_MODE")
if MODE not in ("local", "azure"):
    raise RuntimeError("LGC_MODE must be set explicitly to 'local' or 'azure'")
IS_LOCAL = MODE == "local"

# ---- LLM. "fake" is a deterministic stand-in and must be chosen explicitly.
LLM_PROVIDER = get("LGC_LLM_PROVIDER", "azure")
MODELS = [m.strip() for m in get("LGC_MODELS", "gpt-4.1-mini").split(",") if m.strip()]
AZURE_OPENAI_ENDPOINT = get("AZURE_OPENAI_ENDPOINT")
AZURE_OPENAI_API_VERSION = get("AZURE_OPENAI_API_VERSION", "2024-10-21")

# ---- Postgres: the registry of deployed graphs, schedules and run history.
PG_HOST = require("LGC_PG_HOST")
PG_PORT = int(get("LGC_PG_PORT", "5432"))
PG_DATABASE = get("LGC_PG_DATABASE", "lgc")
PG_USER = require("LGC_PG_USER")  # azure: the name of the managed identity

# ---- Batch behaviour.
TRANSCRIPT_FIELD = get("LGC_TRANSCRIPT_FIELD", "transcript")
MAX_CONCURRENCY = int(get("LGC_MAX_CONCURRENCY", "8"))
# A transcript that keeps failing (e.g. blocked by a content filter) is retried
# on this many runs, then left alone so it cannot hold up everything behind it.
MAX_ATTEMPTS = int(get("LGC_MAX_ATTEMPTS", "3"))

if IS_LOCAL:
    PG_PASSWORD = require("LGC_PG_PASSWORD")
    DATA_DIR = get("LGC_DATA_DIR", "data")
    SAMPLES_FILE = get("LGC_SAMPLES_FILE", "samples/transcripts.jsonl")
    LOCAL_USER = {"oid": get("LGC_LOCAL_USER_OID", "local-user"), "name": "Local Developer", "upn": "local@dev"}
else:
    # Client id of this workload's user-assigned identity (web app, or the container side).
    WORKLOAD_CLIENT_ID = require("AZURE_CLIENT_ID")
    STORAGE_ACCOUNT = require("LGC_STORAGE_ACCOUNT")
    STORAGE_FILESYSTEM = get("LGC_STORAGE_FILESYSTEM", "lgc")
    COSMOS_ENDPOINT = require("LGC_COSMOS_ENDPOINT")
    COSMOS_DATABASE = get("LGC_COSMOS_DATABASE", "lgc")
    APPINSIGHTS_CONNECTION_STRING = require("APPLICATIONINSIGHTS_CONNECTION_STRING")


def load_appservice_settings():
    """Settings only the App Service needs. Called once when appservice.main
    starts, so a missing one stops the web app at boot."""
    global RUNTIME_API_URL, TENANT_ID, APP_CLIENT_ID, FIC_CLIENT_ID, BATCH_JOB_RESOURCE_ID
    # Base URL of the container-side API (container/api.py).
    RUNTIME_API_URL = require("LGC_RUNTIME_API_URL").rstrip("/")
    if IS_LOCAL:
        return
    TENANT_ID = require("AZURE_TENANT_ID")
    # App registration that EasyAuth signs users into; also the OBO client.
    APP_CLIENT_ID = require("LGC_APP_CLIENT_ID")
    # User-assigned identity trusted by the app registration's federated credential.
    FIC_CLIENT_ID = require("OVERRIDE_USE_MI_FIC_ASSERTION_CLIENTID")
    # ARM id of the Container Apps job, so "Run now" can start it without waiting for its timer.
    BATCH_JOB_RESOURCE_ID = require("LGC_BATCH_JOB_RESOURCE_ID")
