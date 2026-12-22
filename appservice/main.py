"""The App Service:  uvicorn appservice.main:app

What users open in the browser. It does two jobs:
  canvas         draw a DAG, save it, Test Run it against the LLM
  control plane  deploy a DAG, schedule it, start it, watch its runs

Handlers that wait on the LLM or on the runtime API are `async def`.
Handlers that call blocking SDKs (Storage, Postgres) are plain `def`, which
FastAPI runs in a thread pool. Neither kind holds up the other.
"""

import json
import time
from pathlib import Path

from shared import obs

obs.setup("web")  # first: everything imported below may log

import psycopg
from fastapi import Body, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from graph import codegen, tracing
from graph.dagspec import DAG_ID_RE, DagError
from shared import db, settings

from . import auth, dag_store, deploy, run_results, runtime

settings.load_appservice_settings()
# Same rule as the container side: traced to LangSmith, or untraced on purpose.
TRACED = tracing.require_tracing()
app = FastAPI(title="langraph-canvas")
obs.instrument(app)
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")
obs.event("BOOT", role="web", mode=settings.MODE, llm=settings.LLM_PROVIDER, models=settings.MODELS, traced=TRACED)


def _problem(status, reason, detail=None, **extra):
    return JSONResponse({"reason": reason, "detail": detail, **extra}, status_code=status)


@app.exception_handler(auth.AuthError)
async def _auth_error(request, err):
    return _problem(401, err.reason, err.detail, codes=err.codes)


@app.exception_handler(dag_store.Forbidden)
async def _forbidden(request, err):
    return _problem(403, "forbidden", "Storage refused: you are not the owner of this DAG.")


@app.exception_handler(DagError)
async def _dag_error(request, err):
    return _problem(422, "invalid-dag", errors=err.errors)


@app.exception_handler(Exception)
async def _unexpected(request, err):
    obs.error("HTTP.500", err, method=request.method, path=request.url.path)
    return _problem(500, "server-error", f"{type(err).__name__}: {err}")


# ---------------------------------------------------------------- who is calling

_aliases = {}  # object id -> alias, so Postgres is asked once per user per process


def _user(request):
    """{"oid", "name", "upn", "alias"} of the signed-in user."""
    user = auth.principal(request)
    if user["oid"] not in _aliases:
        with db.connect() as conn:
            _aliases[user["oid"]] = db.upsert_user(conn, user)
    return dict(user, alias=_aliases[user["oid"]])


def _session(request):
    """(user, DAG store acting as that user)"""
    user = _user(request)
    if settings.IS_LOCAL:
        return user, dag_store.LocalStore(user["oid"])
    return user, dag_store.AdlsStore(auth.user_credential(request, user))


# ---------------------------------------------------------------- pages

@app.get("/")
def canvas_page():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/jobs")
def jobs_page():
    return FileResponse(STATIC / "jobs.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/me")
def me(request: Request):
    user = _user(request)
    dag_store.ensure_home(user)
    return {"user": user, "models": settings.MODELS, "mode": settings.MODE, "llm": settings.LLM_PROVIDER, "traced": TRACED}


# ---------------------------------------------------------------- canvas: DAG drafts

@app.get("/api/dags")
def list_dags(request: Request):
    user, store = _session(request)
    with db.connect() as conn:
        names = db.user_names(conn)
        deployed = {(g["owner_oid"], g["name"]): g["version"] for g in db.list_graphs(conn)}
    result = []
    for owner in store.list_dir("dags"):
        for dag_id in store.list_dir(f"dags/{owner}"):
            result.append({
                "owner": owner, "owner_name": names.get(owner, owner), "id": dag_id,
                "mine": owner == user["oid"], "deployed_version": deployed.get((owner, dag_id)),
            })
    return sorted(result, key=lambda d: (not d["mine"], d["owner_name"], d["id"]))


@app.get("/api/dags/{owner}/{dag_id}")
def get_dag(owner: str, dag_id: str, request: Request):
    _, store = _session(request)
    raw = store.read(f"dags/{owner}/{dag_id}/dag.json")
    if raw is None:
        return _problem(404, "not-found")
    return json.loads(raw)


@app.put("/api/dags/{dag_id}")
def save_dag(dag_id: str, request: Request, dag: dict = Body(...)):
    """Save a draft into the caller's own directory. Drafts may be incomplete,
    so only the id is checked here; full validation happens at codegen."""
    user, store = _session(request)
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
def preview_code(request: Request, dag: dict = Body(...)):
    _user(request)
    code, _ = codegen.generate(dag)
    return {"code": code}


