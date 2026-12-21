"""Deploy = publish an immutable version, bake every deployed graph into one
shared image, point the Container Apps job and app at it.

POC scope: no lock. Two deploys at the same moment can leave the job on an
image that misses the other person's newest version until the next deploy.
"""

import hashlib
import io
import json
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path

from . import codegen, obs, settings


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json(data):
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def read_deployment(store, owner, dag_id):
    raw = store.read(f"dags/{owner}/{dag_id}/deployment.json")
    return json.loads(raw) if raw else None


def publish(store, user, dag):
    """Write deployed/vNNNN/ and mark the DAG as building. Made with the user's
    own identity, so Storage refusing the write is what stops a non-owner."""
    code, dag = codegen.generate(dag)
    base = f"dags/{user['oid']}/{dag['id']}"
    previous = read_deployment(store, user["oid"], dag["id"]) or {}
    version = int(previous.get("version", 0)) + 1
    folder = f"{base}/deployed/v{version:04d}"
    sha = codegen.dag_sha256(dag)
    store.write(f"{folder}/dag.json", _json(dag))
    store.write(f"{folder}/graph.py", code.encode("utf-8"))
    store.write(
        f"{folder}/manifest.json",
        _json({"dag_id": dag["id"], "version": version, "dag_sha256": sha, "generated_at": _now(),
               "generated_by": user["oid"], "codegen_version": codegen.CODEGEN_VERSION}),
    )
    record = {
        "dag_id": dag["id"], "name": dag["name"], "owner": user["oid"], "version": version,
        "dag_sha256": sha, "status": "building", "step": "published", "image": previous.get("image"),
        "deployed_at": _now(), "deployed_at_epoch": int(time.time()), "error": None,
    }
    store.write(f"{base}/deployment.json", _json(record))
    obs.event("DEPLOY", step="published", owner=user["oid"], dag=dag["id"], version=version, sha=sha[:12])
    return record


def collect(store):
    """Every DAG that has a deployment, with the code of its current version."""
    entries = []
    for owner in store.list_dir("dags"):
        for dag_id in store.list_dir(f"dags/{owner}"):
            record = read_deployment(store, owner, dag_id)
            if not record:
                continue
            code = store.read(f"dags/{owner}/{dag_id}/deployed/v{record['version']:04d}/graph.py")
            if code is None:
                continue
            entries.append({
                "owner": owner, "dag_id": dag_id, "name": record.get("name", dag_id),
                "version": record["version"], "dag_sha256": record["dag_sha256"],
                "deployed_at_epoch": record.get("deployed_at_epoch", 0),
                "folder": f"{owner}__{dag_id}", "code": code,
            })
    return entries


def build_context(entries, platform_image):
    """Files of the docker build context: a two-line Dockerfile plus graphs/."""
    files = {
        "Dockerfile": f"FROM {platform_image}\nCOPY graphs/ /app/graphs/\n".encode(),
        "graphs/index.json": _json([{k: v for k, v in e.items() if k != "code"} for e in entries]),
    }
    for e in entries:
        files[f"graphs/{e['folder']}/graph.py"] = e["code"]
    return files


def _tag(files):
    digest = hashlib.sha256(files["graphs/index.json"]).hexdigest()[:10]
    return f"{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{digest}"


def build_and_release(store, user, dag_id):
    """Runs in a background thread. Progress goes to deployment.json in Storage
    (not process memory) so any web worker can answer the status poll."""
    base = f"dags/{user['oid']}/{dag_id}/deployment.json"
    record = read_deployment(store, user["oid"], dag_id)

    def progress(**changes):
        record.update(changes)
        store.write(base, _json(record))
        obs.event("DEPLOY", owner=user["oid"], dag=dag_id, version=record["version"],
                  **{k: v for k, v in changes.items() if k != "error"}, error=changes.get("error"))

    try:
        entries = collect(store)
        if settings.IS_LOCAL:
            files = build_context(entries, "lgc:local")
            tag = _tag(files)
            image = f"local/lgc-graphs:{tag}"
            out = Path(settings.DATA_DIR) / "build" / tag
            for name, data in files.items():
                (out / name).parent.mkdir(parents=True, exist_ok=True)
                (out / name).write_bytes(data)
            (Path(settings.DATA_DIR) / "build" / "current").write_text(tag)
        else:
            registry = f"{settings.ACR_NAME}.azurecr.io"
            files = build_context(entries, f"{registry}/{settings.PLATFORM_IMAGE}")
            tag = _tag(files)
            image = f"{registry}/lgc-graphs:{tag}"
            progress(step="building-image")
            _acr_build(files, f"lgc-graphs:{tag}")
            progress(step="updating-container-apps")
            _set_image("jobs", settings.JOB_NAME, image)
            _set_image("containerApps", settings.API_APP_NAME, image)
        progress(status="deployed", step="done", image=image, graphs_in_image=len(entries))
    except Exception as err:  # the user must see why a deploy stopped
        progress(status="failed", error=f"{type(err).__name__}: {err}")


# --- Azure control plane, called as the web app's managed identity -------------
# NOT YET VERIFIED against a real subscription (no deploy has been run).

ARM = "https://management.azure.com"


def _arm():
    import httpx
    from azure.identity import ManagedIdentityCredential

    token = ManagedIdentityCredential(client_id=settings.WORKLOAD_CLIENT_ID).get_token(f"{ARM}/.default").token
    return httpx.Client(base_url=ARM, headers={"Authorization": f"Bearer {token}"}, timeout=60)


def _rg():
    return f"/subscriptions/{settings.SUBSCRIPTION_ID}/resourceGroups/{settings.RESOURCE_GROUP}/providers"


def _acr_build(files, image_name):
    import httpx

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    registry = f"{_rg()}/Microsoft.ContainerRegistry/registries/{settings.ACR_NAME}"
    api = {"api-version": "2019-06-01-preview"}
    with _arm() as arm:
        upload = arm.post(f"{registry}/listBuildSourceUploadUrl", params=api)
        upload.raise_for_status()
        put = httpx.put(upload.json()["uploadUrl"], content=buffer.getvalue(),
                        headers={"x-ms-blob-type": "BlockBlob"}, timeout=120)
        put.raise_for_status()
        run = arm.post(f"{registry}/scheduleRun", params=api, json={
            "type": "DockerBuildRequest", "imageNames": [image_name], "isPushEnabled": True,
            "sourceLocation": upload.json()["relativePath"], "dockerFilePath": "Dockerfile",
            "platform": {"os": "Linux", "architecture": "amd64"}, "timeout": 600,
        })
        run.raise_for_status()
        run_id = run.json()["properties"]["runId"]
        for _ in range(120):
            time.sleep(5)
            state = arm.get(f"{registry}/runs/{run_id}", params=api)
            state.raise_for_status()
            status = state.json()["properties"]["status"]
            if status == "Succeeded":
                return
            if status in ("Failed", "Canceled", "Error", "Timeout"):
                raise RuntimeError(f"ACR run {run_id} ended as {status}")
        raise RuntimeError(f"ACR run {run_id} did not finish in 10 minutes")


def _set_image(kind, name, image):
    """Point a Container Apps job or app at an image tag (creates a new revision)."""
    resource = f"{_rg()}/Microsoft.App/{kind}/{name}"
    api = {"api-version": "2024-03-01"}
    with _arm() as arm:
        current = arm.get(resource, params=api)
        current.raise_for_status()
        template = current.json()["properties"]["template"]
        template["containers"][0]["image"] = image
        update = arm.patch(resource, params=api, json={"properties": {"template": template}})
        update.raise_for_status()
