"""LangSmith tracing. Deployed runs must be traced, so the container side
checks this at startup instead of discovering missing traces a week later.

    LANGSMITH_TRACING=true + LANGSMITH_API_KEY   -> traced
    LGC_ALLOW_NO_TRACING=1                       -> explicitly untraced (local runs,
                                                    or before the API key has been provisioned)
    anything else                                -> the process refuses to start
"""

import os


def require_tracing():
    """True when runs will be traced. Raises when tracing is neither on nor explicitly waived."""
    enabled = os.environ.get("LANGSMITH_TRACING", "").lower() == "true"
    if enabled and os.environ.get("LANGSMITH_API_KEY"):
        return True
    if os.environ.get("LGC_ALLOW_NO_TRACING") == "1":
        return False
    raise RuntimeError(
        "LangSmith tracing is required: set LANGSMITH_TRACING=true and LANGSMITH_API_KEY, "
        "or LGC_ALLOW_NO_TRACING=1 to run without it on purpose"
    )


def flush():
    """A job exits as soon as it is done; make sure queued traces are sent first."""
    from langchain_core.tracers.langchain import wait_for_all_tracers

    wait_for_all_tracers()
