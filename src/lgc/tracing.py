"""LangSmith tracing is a hard requirement for deployed runs, so check it up front."""

import os


def require_tracing():
    if os.environ.get("LGC_ALLOW_NO_TRACING") == "1":
        return False
    enabled = os.environ.get("LANGSMITH_TRACING", "").lower() == "true"
    if not enabled or not os.environ.get("LANGSMITH_API_KEY"):
        raise RuntimeError(
            "LangSmith tracing is required: set LANGSMITH_TRACING=true and LANGSMITH_API_KEY "
            "(or LGC_ALLOW_NO_TRACING=1 for an offline local run)"
        )
    return True


def flush():
    """A job exits as soon as it is done; make sure queued traces are sent first."""
    from langchain_core.tracers.langchain import wait_for_all_tracers

    wait_for_all_tracers()
