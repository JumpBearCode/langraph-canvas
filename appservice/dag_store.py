"""Where DAGs and their generated code live.

    dags/<owner object id>/<dag id>/dag.json                       the draft the canvas edits
    dags/<owner object id>/<dag id>/deployed/v0003/dag.json        what was deployed, immutable
    dags/<owner object id>/<dag id>/deployed/v0003/graph.py        the code the runtime loads

azure mode: ADLS Gen2, every call made with the signed-in user's own token.
Storage enforces the rules, not this code: anyone in the read group may read,
only the owner of dags/<oid>/ may write below it. LocalStore imitates that rule
so the UI can be exercised offline.
"""

import shutil
from pathlib import Path

from shared import obs, settings


class Forbidden(Exception):
    pass


class LocalStore:
    def __init__(self, acting_oid):
        self.root = Path(settings.DATA_DIR) / "store"
        self.acting_oid = acting_oid

    def _check_owner(self, path):
        if not path.startswith(f"dags/{self.acting_oid}/"):
            raise Forbidden(path)

    def read(self, path):
        file = self.root / path
        return file.read_bytes() if file.is_file() else None

    def write(self, path, data):
        self._check_owner(path)
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)

    def list_dir(self, path):
        folder = self.root / path
        return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []

    def delete_dir(self, path):
        self._check_owner(path + "/")
        shutil.rmtree(self.root / path, ignore_errors=True)


class AdlsStore:
    def __init__(self, credential):
        from azure.storage.filedatalake import DataLakeServiceClient

        self.fs = DataLakeServiceClient(
            f"https://{settings.STORAGE_ACCOUNT}.dfs.core.windows.net", credential=credential
        ).get_file_system_client(settings.STORAGE_FILESYSTEM)

    def _guard(self, op, path, call):
        from azure.core.exceptions import HttpResponseError, ResourceNotFoundError

        try:
            return call()
        except ResourceNotFoundError:
            return None
        except HttpResponseError as err:
            obs.event("STORAGE", op=op, path=path, status=err.status_code, code=getattr(err, "error_code", None))
            if err.status_code == 403:
                raise Forbidden(path) from err
            raise

    def read(self, path):
        return self._guard("read", path, lambda: self.fs.get_file_client(path).download_file().readall())

    def write(self, path, data):
        self._guard("write", path, lambda: self.fs.get_file_client(path).upload_data(data, overwrite=True))

    def list_dir(self, path):
        names = self._guard(
            "list", path, lambda: [p.name.rsplit("/", 1)[-1] for p in self.fs.get_paths(path, recursive=False)]
        )
        return sorted(names or [])

    def delete_dir(self, path):
        self._guard("delete", path, lambda: self.fs.get_directory_client(path).delete_directory())


_homes_ready = set()


def ensure_home(user):
    """Create dags/<oid>/ owned by the user, once. This is the only Storage
    access not made as the user: only a Storage Blob Data Owner (the web app's
    managed identity) can hand a directory's ownership to someone else."""
    oid = user["oid"]
    if oid in _homes_ready:
        return
    if settings.IS_LOCAL:
        (Path(settings.DATA_DIR) / "store" / "dags" / oid).mkdir(parents=True, exist_ok=True)
    else:
        from azure.identity import ManagedIdentityCredential
        from azure.storage.filedatalake import DataLakeServiceClient

        fs = DataLakeServiceClient(
            f"https://{settings.STORAGE_ACCOUNT}.dfs.core.windows.net",
            credential=ManagedIdentityCredential(client_id=settings.WORKLOAD_CLIENT_ID),
        ).get_file_system_client(settings.STORAGE_FILESYSTEM)
        # Everyone may pass through the root and dags/ (execute only); reading
        # comes from the RBAC reader role, writing from owning a home directory.
        traverse = "user::rwx,group::r-x,other::--x"
        fs.get_directory_client("/").set_access_control(acl=traverse)
        parent = fs.get_directory_client("dags")
        if not parent.exists():
            parent.create_directory()
        parent.set_access_control(acl=traverse)
        home = fs.get_directory_client(f"dags/{oid}")
        created = not home.exists()
        if created:
            home.create_directory()
            home.set_access_control(
                owner=oid,
                acl="user::rwx,group::r-x,other::---,default:user::rwx,default:group::r-x,default:other::---",
            )
        obs.event("HOME", user=oid, created=created)
    _homes_ready.add(oid)