@app.post("/api/test-run")
async def test_run(request: Request):
    """Run the DAG as drawn (saved or not) on one pasted transcript, in this process."""
    user = auth.principal(request)
    body = await request.json()
    code, dag = codegen.generate(body["dag"])
    started = time.monotonic()
    try:
        result = await codegen.load_module(code, dag["id"]).run(
            body.get("transcript", ""), tags=["test-run"], metadata={"user": user["oid"]}
        )
    except Exception as err:
        obs.error("TESTRUN", err, user=user["oid"], dag=dag["id"])
        return _problem(502, "run-failed", f"{type(err).__name__}: {err}")
    seconds = round(time.monotonic() - started, 2)
    obs.event("TESTRUN", user=user["oid"], dag=dag["id"], boxes=len(dag["nodes"]), seconds=seconds,
              tokens_in=result["tokens_in"], tokens_out=result["tokens_out"])
    return {**result, "seconds": seconds}


@app.get("/api/samples")
def samples(request: Request, n: int = 5):
    """A few recent transcripts to test with."""
    _user(request)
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


# ---------------------------------------------------------------- control plane: deployed graphs

@app.post("/api/dags/{dag_id}/deploy")
def deploy_dag(dag_id: str, request: Request, dag: dict = Body(...)):
    user, store = _session(request)
    if dag.get("id") != dag_id:
        raise DagError(["id in the body does not match the URL"])
    with db.connect() as conn:
        return deploy.publish(store, conn, user, dag)


@app.get("/api/graphs")
def list_graphs(request: Request):
    user = _user(request)
    with db.connect() as conn:
        graphs = db.list_graphs(conn)
    return [
        {"owner": g["owner_alias"], "owner_name": g["owner_name"], "name": g["name"], "version": g["version"],
         "deployed_at": g["deployed_at"], "run": f"/run/{g['owner_alias']}/{g['name']}", "mine": g["owner_oid"] == user["oid"]}
        for g in graphs
    ]


@app.delete("/api/graphs/{name}")
def undeploy(name: str, request: Request):
    user = _user(request)
    with db.connect() as conn:
        found = db.delete_graph(conn, user["oid"], name)
    obs.event("UNDEPLOY", user=user["oid"], graph=f"{user['alias']}/{name}", found=found)
    return {"undeployed": True} if found else _problem(404, "not-found", f"you have no deployed graph called {name}")


@app.post("/api/graphs/{owner}/{name}/invoke")
async def invoke_graph(owner: str, name: str, request: Request):
    """Run a DEPLOYED graph on one transcript, by calling the container side's API.
    Any signed-in user may run anyone's graph."""
    user = auth.principal(request)
    token = None if settings.IS_LOCAL else auth.access_token(request, user)
    status, result = await runtime.invoke(owner, name, await request.json(), token)
    obs.event("INVOKE", user=user["oid"], graph=f"{owner}/{name}", status=status)
    if status in (401, 403):
        # The runtime refused the token. Not a reason to send the browser through sign-in again.
        return _problem(502, "runtime-refused", f"the runtime API answered {status}: {result.get('detail') or result}")
    return JSONResponse(result, status_code=status)


# ---------------------------------------------------------------- control plane: schedules and runs

@app.get("/api/schedules")
def list_schedules(request: Request):
    user = _user(request)
    with db.connect() as conn:
        return [dict(s, mine=s["owner_oid"] == user["oid"]) for s in db.list_schedules(conn)]


@app.post("/api/schedules")
def create_schedule(request: Request, body: dict = Body(...)):
    """Schedule one of the caller's own deployed graphs. body: {graph, cron, timezone}"""
    user = _user(request)
    try:
        with db.connect() as conn:
            schedule = db.create_schedule(conn, user["oid"], body.get("graph", ""), body.get("cron", ""), body.get("timezone", ""))
    except ValueError as err:
        return _problem(422, "invalid-schedule", str(err))
    except psycopg.errors.ForeignKeyViolation:
        return _problem(404, "not-found", f"you have no deployed graph called {body.get('graph')!r}")
    obs.event("SCHEDULE.create", user=user["oid"], graph=f"{user['alias']}/{schedule['graph_name']}", schedule=schedule["id"],
              cron=schedule["cron"], timezone=schedule["timezone"], next_run_at=schedule["next_run_at"].isoformat())
    return schedule


