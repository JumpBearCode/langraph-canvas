"""Logging for every process: one line per event, on stdout and in Application Insights.

    obs.event("RUN.done", run=12, graph="stanley/service-quality", ok=4990, failed=10)

prints `RUN.done run=12 graph=stanley/service-quality ok=4990 failed=10` and, in
azure mode, lands in the App Insights `traces` table with every field as a
custom dimension, so it can be queried without parsing text:

    traces | where customDimensions.event == "RUN.done" and toint(customDimensions.failed) > 0

Application Insights also records, with no code here: every HTTP request the
FastAPI apps serve, and every outgoing HTTP call (Azure OpenAI, Storage,
Cosmos, LangSmith) with its duration and status, which is where 429s show up.
"""

import json
import logging
import sys

from . import settings

logger = logging.getLogger("lgc")


def setup(role):
    """Call once, first thing in a process. `role` is web | api | batch and
    becomes the cloud role name that separates the three in App Insights."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    if settings.IS_LOCAL:
        return
    import os

    from azure.monitor.opentelemetry import configure_azure_monitor

    os.environ.setdefault("OTEL_SERVICE_NAME", f"lgc-{role}")
    configure_azure_monitor(
        connection_string=settings.APPINSIGHTS_CONNECTION_STRING,
        logger_name="lgc",  # export our events, not every library's debug chatter
        instrumentation_options={"fastapi": {"enabled": False}},  # done in instrument(), with less noise
    )


def instrument(app):
    """Record every HTTP request a FastAPI app serves (azure mode only)."""
    if settings.IS_LOCAL:
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    # Without the per-chunk "http send" / "http receive" spans: they multiply the
    # telemetry volume of every request and carry no information.
    FastAPIInstrumentor.instrument_app(app, exclude_spans=["send", "receive"])


def _text(value):
    if isinstance(value, (dict, list, tuple)):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    text = str(value)
    if text == "" or any(c in text for c in ' "\n'):
        text = json.dumps(text, ensure_ascii=False)
    return text


def _log(level, name, fields, exc_info=None):
    fields = {k: v for k, v in fields.items() if v is not None}
    line = " ".join([name] + [f"{k}={_text(v)}" for k, v in fields.items()])
    # Custom dimensions must be flat strings/numbers; prefix them so a field
    # called e.g. "name" or "module" cannot collide with logging's own attributes.
    dimensions = {"event": name, **{f"f_{k}": v if isinstance(v, (int, float, bool)) else _text(v) for k, v in fields.items()}}
    logger.log(level, line, extra=dimensions, exc_info=exc_info)


def event(name, **fields):
    _log(logging.INFO, name, fields)


def error(name, exc=None, **fields):
    """A failure path. Pass the exception to get its stack trace into App Insights."""
    if exc is not None:
        fields.setdefault("error", f"{type(exc).__name__}: {exc}")
    _log(logging.ERROR, name, fields, exc_info=exc)


def flush():
    """A job exits as soon as it is done; push buffered telemetry out first."""
    if settings.IS_LOCAL:
        return
    from opentelemetry import trace
    from opentelemetry._logs import get_logger_provider

    get_logger_provider().force_flush()
    trace.get_tracer_provider().force_flush()
