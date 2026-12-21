"""The App Service web app:  uvicorn lgc.web:app

Serves the canvas, stores DAGs as the signed-in user, runs tests in-process,
and orchestrates deploys.
"""

import json
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from . import auth, codegen, deploy, obs, settings, storage
from .dagspec import DAG_ID_RE, DagError

if not settings.IS_LOCAL:
    settings.load_web_settings()
app = FastAPI(title="langraph-canvas")
STATIC = Path(__file__).parent / "static"
obs.event("BOOT", role="web", mode=settings.MODE, llm=settings.LLM_PROVIDER, models=settings.MODELS)


@app.exception_handler(auth.AuthError)
async def _auth_error(request, err):
    return JSONResponse({"reason": err.reason, "codes": err.codes, "detail": err.detail}, status_code=401)


@app.exception_handler(storage.Forbidden)
async def _forbidden(request, err):
    return JSONResponse({"reason": "forbidden", "detail": "Storage refused: you are not the owner of this DAG."}, status_code=403)


@app.exception_handler(DagError)
async def _dag_error(request, err):
    return JSONResponse({"reason": "invalid-dag", "errors": err.errors}, status_code=422)


@app.middleware("http")
async def _access_log(request, call_next):
    started = time.monotonic()
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        obs.event("HTTP", method=request.method, path=request.url.path, status=response.status_code,
                  ms=int((time.monotonic() - started) * 1000))
    return response


def _session(request):
    """(user, store acting as that user)"""
    user = auth.principal(request)
    if settings.IS_LOCAL:
        return user, storage.LocalStore(user["oid"])
    return user, storage.AdlsStore(auth.user_credential(request, user))


def _load(raw):
    return json.loads(raw) if raw else None


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/me")
def me(request: Request):
    user, store = _session(request)
    storage.ensure_home(user)
    if store.read(f"dags/{user['oid']}/profile.json") is None:
        store.write(f"dags/{user['oid']}/profile.json", json.dumps(user).encode())
    return {"user": user, "models": settings.MODELS, "mode": settings.MODE, "llm": settings.LLM_PROVIDER}


@app.get("/api/dags")
def list_dags(request: Request):
    user, store = _session(request)
    result = []
    for owner in store.list_dir("dags"):
        profile = _load(store.read(f"dags/{owner}/profile.json")) or {}
        for dag_id in store.list_dir(f"dags/{owner}"):
            if dag_id == "profile.json":
                continue
            record = deploy.read_deployment(store, owner, dag_id)
            result.append({
                "owner": owner, "owner_name": profile.get("name", owner), "id": dag_id, "mine": owner == user["oid"],
                "deployed": record and {k: record.get(k) for k in ("version", "status", "step", "image", "deployed_at", "error")},
            })
    return sorted(result, key=lambda d: (not d["mine"], d["owner_name"], d["id"]))


@app.get("/api/dags/{owner}/{dag_id}")
def get_dag(owner: str, dag_id: str, request: Request):
    _, store = _session(request)
    dag = _load(store.read(f"dags/{owner}/{dag_id}/dag.json"))
    if dag is None:
        return JSONResponse({"reason": "not-found"}, status_code=404)
    return dag


@app.put("/api/dags/{dag_id}")
async def save_dag(dag_id: str, request: Request):
    """Save a draft into the caller's own directory. Drafts may be incomplete,
    so only the id is checked here; full validation happens at codegen."""
    user, store = _session(request)
    dag = await request.json()
    if not DAG_ID_RE.match(dag_id) or dag.get("id") != dag_id:
        raise DagError(["id must be lowercase letters, digits or '-'"])
    store.write(f"dags/{user['oid']}/{dag_id}/dag.json", json.dumps(dag, ensure_ascii=False, indent=2).encode())
    obs.event("SAVE", user=user["oid"], dag=dag_id, boxes=len(dag.get("nodes", [])))
    return {"saved": True, "owner": user["oid"]}


@app.delete("/api/dags/{owner}/{dag_id}")
def delete_dag(owner: str, dag_id: str, request: Request):
    user, store = _session(request)
    store.delete_dir(f"dags/{owner}/{dag_id}")  # Storage refuses unless the caller owns it
    obs.event("DELETE", user=user["oid"], owner=owner, dag=dag_id)
    return {"deleted": True}


@app.post("/api/codegen")
async def preview_code(request: Request):
    auth.principal(request)
    code, _ = codegen.generate(await request.json())
    return {"code": code}


@app.post("/api/test-run")
async def test_run(request: Request):
    user = auth.principal(request)
    body = await request.json()
    code, dag = codegen.generate(body["dag"])
    started = time.monotonic()
    try:
        result = await codegen.load_module(code, dag["id"]).run(
            body.get("transcript", ""), tags=["test-run"], metadata={"owner": user["oid"]}
        )
    except Exception as err:
        obs.event("TESTRUN", user=user["oid"], dag=dag["id"], outcome="failed", error=f"{type(err).__name__}: {err}")
        return JSONResponse({"reason": "run-failed", "detail": f"{type(err).__name__}: {err}"}, status_code=502)
    seconds = round(time.monotonic() - started, 2)
    obs.event("TESTRUN", user=user["oid"], dag=dag["id"], outcome="ok", seconds=seconds)
    return {**result, "seconds": seconds}


@app.get("/api/samples")
def samples(request: Request, n: int = 5):
    auth.principal(request)
    n = max(1, min(n, 20))
    if settings.IS_LOCAL:
        lines = Path(settings.SAMPLES_FILE).read_text().splitlines()[:n]
        docs = [json.loads(line) for line in lines if line.strip()]
    else:
        from azure.cosmos import CosmosClient
        from azure.identity import ManagedIdentityCredential

        container = CosmosClient(
            settings.COSMOS_ENDPOINT, credential=ManagedIdentityCredential(client_id=settings.WORKLOAD_CLIENT_ID)
        ).get_database_client(settings.COSMOS_DATABASE).get_container_client("transcripts")
        docs = list(container.query_items(f"SELECT TOP {n} * FROM c ORDER BY c._ts DESC", enable_cross_partition_query=True))
    return [{"id": d.get("id"), "transcript": d.get(settings.TRANSCRIPT_FIELD, "")} for d in docs]


@app.post("/api/dags/{dag_id}/deploy")
async def deploy_dag(dag_id: str, request: Request):
    user, store = _session(request)
    dag = await request.json()
    if dag.get("id") != dag_id:
        raise DagError(["id in the body does not match the URL"])
    record = deploy.publish(store, user, dag)
    threading.Thread(target=deploy.build_and_release, args=(store, user, dag_id), daemon=True).start()
    return record


@app.get("/api/dags/{owner}/{dag_id}/deployment")
def deployment(owner: str, dag_id: str, request: Request):
    _, store = _session(request)
    return deploy.read_deployment(store, owner, dag_id) or {}
