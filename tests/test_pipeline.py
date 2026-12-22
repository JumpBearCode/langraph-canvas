"""Deploy -> registry -> schedule -> batch run, end to end on the local stand-ins."""

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest

from appservice import dag_store, deploy
from container import batch, cosmos, loader
from shared import db, settings

SAMPLE = json.loads(Path("samples/service-quality.dag.json").read_text())
ALICE = {"oid": "alice-oid", "name": "Alice", "upn": "alice@example.com"}
BOB = {"oid": "bob-oid", "name": "Bob", "upn": "bob@example.com"}


def sign_in(user):
    with db.connect() as conn:
        return dict(user, alias=db.upsert_user(conn, user))


def deploy_as(user, dag=SAMPLE):
    with db.connect() as conn:
        return deploy.publish(dag_store.LocalStore(user["oid"]), conn, user, dag)


@pytest.fixture
def transcripts(clean, monkeypatch):
    """A private copy of the samples whose _ts is one minute ago: already settled, newer than nothing yet."""
    copy = clean / "transcripts.jsonl"
    copy.write_text(Path("samples/transcripts.jsonl").read_text())
    past = time.time() - 60
    os.utime(copy, (past, past))
    monkeypatch.setattr(settings, "SAMPLES_FILE", str(copy))
    return copy


async def run_queued():
    """What one wake-up of the job does, minus the process boilerplate."""
    data, done = cosmos.open_data(), []
    while True:
        with db.connect() as conn:
            run = db.claim_next_run(conn, "test-worker")
        if run is None:
            return done
        await batch.execute(run, data)
        done.append(run["id"])


def the_run(run_id):
    with db.connect() as conn:
        return conn.execute("SELECT * FROM runs WHERE id = %s", [run_id]).fetchone()


# ---------------------------------------------------------------- storage rule

def test_only_the_owner_can_write_but_everyone_can_read():
    alice, bob = dag_store.LocalStore("alice-oid"), dag_store.LocalStore("bob-oid")
    alice.write("dags/alice-oid/x/dag.json", b"{}")
    assert bob.read("dags/alice-oid/x/dag.json") == b"{}"
    with pytest.raises(dag_store.Forbidden):
        bob.write("dags/alice-oid/x/dag.json", b"hacked")
    with pytest.raises(dag_store.Forbidden):
        bob.delete_dir("dags/alice-oid/x")


# ---------------------------------------------------------------- deploy

def test_alias_comes_from_the_sign_in_name_and_stays_unique():
    assert sign_in(ALICE)["alias"] == "alice"
    assert sign_in(ALICE)["alias"] == "alice"  # second sign-in: same alias
    other_alice = {"oid": "ffff-other", "name": "Alice Too", "upn": "alice@other.example"}
    assert sign_in(other_alice)["alias"] == "alice-ffff"


def test_each_deploy_is_a_new_immutable_version_and_the_registry_points_at_the_latest():
    alice = sign_in(ALICE)
    assert deploy_as(alice) == {"name": "service-quality", "version": 1, "run": "/run/alice/service-quality"}
    assert deploy_as(alice)["version"] == 2
    store = dag_store.LocalStore("alice-oid")
    assert store.list_dir("dags/alice-oid/service-quality/deployed") == ["v0001", "v0002"]
    with db.connect() as conn:
        row = db.get_graph(conn, "service-quality", alias="alice")
    assert row["version"] == 2 and row["blob_path"].endswith("deployed/v0002/graph.py")


async def test_the_runtime_loads_a_graph_from_the_registry_and_refuses_tampered_code(clean):
    alice = sign_in(ALICE)
    deploy_as(alice)
    with db.connect() as conn:
        row = db.get_graph(conn, "service-quality", alias="alice")
    module = loader.load(row)
    assert (await module.run("x pick:no"))["final"].keys() == {"satisfaction"}

    # Someone edits the blob after deploy: the sha256 in the registry no longer matches.
    loader._modules.clear()
    blob = clean / "store" / row["blob_path"]
    blob.write_text(blob.read_text() + "\n# tampered\n")
    with pytest.raises(RuntimeError, match="does not match the sha256"):
        loader.load(row)


# ---------------------------------------------------------------- schedules

