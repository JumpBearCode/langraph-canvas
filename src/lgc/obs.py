"""Structured one-line logs: `NAME k=v k=v`. Goes to stdout so App Service /
Container Apps ship it to Log Analytics without any SDK or sampling."""

import json
import logging
import sys

_handler = logging.StreamHandler(sys.stdout)
_handler.setFormatter(logging.Formatter("%(message)s"))
logger = logging.getLogger("lgc")
if not logger.handlers:
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def _fmt(value):
    if isinstance(value, (dict, list, tuple)):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    text = str(value)
    if text == "" or any(c in text for c in ' "\n'):
        text = json.dumps(text, ensure_ascii=False)
    return text


def event(name, **fields):
    """event("OBO", outcome="ok", ms=12) -> `OBO outcome=ok ms=12`"""
    logger.info(" ".join([name] + [f"{k}={_fmt(v)}" for k, v in fields.items() if v is not None]))
