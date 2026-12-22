"""Batch entrypoint of the Container Apps job:  python -m container.batch

The job wakes every few minutes. Each time it:
  1. marks runs whose worker died as failed,
  2. turns schedules that are due into queued runs,
  3. takes queued runs one at a time and executes them, until none are left.

Executing a run: load the graph (Postgres row -> Blob Storage), read from
Cosmos the transcripts this graph has not seen yet, run each one, upsert its
insight. The App Service never talks to this process; they meet in Postgres.
"""

import asyncio
import os
import socket
import sys
import time

from graph import tracing
from shared import db, obs, settings

from . import cosmos, loader

# Cosmos stamps _ts in whole seconds. Reading only up to a few seconds ago means
# a document written "right now" is never skipped by landing in a second we already passed.
SETTLE_SECONDS = 5
HEARTBEAT_SECONDS = 15


async def execute(run, data):
    """Process one claimed run to the end. Raises only when the run as a whole cannot proceed."""
    owner, name = run["owner_oid"], run["graph_name"]
    with db.connect() as conn:
        graph = db.get_graph(conn, name, oid=owner)
        retry_ids = db.retry_ids(conn, owner, name)
    module = loader.load(graph)
    label = f"{graph['owner_alias']}/{name}"

    until = int(time.time()) - SETTLE_SECONDS
    since = graph["watermark"]
    if run["lookback_hours"]:
        since = min(since, until - run["lookback_hours"] * 3600)
    transcripts = data.new_transcripts(since, until)
    new_ids = {doc["id"] for doc in transcripts}
    # Plus the ones that failed on an earlier run and still have attempts left.
    for transcript_id in retry_ids:
        if transcript_id not in new_ids and (doc := data.get_transcript(transcript_id)):
            transcripts.append(doc)

    counts = {"found": len(transcripts), "ok": 0, "failed": 0, "tokens_in": 0, "tokens_out": 0}
    errors = []
    started = time.monotonic()
    obs.event("RUN.start", run=run["id"], graph=label, version=graph["version"], trigger=run["trigger"],
              since=since, until=until, found=len(transcripts), retries=len(retry_ids))

    def report():
        with db.connect() as conn:
            db.report_progress(conn, run["id"], counts, graph["version"])

    def failed(transcript_id, err):
        with db.connect() as conn:
            db.record_failure(conn, owner, name, transcript_id, f"{type(err).__name__}: {err}", run["id"])

    def succeeded(transcript_id, result):
        data.save_insight(cosmos.insight(graph, transcript_id, result, run["id"]))
        if transcript_id in retry_ids:
            with db.connect() as conn:
                db.clear_failure(conn, owner, name, transcript_id)

    limit = asyncio.Semaphore(settings.MAX_CONCURRENCY)

    async def one(doc):
        async with limit:
            try:
                text = doc.get(settings.TRANSCRIPT_FIELD)
                if not isinstance(text, str) or not text.strip():
                    raise ValueError(f"the document has no text in field '{settings.TRANSCRIPT_FIELD}'")
                result = await module.run(
                    text, transcript_id=doc["id"], tags=["batch", f"run:{run['id']}"],
                    metadata={"graph": label, "graph_version": graph["version"], "run_id": run["id"]},
                )
                # Saving is inside the try: a transcript counts as done only once its insight is stored.
                await asyncio.to_thread(succeeded, doc["id"], result)
            except Exception as err:
                counts["failed"] += 1
                errors.append(f"{doc['id']}: {type(err).__name__}: {err}")
                obs.error("RUN.item", err, run=run["id"], graph=label, transcript=doc["id"])
                await asyncio.to_thread(failed, doc["id"], err)
                return
        counts["ok"] += 1
        counts["tokens_in"] += result["tokens_in"]
        counts["tokens_out"] += result["tokens_out"]

    async def heartbeat():
        while True:
            await asyncio.to_thread(report)
            await asyncio.sleep(HEARTBEAT_SECONDS)

    beat = asyncio.create_task(heartbeat())
    try:
        await asyncio.gather(*(one(doc) for doc in transcripts))
    finally:
        beat.cancel()

    status = "partial" if counts["failed"] else "succeeded"
    with db.connect() as conn:
        # Always move on. A transcript that failed is in failed_transcripts and
        # will be retried by id; it must not make every later run re-read history.
        db.set_watermark(conn, owner, name, until)
        db.report_progress(conn, run["id"], counts, graph["version"])
        db.finish_run(conn, run["id"], status, errors[0] if errors else None)
    obs.event("RUN.done", run=run["id"], graph=label, version=graph["version"], status=status,
              seconds=round(time.monotonic() - started, 1), **counts)


async def main():
    obs.setup("batch")
    traced = tracing.require_tracing()
    worker = os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME") or socket.gethostname()
    with db.connect() as conn:
        stale = db.fail_stale_runs(conn)
        due = db.enqueue_due_schedules(conn)
    obs.event("BATCH.wake", worker=worker, traced=traced, due=due, stale=[row["id"] for row in stale] or None)

    data = cosmos.open_data()
    done = broken = 0
    while True:
        with db.connect() as conn:
            run = db.claim_next_run(conn, worker)
        if run is None:
            break
        done += 1
        try:
            await execute(run, data)
        except Exception as err:  # the run itself broke: graph gone, Cosmos unreachable, ...
            broken += 1
            obs.error("RUN.failed", err, run=run["id"], graph=run["graph_name"])
            with db.connect() as conn:
                db.finish_run(conn, run["id"], "failed", f"{type(err).__name__}: {err}")

    obs.event("BATCH.sleep", worker=worker, runs=done, broken=broken)
    if traced:
        tracing.flush()
    obs.flush()
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
