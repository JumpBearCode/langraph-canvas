"""What a batch run produced, read for the run page. Read only.

The container side writes one insight per (graph, transcript): the output of
every box and the final output (see container/cosmos.py). This is the App
Service's view of the same data.

    azure  the "insights" and "transcripts" Cosmos containers, with the web
           app's own identity (it holds Cosmos's built-in Data Reader role)
    local  data/insights.json and the samples file

An insight is replaced when a later run processes the same transcript again,
so an old run can list fewer transcripts than it counted as succeeded.
"""

import json
from pathlib import Path

from shared import settings


class LocalResults:
    def _insights(self, run):
        file = Path(settings.DATA_DIR) / "insights.json"
        saved = json.loads(file.read_text()) if file.is_file() else {}
        return [doc for doc in saved.values() if doc.get("run_id") == run["id"] and doc["owner_oid"] == run["owner_oid"]]

    def transcript_ids(self, run):
        return [doc["transcript_id"] for doc in self._insights(run)]

    def insight(self, run, transcript_id):
        return next((doc for doc in self._insights(run) if doc["transcript_id"] == transcript_id), None)

    def transcript_text(self, transcript_id):
        for line in Path(settings.SAMPLES_FILE).read_text().splitlines():
            if line.strip() and json.loads(line).get("id") == transcript_id:
                return json.loads(line).get(settings.TRANSCRIPT_FIELD, "")
        return ""


class CosmosResults:
    def __init__(self):
        from azure.cosmos import CosmosClient
        from azure.identity import ManagedIdentityCredential

        database = CosmosClient(
            settings.COSMOS_ENDPOINT, credential=ManagedIdentityCredential(client_id=settings.WORKLOAD_CLIENT_ID)
        ).get_database_client(settings.COSMOS_DATABASE)
        self.transcripts = database.get_container_client("transcripts")
        self.insights = database.get_container_client("insights")

    def transcript_ids(self, run):
        # Insights are partitioned by transcript, so "everything of one run" has to look in every partition.
        return list(self.insights.query_items(
            "SELECT VALUE c.transcript_id FROM c WHERE c.run_id = @run AND c.owner_oid = @owner",
            parameters=[{"name": "@run", "value": run["id"]}, {"name": "@owner", "value": run["owner_oid"]}],
            enable_cross_partition_query=True,
        ))

    def insight(self, run, transcript_id):
        found = list(self.insights.query_items(
            "SELECT * FROM c WHERE c.id = @id AND c.run_id = @run",
            parameters=[{"name": "@id", "value": f"{run['owner_oid']}:{run['graph_name']}:{transcript_id}"},
                        {"name": "@run", "value": run["id"]}],
            partition_key=transcript_id,
        ))
        return found[0] if found else None

    def transcript_text(self, transcript_id):
        found = list(self.transcripts.query_items(
            "SELECT * FROM c WHERE c.id = @id", parameters=[{"name": "@id", "value": transcript_id}],
            enable_cross_partition_query=True,
        ))
        return found[0].get(settings.TRANSCRIPT_FIELD, "") if found else ""


_results = None


def open_results():
    """One client per process: the Cosmos client is built once and reused."""
    global _results
    if settings.IS_LOCAL:
        return LocalResults()  # reads settings on every call, so tests can point it at their own files
    if _results is None:
        _results = CosmosResults()
    return _results
