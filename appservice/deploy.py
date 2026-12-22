"""Deploy: make one DAG runnable by the container side.

    1. generate the LangGraph code
    2. write it to Blob Storage as a new immutable version, AS THE USER
    3. point the Postgres registry at that version

Step 2 is the permission check: Storage lets only the owner of dags/<oid>/
write below it. Step 3 uses the object id from the same sign-in, never one
from the request, so a registry row can only ever point into its owner's folder.

No image is built and nothing restarts. The runtime reads the registry on every
run, so the new version is live the moment step 3 commits.
"""

import hashlib
import json

from graph import codegen
from shared import db, obs


def publish(store, conn, user, dag):
    code, dag = codegen.generate(dag)
    code_bytes = code.encode("utf-8")
    version = db.next_version(conn, user["oid"], dag["id"])
    folder = f"dags/{user['oid']}/{dag['id']}/deployed/v{version:04d}"
    store.write(f"{folder}/dag.json", json.dumps(dag, ensure_ascii=False, indent=2).encode("utf-8"))
    store.write(f"{folder}/graph.py", code_bytes)
    code_sha = hashlib.sha256(code_bytes).hexdigest()
    db.register_graph(conn, user["oid"], dag["id"], version, f"{folder}/graph.py", code_sha, codegen.dag_sha256(dag))
    obs.event("DEPLOY", user=user["oid"], graph=f"{user['alias']}/{dag['id']}", version=version, sha=code_sha[:12])
    return {"name": dag["id"], "version": version, "run": f"/run/{user['alias']}/{dag['id']}"}
