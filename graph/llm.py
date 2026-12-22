"""The one place generated graphs get their chat model from."""

import re
from functools import lru_cache

from shared import settings


@lru_cache(maxsize=64)
def make_llm(model, temperature=0.0):
    if settings.LLM_PROVIDER == "fake":
        return FakeChatModel(model)
    if settings.LLM_PROVIDER != "azure":
        raise RuntimeError(f"Unknown LGC_LLM_PROVIDER {settings.LLM_PROVIDER!r}")
    if not settings.AZURE_OPENAI_ENDPOINT:
        raise RuntimeError("AZURE_OPENAI_ENDPOINT is not set")
    # Imported here so a local run with the fake provider never needs Azure auth.
    from azure.identity import DefaultAzureCredential, get_bearer_token_provider
    from langchain_openai import AzureChatOpenAI

    # azure mode: this workload's managed identity. local mode with the real
    # provider: whoever is signed in with `az login`.
    credential = DefaultAzureCredential(
        managed_identity_client_id=None if settings.IS_LOCAL else settings.WORKLOAD_CLIENT_ID
    )
    return AzureChatOpenAI(
        azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
        azure_deployment=model,
        api_version=settings.AZURE_OPENAI_API_VERSION,
        azure_ad_token_provider=get_bearer_token_provider(
            credential, "https://cognitiveservices.azure.com/.default"
        ),
        temperature=temperature,
        # The openai client honours Retry-After on 429, so a batch that runs
        # into the deployment's TPM limit slows down instead of failing.
        max_retries=8,
        timeout=120,
    )


class FakeChatModel:
    """Deterministic stand-in for wiring tests. No network, no tokens.

    A prompt box answers with a short echo of what it was asked. A categorize
    box picks the first category whose name appears in the input after the
    marker `pick:` (e.g. a transcript containing `pick:no`), else the first one.
    """

    def __init__(self, model):
        self.model = model

    async def ainvoke(self, messages, config=None):
        from langchain_core.messages import AIMessage

        text = " ".join(str(m.content) for m in messages)
        return AIMessage(content=f"[{self.model}] {' '.join(text.split())[:600]}")

    def with_structured_output(self, schema):
        return _FakeStructured(schema)


class _FakeStructured:
    def __init__(self, schema):
        self.schema = schema

    async def ainvoke(self, messages, config=None):
        categories = self.schema.model_fields["category"].annotation.__args__
        text = " ".join(str(m.content) for m in messages)
        picked = categories[0]
        for wanted in re.findall(r"pick:([A-Za-z0-9_-]+)", text):
            if wanted in categories:
                picked = wanted
                break
        return self.schema(category=picked, reason="fake model")
