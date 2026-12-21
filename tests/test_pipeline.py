"""Publish -> build context -> runner, on the local filesystem stand-ins.
These prove the business logic only. They say nothing about EasyAuth, OBO,
ADLS ACLs, ACR or Container Apps: those need a real tenant."""

import json
import os
from pathlib import Path

os.environ.setdefault("LGC_MODE", "local")
os.environ.setdefault("LGC_LLM_PROVIDER", "fake")

import pytest

from lgc import deploy, runner, settings, storage

SAMPLE = json.loads(Path("samples/service-quality.dag.json").read_text())
ALICE = {"oid": "alice", "name": "Alice", "upn": "alice@x"}
BOB = {"oid": "bob", "name": "Bob", "upn": "bob@x"}


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", str(tmp_path))
    return tmp_path


def test_only_the_owner_can_write_but_everyone_can_read():
    alice, bob = storage.LocalStore("alice"), storage.LocalStore("bob")
    alice.write("dags/alice/x/dag.json", b"{}")
    assert bob.read("dags/alice/x/dag.json") == b"{}"
    with pytest.raises(storage.Forbidden):
        bob.write("dags/alice/x/dag.json", b"hacked")
    with pytest.raises(storage.Forbidden):
        bob.delete_dir("dags/alice/x")


def test_each_deploy_is_a_new_immutable_version():
    store = storage.LocalStore("alice")
    assert deploy.publish(store, ALICE, SAMPLE)["version"] == 1
    assert deploy.publish(store, ALICE, SAMPLE)["version"] == 2
    assert store.list_dir("dags/alice/service-quality/deployed") == ["v0001", "v0002"]


def test_shared_image_contains_every_users_current_graph(data_dir):
    deploy.publish(storage.LocalStore("alice"), ALICE, SAMPLE)
    deploy.publish(storage.LocalStore("bob"), BOB, dict(SAMPLE, id="bobs-copy"))
    deploy.build_and_release(storage.LocalStore("bob"), BOB, "bobs-copy")
    record = deploy.read_deployment(storage.LocalStore("bob"), "bob", "bobs-copy")
    assert record["status"] == "deployed" and record["graphs_in_image"] == 2
    context = data_dir / "build" / (data_dir / "build" / "current").read_text()
    assert (context / "Dockerfile").read_text() == "FROM lgc:local\nCOPY graphs/ /app/graphs/\n"
    assert {e["folder"] for e in json.loads((context / "graphs/index.json").read_text())} == {
        "alice__service-quality", "bob__bobs-copy"}


async def test_runner_is_incremental_and_stops_before_a_failure(data_dir, monkeypatch):
    deploy.publish(storage.LocalStore("alice"), ALICE, SAMPLE)
    deploy.build_and_release(storage.LocalStore("alice"), ALICE, "service-quality")
    graphs_dir = data_dir / "build" / (data_dir / "build" / "current").read_text() / "graphs"
    (entry, module), = runner.load_graphs(graphs_dir)

    data = runner.LocalData()
    assert await runner.run_dag(data, entry, module) == 0
    insights = [json.loads(line) for line in (data_dir / "insights.jsonl").read_text().splitlines()]
    assert [i["transcript_id"] for i in insights] == ["t-0001", "t-0002", "t-0003"]
    assert set(insights[0]["final"]) == {"escalation_note"} and set(insights[1]["final"]) == {"satisfaction"}
    assert data.watermark("alice:service-quality", entry) == 3

    # A second run finds nothing new.
    assert data.new_transcripts(3) == []

    # If transcript #2 fails, the watermark must stay at 1 so it is retried.
    data.set_watermark("alice:service-quality", 0)
    original = module.run

    async def flaky(text, **kwargs):
        if kwargs.get("transcript_id") == "t-0002":
            raise RuntimeError("429")
        return await original(text, **kwargs)

    monkeypatch.setattr(module, "run", flaky)
    assert await runner.run_dag(data, entry, module) == 1
    assert data.watermark("alice:service-quality", entry) == 1