def test_a_schedule_must_point_at_the_callers_own_deployed_graph():
    alice, bob = sign_in(ALICE), sign_in(BOB)
    deploy_as(alice)
    with db.connect() as conn:
        schedule = db.create_schedule(conn, alice["oid"], "service-quality", "0 8 * * *", "America/New_York")
    assert schedule["next_run_at"] > datetime.now(timezone.utc)
    assert schedule["next_run_at"].astimezone(schedule["next_run_at"].tzinfo).minute == 0
    with pytest.raises(psycopg.errors.ForeignKeyViolation), db.connect() as conn:
        db.create_schedule(conn, bob["oid"], "service-quality", "0 8 * * *", "UTC")
    with pytest.raises(ValueError), db.connect() as conn:
        db.create_schedule(conn, alice["oid"], "service-quality", "every morning", "UTC")
    with pytest.raises(ValueError), db.connect() as conn:
        db.create_schedule(conn, alice["oid"], "service-quality", "0 8 * * *", "Mars/Olympus")


def test_8am_new_york_is_8am_in_winter_and_in_summer():
    winter = db.next_run("0 8 * * *", "America/New_York", datetime(2027, 1, 15, tzinfo=timezone.utc))
    summer = db.next_run("0 8 * * *", "America/New_York", datetime(2027, 7, 15, tzinfo=timezone.utc))
    assert winter.astimezone(timezone.utc).hour == 13 and summer.astimezone(timezone.utc).hour == 12


def test_a_due_schedule_becomes_one_queued_run_and_moves_to_its_next_time():
    alice = sign_in(ALICE)
    deploy_as(alice)
    with db.connect() as conn:
        schedule = db.create_schedule(conn, alice["oid"], "service-quality", "0 8 * * *", "UTC")
        conn.execute("UPDATE schedules SET next_run_at = now() - interval '1 minute' WHERE id = %s", [schedule["id"]])
    with db.connect() as conn:
        assert db.enqueue_due_schedules(conn) == 1
        assert db.enqueue_due_schedules(conn) == 0  # not due again until tomorrow
        runs = db.list_runs(conn)
    assert [(r["trigger"], r["status"], r["schedule_id"]) for r in runs] == [("schedule", "queued", schedule["id"])]


# ---------------------------------------------------------------- batch runs

async def test_a_new_graph_only_sees_transcripts_that_arrive_after_its_deploy(transcripts):
    alice = sign_in(ALICE)
    deploy_as(alice)  # deployed now; the samples are a minute old
    with db.connect() as conn:
        run = db.queue_run(conn, alice["oid"], "service-quality", "manual")
    await run_queued()
    assert the_run(run["id"])["status"] == "succeeded" and the_run(run["id"])["found"] == 0


async def test_a_run_writes_one_insight_per_transcript_linked_by_transcript_id(transcripts, clean):
    alice = sign_in(ALICE)
    deploy_as(alice)
    with db.connect() as conn:
        run = db.queue_run(conn, alice["oid"], "service-quality", "manual", lookback_hours=1)
    assert await run_queued() == [run["id"]]

    finished = the_run(run["id"])
    assert (finished["status"], finished["found"], finished["ok"], finished["failed"]) == ("succeeded", 3, 3, 0)
    assert finished["graph_version"] == 1 and finished["finished_at"] is not None
    insights = json.loads((clean / "insights.json").read_text())
    assert set(insights) == {f"alice-oid:service-quality:t-000{i}" for i in (1, 2, 3)}
    first = insights["alice-oid:service-quality:t-0001"]
    assert first["transcript_id"] == "t-0001" and first["graph"] == "alice/service-quality" and first["run_id"] == run["id"]
    assert set(first["final"]) == {"escalation_note"}

    # The watermark moved: a plain run right after finds nothing new.
    with db.connect() as conn:
        again = db.queue_run(conn, alice["oid"], "service-quality", "manual")
    await run_queued()
    assert the_run(again["id"])["found"] == 0


