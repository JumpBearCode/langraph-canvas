"""HTTP entrypoint for the Container App:  uvicorn lgc.serve:app

One endpoint per baked graph. POC: internal ingress only, no caller auth yet.
"""

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from . import obs, tracing
from .runner import load_graphs

tracing.require_tracing()
GRAPHS = {f"{entry['owner']}/{entry['dag_id']}": (entry, module) for entry, module in load_graphs()}
obs.event("BOOT", role="serve", graphs=len(GRAPHS))
app = FastAPI(title="langraph-canvas graphs")


class Invoke(BaseModel):
    transcript: str
    transcript_id: str | None = None


@app.get("/healthz")
def healthz():
    return {"ok": True, "graphs": len(GRAPHS)}


@app.get("/graphs")
def graphs():
    return [entry for entry, _ in GRAPHS.values()]


@app.post("/graphs/{owner}/{dag_id}/invoke")
async def invoke(owner: str, dag_id: str, body: Invoke):
    if f"{owner}/{dag_id}" not in GRAPHS:
        raise HTTPException(404, "graph is not deployed in this image")
    entry, module = GRAPHS[f"{owner}/{dag_id}"]
    result = await module.run(body.transcript, transcript_id=body.transcript_id, tags=["api"],
                              metadata={"owner": owner, "dag_version": entry["version"]})
    return {"dag_version": entry["version"], **result}
