"""HTTP entrypoint of the Container App:  uvicorn container.api:app

    POST /run/{owner}/{graph}    run one deployed graph on one transcript
    GET  /graphs                 what is deployed

Nothing is baked into the image. Each request looks the graph up in Postgres
and loads its code from Blob Storage the first time it sees that version, so a
Deploy from the canvas is live here without a restart.

azure mode: the Container App's built-in Entra auth rejects unauthenticated
callers before they reach this code. Any signed-in user of the app may run any
graph for now.
"""

import asyncio
import time

from shared import obs

obs.setup("api")  # first: everything imported below may log

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from graph import tracing
from shared import db, settings

from . import cosmos, loader

TRACED = tracing.require_tracing()
app = FastAPI(title="langraph-canvas runtime")
obs.instrument(app)
data = cosmos.open_data()
obs.event("BOOT", role="api", mode=settings.MODE, llm=settings.LLM_PROVIDER, traced=TRACED)


class RunRequest(BaseModel):
    transcript: str | None = None     # the text itself, or ...
    transcript_id: str | None = None  # ... the id of a transcript to read from Cosmos
    save: bool = False                # also store the result as an insight (needs transcript_id)


def _find(owner, name):
    with db.connect() as conn:
        return db.get_graph(conn, name, alias=owner)


def _list():
    with db.connect() as conn:
        return db.list_graphs(conn)


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/graphs")
def graphs():
    return [
        {"run": f"/run/{g['owner_alias']}/{g['name']}", "version": g["version"], "deployed_at": g["deployed_at"]}
        for g in _list()
    ]


@app.post("/run/{owner}/{name}")
async def run(owner: str, name: str, body: RunRequest, request: Request):
    caller = request.headers.get("x-ms-client-principal-id")  # set by the platform's auth; absent locally
    label = f"{owner}/{name}"
    if body.transcript is None and not body.transcript_id:
        raise HTTPException(422, "send 'transcript' (the text) or 'transcript_id'")
    if body.save and not body.transcript_id:
        raise HTTPException(422, "'save' needs a transcript_id to link the insight to")

    graph = await asyncio.to_thread(_find, owner, name)
    if graph is None:
        raise HTTPException(404, f"no deployed graph {label}")
    module = await asyncio.to_thread(loader.load, graph)

    text = body.transcript
    if text is None:
        doc = await asyncio.to_thread(data.get_transcript, body.transcript_id)
        if doc is None:
            raise HTTPException(404, f"no transcript {body.transcript_id}")
        text = doc.get(settings.TRANSCRIPT_FIELD) or ""

    started = time.monotonic()
    try:
        result = await module.run(
            text, transcript_id=body.transcript_id, tags=["api"],
            metadata={"graph": label, "graph_version": graph["version"], "caller": caller},
        )
        if body.save:
            await asyncio.to_thread(data.save_insight, cosmos.insight(graph, body.transcript_id, result))
    except Exception as err:
        obs.error("API.run", err, graph=label, version=graph["version"], caller=caller, transcript=body.transcript_id)
        raise HTTPException(502, f"{type(err).__name__}: {err}") from err
    obs.event("API.run", graph=label, version=graph["version"], caller=caller, transcript=body.transcript_id,
              saved=body.save, ms=int((time.monotonic() - started) * 1000),
              tokens_in=result["tokens_in"], tokens_out=result["tokens_out"])
    return {"graph": label, "version": graph["version"], **result}