async def test_a_failed_transcript_is_retried_by_later_runs_and_then_left_alone(transcripts, monkeypatch):
    alice = sign_in(ALICE)
    deploy_as(alice)
    with db.connect() as conn:
        graph = db.get_graph(conn, "service-quality", alias="alice")
    module = loader.load(graph)
    original = module.run

    async def blocked(text, **kwargs):
        if kwargs.get("transcript_id") == "t-0002":
            raise RuntimeError("content filter")
        return await original(text, **kwargs)

    monkeypatch.setattr(module, "run", blocked)
    with db.connect() as conn:
        first = db.queue_run(conn, alice["oid"], "service-quality", "manual", lookback_hours=1)
    await run_queued()
    run = the_run(first["id"])
    assert (run["status"], run["ok"], run["failed"]) == ("partial", 2, 1)
    assert run["error"] == "t-0002: RuntimeError: content filter"

    # Later runs see no new transcripts, yet go back for the one that failed ...
    for attempt in (2, 3):
        with db.connect() as conn:
            later = db.queue_run(conn, alice["oid"], "service-quality", "manual")
        await run_queued()
        assert (the_run(later["id"])["found"], the_run(later["id"])["failed"]) == (1, 1)
    # ... until it has used its attempts. After that it no longer costs anything.
    with db.connect() as conn:
        final = db.queue_run(conn, alice["oid"], "service-quality", "manual")
    await run_queued()
    assert the_run(final["id"])["found"] == 0

    # Once the cause is fixed, a look-back run processes it and clears the record.
    monkeypatch.setattr(module, "run", original)
    with db.connect() as conn:
        fixed = db.queue_run(conn, alice["oid"], "service-quality", "manual", lookback_hours=1)
    await run_queued()
    assert (the_run(fixed["id"])["status"], the_run(fixed["id"])["ok"]) == ("succeeded", 3)


async def test_the_run_page_gets_the_dag_that_ran_and_every_box_output_per_transcript(transcripts, monkeypatch):
    from fastapi.testclient import TestClient

    from appservice import main

    alice = sign_in(ALICE)
    monkeypatch.setattr(settings, "LOCAL_USER", ALICE)
    deploy_as(alice)
    with db.connect() as conn:
        graph = db.get_graph(conn, "service-quality", alias="alice")
    module = loader.load(graph)
    original = module.run

    async def blocked(text, **kwargs):
        if kwargs.get("transcript_id") == "t-0002":
            raise RuntimeError("content filter")
        return await original(text, **kwargs)

    monkeypatch.setattr(module, "run", blocked)
    with db.connect() as conn:
        run = db.queue_run(conn, alice["oid"], "service-quality", "manual", lookback_hours=1)
    await run_queued()
    web = TestClient(main.app)

    page = web.get(f"/api/runs/{run['id']}").json()
    assert page["run"]["status"] == "partial" and page["run"]["owner_alias"] == "alice"
    assert [n["name"] for n in page["dag"]["nodes"]] == [n["name"] for n in SAMPLE["nodes"]]
    assert page["items"] == [
        {"transcript_id": "t-0001", "status": "ok"},
        {"transcript_id": "t-0002", "status": "failed", "error": "RuntimeError: content filter"},
        {"transcript_id": "t-0003", "status": "ok"},
    ]

    item = web.get(f"/api/runs/{run['id']}/items/t-0001").json()
    assert item["transcript"].startswith("Agent:") and set(item["final"]) <= set(item["outputs"])
    assert {"summary", "sentiment", "agent_politeness", "is_complaint"} <= set(item["outputs"])

    # A failed transcript has no stored result, and a run only answers for its own transcripts.
    assert web.get(f"/api/runs/{run['id']}/items/t-0002").status_code == 404
    assert web.get("/api/runs/999").status_code == 404 and web.get("/api/runs/999/items/t-0001").status_code == 404


def test_a_run_whose_worker_died_is_marked_failed_and_does_not_block_the_graph():
    alice = sign_in(ALICE)
    deploy_as(alice)
    with db.connect() as conn:
        db.queue_run(conn, alice["oid"], "service-quality", "manual")
        dead = db.claim_next_run(conn, "worker-that-dies")
        waiting = db.queue_run(conn, alice["oid"], "service-quality", "manual")
        assert db.claim_next_run(conn, "other-worker") is None  # the graph is busy
        conn.execute("UPDATE runs SET heartbeat_at = now() - interval '11 minutes' WHERE id = %s", [dead["id"]])
        assert [row["id"] for row in db.fail_stale_runs(conn)] == [dead["id"]]
        assert db.claim_next_run(conn, "other-worker")["id"] == waiting["id"]
    assert the_run(dead["id"])["status"] == "failed" and "heartbeat" in the_run(dead["id"])["error"]