@app.patch("/api/schedules/{schedule_id}")
def toggle_schedule(schedule_id: int, request: Request, body: dict = Body(...)):
    user = _user(request)
    enabled = bool(body.get("enabled"))
    with db.connect() as conn:
        found = db.set_schedule_enabled(conn, user["oid"], schedule_id, enabled)
    obs.event("SCHEDULE.toggle", user=user["oid"], schedule=schedule_id, enabled=enabled, found=found)
    return {"enabled": enabled} if found else _problem(404, "not-found", "that is not one of your schedules")


@app.delete("/api/schedules/{schedule_id}")
def delete_schedule(schedule_id: int, request: Request):
    user = _user(request)
    with db.connect() as conn:
        found = db.delete_schedule(conn, user["oid"], schedule_id)
    obs.event("SCHEDULE.delete", user=user["oid"], schedule=schedule_id, found=found)
    return {"deleted": True} if found else _problem(404, "not-found", "that is not one of your schedules")


@app.get("/api/runs")
def list_runs(request: Request, limit: int = 50):
    user = _user(request)
    with db.connect() as conn:
        return [dict(r, mine=r["owner_oid"] == user["oid"]) for r in db.list_runs(conn, max(1, min(limit, 200)))]


@app.get("/api/runs/{run_id}")
def run_detail(run_id: int, request: Request):
    """One run for the run page: the run, the DAG version it ran, and the
    transcripts it handled (ids only; the outputs of one come from the call below)."""
    user, store = _session(request)
    with db.connect() as conn:
        run = db.get_run(conn, run_id)
        if run is None:
            return _problem(404, "not-found", f"there is no run {run_id}")
        failures = db.run_failures(conn, run)
    dag = None
    if run["graph_version"]:  # empty until the run starts
        raw = store.read(f"dags/{run['owner_oid']}/{run['graph_name']}/deployed/v{run['graph_version']:04d}/dag.json")
        dag = json.loads(raw) if raw else None
    failed = {f["transcript_id"] for f in failures}
    items = [{"transcript_id": t, "status": "ok"} for t in run_results.open_results().transcript_ids(run) if t not in failed]
    items += [{"transcript_id": f["transcript_id"], "status": "failed", "error": f["last_error"]} for f in failures]
    obs.event("RUN.view", user=user["oid"], run=run_id, graph=f"{run['owner_alias']}/{run['graph_name']}", items=len(items))
    return {"run": dict(run, mine=run["owner_oid"] == user["oid"]), "dag": dag, "items": sorted(items, key=lambda i: i["transcript_id"])}


@app.get("/api/runs/{run_id}/items/{transcript_id}")
def run_item(run_id: int, transcript_id: str, request: Request):
    """Everything one transcript produced in that run: the output of every box,
    the final output, and the transcript itself."""
    user = _user(request)
    with db.connect() as conn:
        run = db.get_run(conn, run_id)
    results = run_results.open_results()
    doc = results.insight(run, transcript_id) if run else None
    if doc is None:
        return _problem(404, "not-found", f"run {run_id} has no stored result for transcript {transcript_id}")
    obs.event("RUN.item", user=user["oid"], run=run_id, transcript=transcript_id)
    return {"transcript_id": transcript_id, "transcript": results.transcript_text(transcript_id), "outputs": doc["outputs"],
            "final": doc["final"], "tokens_in": doc["tokens_in"], "tokens_out": doc["tokens_out"]}


@app.post("/api/graphs/{name}/runs")
def run_now(name: str, request: Request, body: dict = Body(default={})):
    """Queue a batch run of one of the caller's own graphs and wake the job.
    body: {lookback_hours} to also re-read transcripts from the last N hours."""
    user = _user(request)
    lookback = body.get("lookback_hours") or None
    if lookback is not None and (not isinstance(lookback, int) or not 1 <= lookback <= 24 * 90):
        return _problem(422, "invalid-run", "lookback_hours must be a whole number between 1 and 2160")
    try:
        with db.connect() as conn:
            run = db.queue_run(conn, user["oid"], name, "manual", lookback_hours=lookback)
    except psycopg.errors.ForeignKeyViolation:
        return _problem(404, "not-found", f"you have no deployed graph called {name!r}")
    started = runtime.start_batch_job()
    obs.event("RUN.queue", user=user["oid"], graph=f"{user['alias']}/{name}", run=run["id"], lookback_hours=lookback, job_started=started)
    return dict(run, job_started=started)
