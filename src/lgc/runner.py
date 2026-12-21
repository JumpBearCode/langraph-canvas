"""Batch entrypoint for the Container Apps job:  python -m lgc.runner

For every graph baked into the image: read transcripts newer than that graph's
watermark, run them with bounded concurrency, upsert one insight per transcript,
advance the watermark. Re-running is safe: insights are keyed by
owner:dag:transcript, so a repeat overwrites instead of duplicating.
"""

import asyncio
import json
import sys
import time
from pathlib import Path

from . import codegen, obs, settings, tracing


def load_graphs(graphs_dir=None):
    """[(index entry, module)] for every graph listed in <graphs_dir>/index.json."""
    root = Path(graphs_dir or settings.GRAPHS_DIR)
    index = root / "index.json"
    if not index.is_file():
        raise RuntimeError(f"No graphs found: {index} does not exist")
    loaded = []
    for entry in json.loads(index.read_text()):
        code = (root / entry["folder"] / "graph.py").read_text()
        loaded.append((entry, codegen.load_module(code, entry["folder"])))
    return loaded


class LocalData:
    """File-backed stand-in for Cosmos: _ts is the line number of the sample."""

    def __init__(self):
        self.dir = Path(settings.DATA_DIR)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.dir / "state.json"
        self.state = json.loads(self.state_file.read_text()) if self.state_file.is_file() else {}

    def watermark(self, key, entry):
        return self.state.get(key, 0)

    def new_transcripts(self, watermark):
        lines = Path(settings.SAMPLES_FILE).read_text().splitlines()
        return [dict(json.loads(line), _ts=i) for i, line in enumerate(lines, 1) if line.strip() and i > watermark]

    def save_insight(self, doc):
        with open(self.dir / "insights.jsonl", "a") as out:
            out.write(json.dumps(doc, ensure_ascii=False) + "\n")

    def set_watermark(self, key, value):
        self.state[key] = value
        self.state_file.write_text(json.dumps(self.state, indent=2))


class CosmosData:
    def __init__(self):
        from azure.cosmos import CosmosClient
        from azure.identity import ManagedIdentityCredential

        db = CosmosClient(
            settings.COSMOS_ENDPOINT, credential=ManagedIdentityCredential(client_id=settings.WORKLOAD_CLIENT_ID)
        ).get_database_client(settings.COSMOS_DATABASE)
        self.transcripts = db.get_container_client("transcripts")
        self.insights = db.get_container_client("insights")
        self.state = db.get_container_client("state")

    def watermark(self, key, entry):
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        try:
            return self.state.read_item(key, partition_key=key)["ts"]
        except CosmosResourceNotFoundError:
            # A newly deployed DAG starts from its deploy time; it does not
            # reprocess the whole history.
            return entry.get("deployed_at_epoch", int(time.time()))

    def new_transcripts(self, watermark):
        return list(self.transcripts.query_items(
            "SELECT * FROM c WHERE c._ts > @ts ORDER BY c._ts",
            parameters=[{"name": "@ts", "value": watermark}], enable_cross_partition_query=True,
        ))

    def save_insight(self, doc):
        self.insights.upsert_item(doc)

    def set_watermark(self, key, value):
        self.state.upsert_item({"id": key, "ts": value})


async def run_dag(data, entry, module):
    key = f"{entry['owner']}:{entry['dag_id']}"
    watermark = data.watermark(key, entry)
    transcripts = data.new_transcripts(watermark)
    limit = asyncio.Semaphore(settings.MAX_CONCURRENCY)
    started = time.monotonic()

    async def one(doc):
        text = doc.get(settings.TRANSCRIPT_FIELD)
        if not isinstance(text, str) or not text.strip():
            obs.event("ITEM", dag=key, transcript=doc.get("id"), outcome="skipped", why="no-transcript-text")
            return True
        async with limit:
            try:
                result = await module.run(
                    text, transcript_id=doc.get("id"), tags=["batch"],
                    metadata={"owner": entry["owner"], "dag_version": entry["version"]},
                )
                # Saving is inside the try: a transcript only counts as done once its insight is stored.
                data.save_insight({
                    "id": f"{key}:{doc.get('id')}", "dag": key, "dag_version": entry["version"],
                    "dag_sha256": entry["dag_sha256"], "transcript_id": doc.get("id"),
                    "outputs": result["outputs"], "final": result["final"], "processed_at": int(time.time()),
                })
            except Exception as err:
                obs.event("ITEM", dag=key, transcript=doc.get("id"), outcome="failed", error=f"{type(err).__name__}: {err}")
                return False
        return True

    results = await asyncio.gather(*(one(doc) for doc in transcripts))
    failed = [doc["_ts"] for doc, ok in zip(transcripts, results) if not ok]
    if transcripts:
        # Never move past a failure: stop just before the earliest failed transcript.
        data.set_watermark(key, min(failed) - 1 if failed else max(doc["_ts"] for doc in transcripts))
    obs.event("RUN", dag=key, version=entry["version"], found=len(transcripts), ok=len(transcripts) - len(failed),
              failed=len(failed), seconds=round(time.monotonic() - started, 1))
    return len(failed)


async def main():
    traced = tracing.require_tracing()
    graphs = load_graphs()
    data = LocalData() if settings.IS_LOCAL else CosmosData()
    obs.event("BOOT", role="runner", graphs=len(graphs), traced=traced, concurrency=settings.MAX_CONCURRENCY)
    failures = 0
    for entry, module in graphs:
        failures += await run_dag(data, entry, module)
    if traced:
        tracing.flush()
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
