"""All configuration comes from environment variables, read once here.

LGC_MODE is the one switch that changes behaviour:
  local  - filesystem storage, a fixed local identity, used for developing the
           canvas / codegen. It proves business logic only, never the auth chain.
  azure  - EasyAuth + OBO + ADLS + Cosmos + ACR. Missing settings fail loudly.
"""

import os


def _req(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required setting {name} (LGC_MODE=azure)")
    return value


MODE = os.environ.get("LGC_MODE", "").strip()
if MODE not in ("local", "azure"):
    raise RuntimeError("LGC_MODE must be set explicitly to 'local' or 'azure'")
IS_LOCAL = MODE == "local"

# LLM. "fake" is a deterministic stand-in that must be chosen explicitly.
LLM_PROVIDER = os.environ.get("LGC_LLM_PROVIDER", "azure").strip()
MODELS = [m.strip() for m in os.environ.get("LGC_MODELS", "gpt-4o-mini,gpt-4o").split(",") if m.strip()]
AZURE_OPENAI_ENDPOINT = os.environ.get("AZURE_OPENAI_ENDPOINT", "").strip()
AZURE_OPENAI_API_VERSION = os.environ.get("AZURE_OPENAI_API_VERSION", "2024-10-21").strip()
# Client id of the workload user-assigned identity (web app or job). Empty locally.
WORKLOAD_CLIENT_ID = os.environ.get("AZURE_CLIENT_ID", "").strip()

# Local mode paths.
DATA_DIR = os.environ.get("LGC_DATA_DIR", "data")
SAMPLES_FILE = os.environ.get("LGC_SAMPLES_FILE", "samples/transcripts.jsonl")
LOCAL_USER_OID = os.environ.get("LGC_LOCAL_USER_OID", "local-user")

# Where the runtime finds baked graphs (index.json + one folder per graph).
GRAPHS_DIR = os.environ.get("LGC_GRAPHS_DIR", "/app/graphs")
TRANSCRIPT_FIELD = os.environ.get("LGC_TRANSCRIPT_FIELD", "transcript")
MAX_CONCURRENCY = int(os.environ.get("LGC_MAX_CONCURRENCY", "8"))

if not IS_LOCAL:
    TENANT_ID = _req("AZURE_TENANT_ID")
    COSMOS_ENDPOINT = _req("LGC_COSMOS_ENDPOINT")
    COSMOS_DATABASE = os.environ.get("LGC_COSMOS_DATABASE", "lgc")


def load_web_settings():
    """Settings only the web app needs; called once when lgc.web starts, so a
    missing one stops the web app at boot and names itself."""
    global APP_CLIENT_ID, FIC_CLIENT_ID, STORAGE_ACCOUNT, STORAGE_FILESYSTEM
    global SUBSCRIPTION_ID, RESOURCE_GROUP, ACR_NAME, PLATFORM_IMAGE, JOB_NAME, API_APP_NAME
    # App registration that EasyAuth signs users into; also the OBO client.
    APP_CLIENT_ID = _req("LGC_APP_CLIENT_ID")
    # User-assigned identity trusted by the app registration's federated credential.
    FIC_CLIENT_ID = _req("OVERRIDE_USE_MI_FIC_ASSERTION_CLIENTID")
    STORAGE_ACCOUNT = _req("LGC_STORAGE_ACCOUNT")
    STORAGE_FILESYSTEM = os.environ.get("LGC_STORAGE_FILESYSTEM", "lgc")
    # Deploy pipeline targets.
    SUBSCRIPTION_ID = _req("LGC_SUBSCRIPTION_ID")
    RESOURCE_GROUP = _req("LGC_RESOURCE_GROUP")
    ACR_NAME = _req("LGC_ACR_NAME")
    PLATFORM_IMAGE = _req("LGC_PLATFORM_IMAGE")  # e.g. lgc:2026.12.21
    JOB_NAME = _req("LGC_JOB_NAME")
    API_APP_NAME = _req("LGC_API_APP_NAME")
