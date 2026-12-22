"""Transcripts in, insights out.

azure: two Cosmos containers.
    transcripts   read only. LGC_TRANSCRIPT_FIELD names the field holding the text.
    insights      one document per (graph, transcript), partitioned by /transcript_id:

        {"id": "<owner oid>:<graph>:<transcript id>",
         "transcript_id": "<transcript id>",          <- the link back to the transcript
         "graph": "stanley/service-quality", "graph_version": 3, "run_id": 12,
         "outputs": {every box}, "final": {boxes with nothing after them}}

    Saving is an upsert on that id: running a transcript again replaces its
    insight instead of adding a second one.

local: samples/transcripts.jsonl in, data/insights.json out. Every sample's
_ts is the file's modification time, so `touch` it to make "new" transcripts.
"""

import json
import threading
import time
from pathlib import Path

from shared import settings


def insight(graph, transcript_id, result, run_id=None):
    return {
        "id": f"{graph['owner_oid']}:{graph['name']}:{transcript_id}",
        "transcript_id": transcript_id,
        "graph": f"{graph['owner_alias']}/{graph['name']}",
        "owner_oid": graph["owner_oid"],
        "graph_version": graph["version"],
        "dag_sha256": graph["dag_sha256"],
        "run_id": run_id,
        "outputs": result["outputs"],
        "final": result["final"],
        "tokens_in": result["tokens_in"],
        "tokens_out": result["tokens_out"],
        "processed_at": int(time.time()),
    }


class CosmosData:
    def __init__(self):
        from azure.cosmos import CosmosClient
        from azure.identity import ManagedIdentityCredential

        database = CosmosClient(
            settings.COSMOS_ENDPOINT, credential=ManagedIdentityCredential(client_id=settings.WORKLOAD_CLIENT_ID)
        ).get_database_client(settings.COSMOS_DATABASE)
        self.transcripts = database.get_container_client("transcripts")
        self.insights = database.get_container_client("insights")

    def new_transcripts(self, after_ts, until_ts):
        """Transcripts written in (after_ts, until_ts], oldest first."""
        return list(self.transcripts.query_items(
            "SELECT * FROM c WHERE c._ts > @after AND c._ts <= @until ORDER BY c._ts",
            parameters=[{"name": "@after", "value": after_ts}, {"name": "@until", "value": until_ts}],
            enable_cross_partition_query=True,
        ))

    def get_transcript(self, transcript_id):
        # A query, not a point read: it works whatever the container's partition key is.
        found = list(self.transcripts.query_items(
            "SELECT * FROM c WHERE c.id = @id", parameters=[{"name": "@id", "value": transcript_id}],
            enable_cross_partition_query=True,
        ))
        return found[0] if found else None

    def save_insight(self, doc):
        self.insights.upsert_item(doc)


class LocalData:
    def __init__(self):
        self.samples = Path(settings.SAMPLES_FILE)
        self.insights_file = Path(settings.DATA_DIR) / "insights.json"
        self._lock = threading.Lock()  # the batch saves from several threads; a file has no upsert

    def _all(self):
        ts = int(self.samples.stat().st_mtime)
        return [dict(json.loads(line), _ts=ts) for line in self.samples.read_text().splitlines() if line.strip()]

    def new_transcripts(self, after_ts, until_ts):
        return [doc for doc in self._all() if after_ts < doc["_ts"] <= until_ts]

    def get_transcript(self, transcript_id):
        return next((doc for doc in self._all() if doc["id"] == transcript_id), None)

    def save_insight(self, doc):
        with self._lock:
            saved = json.loads(self.insights_file.read_text()) if self.insights_file.is_file() else {}
            saved[doc["id"]] = doc
            self.insights_file.parent.mkdir(parents=True, exist_ok=True)
            self.insights_file.write_text(json.dumps(saved, ensure_ascii=False, indent=2))


def open_data():
    return LocalData() if settings.IS_LOCAL else CosmosData()
