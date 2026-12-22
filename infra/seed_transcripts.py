"""Load sample transcripts into the Cosmos `transcripts` container, as you (`az login`):

    uv run python infra/seed_transcripts.py --endpoint https://<account>.documents.azure.com:443/ [--file samples/transcripts.jsonl]

Needs the Cosmos data contributor role (the Bicep parameter cosmosSeederObjectId).
Every upsert gets a fresh _ts, so the batch job sees the documents as new.
"""

import argparse
import json
from pathlib import Path

from azure.cosmos import CosmosClient
from azure.identity import AzureCliCredential


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--file", default="samples/transcripts.jsonl")
    parser.add_argument("--database", default="lgc")
    args = parser.parse_args()
    container = CosmosClient(args.endpoint, credential=AzureCliCredential()).get_database_client(
        args.database).get_container_client("transcripts")
    docs = [json.loads(line) for line in Path(args.file).read_text().splitlines() if line.strip()]
    for doc in docs:
        container.upsert_item(doc)
    print(f"upserted {len(docs)} transcripts: {[doc['id'] for doc in docs]}")


if __name__ == "__main__":
    main()
