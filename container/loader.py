"""A deployed graph's registry row (Postgres) -> a runnable Python module (Blob Storage).

The image contains no graphs. The row says where the code is and what its
sha256 must be; the code is fetched once per version and kept in memory.
"""

import hashlib
from pathlib import Path

from graph import codegen
from shared import obs, settings

_modules = {}  # (owner oid, graph name) -> (code sha256, module)


def load(graph):
    """`graph` is a row from db.get_graph(). Returns the module exposing run()."""
    key = (graph["owner_oid"], graph["name"])
    cached = _modules.get(key)
    if cached and cached[0] == graph["code_sha256"]:
        return cached[1]
    code = _read_blob(graph["blob_path"])
    if hashlib.sha256(code).hexdigest() != graph["code_sha256"]:
        # Never run code that is not byte-for-byte what was registered at deploy.
        raise RuntimeError(f"{graph['blob_path']} does not match the sha256 recorded when it was deployed")
    label = f"{graph['owner_alias']}/{graph['name']}"
    module = codegen.load_module(code.decode("utf-8"), f"{label}/v{graph['version']}")
    _modules[key] = (graph["code_sha256"], module)
    obs.event("GRAPH.load", graph=label, version=graph["version"], sha=graph["code_sha256"][:12])
    return module


def _read_blob(path):
    if settings.IS_LOCAL:
        return (Path(settings.DATA_DIR) / "store" / path).read_bytes()
    from azure.identity import ManagedIdentityCredential
    from azure.storage.filedatalake import DataLakeServiceClient

    service = DataLakeServiceClient(
        f"https://{settings.STORAGE_ACCOUNT}.dfs.core.windows.net",
        credential=ManagedIdentityCredential(client_id=settings.WORKLOAD_CLIENT_ID),
    )
    return service.get_file_system_client(settings.STORAGE_FILESYSTEM).get_file_client(path).download_file().readall()
