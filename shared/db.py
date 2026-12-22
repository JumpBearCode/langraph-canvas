"""Postgres: the registry both sides read. Tables are described in schema.sql.

Every function takes an open connection and runs plain SQL:

    with db.connect() as conn:      # commits on success, rolls back on error, closes
        db.queue_run(conn, ...)

One short-lived connection per unit of work. With under twenty users a pool
would add failure modes (stale tokens, dead connections) and save nothing.

    python -m shared.db             # create the tables (local development)
"""

import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from croniter import croniter
from psycopg.rows import dict_row

from . import settings

_identity = None


def _password():
    if settings.IS_LOCAL:
        return settings.PG_PASSWORD
    # azure: no password exists. The managed identity's Entra token is the password.
    global _identity
    if _identity is None:
        from azure.identity import ManagedIdentityCredential

        _identity = ManagedIdentityCredential(client_id=settings.WORKLOAD_CLIENT_ID)
    return _identity.get_token("https://ossrdbms-aad.database.windows.net/.default").token


def connect():
    return psycopg.connect(
        host=settings.PG_HOST, port=settings.PG_PORT, dbname=settings.PG_DATABASE,
        user=settings.PG_USER, password=_password(),
        sslmode="prefer" if settings.IS_LOCAL else "require",
        connect_timeout=15, row_factory=dict_row,
    )


def apply_schema(conn):
    conn.execute((Path(__file__).parent / "schema.sql").read_text())


# ---------------------------------------------------------------- users

def upsert_user(conn, user):
    """Remember who signed in; return their alias. An alias is chosen once and kept."""
    row = conn.execute("SELECT alias FROM users WHERE oid = %s", [user["oid"]]).fetchone()
    if row:
        return row["alias"]
    alias = re.sub(r"[^a-z0-9]+", "-", user["upn"].split("@")[0].lower()).strip("-") or "user"
    if conn.execute("SELECT 1 FROM users WHERE alias = %s", [alias]).fetchone():
        alias = f"{alias}-{user['oid'][:4]}"  # same mailbox name in another domain
    conn.execute(
        "INSERT INTO users (oid, alias, name, upn) VALUES (%s, %s, %s, %s)",
        [user["oid"], alias, user["name"], user["upn"]],
    )
    return alias


def user_names(conn):
    """{oid: display name} of everyone who has signed in."""
    return {row["oid"]: row["name"] for row in conn.execute("SELECT oid, name FROM users").fetchall()}


# ---------------------------------------------------------------- deployed graphs

def next_version(conn, owner_oid, name):
    row = conn.execute("SELECT version FROM graphs WHERE owner_oid = %s AND name = %s", [owner_oid, name]).fetchone()
    return (row["version"] if row else 0) + 1


def register_graph(conn, owner_oid, name, version, blob_path, code_sha256, dag_sha256):
    """Make `version` the active one. A graph deployed for the first time starts
    from now: it does not go back over transcripts that already exist."""
    conn.execute(
        """
        INSERT INTO graphs (owner_oid, name, version, blob_path, code_sha256, dag_sha256, watermark)
        VALUES (%s, %s, %s, %s, %s, %s, extract(epoch FROM now())::bigint)
        ON CONFLICT (owner_oid, name) DO UPDATE
        SET version = excluded.version, blob_path = excluded.blob_path,
            code_sha256 = excluded.code_sha256, dag_sha256 = excluded.dag_sha256, deployed_at = now()
        """,
        [owner_oid, name, version, blob_path, code_sha256, dag_sha256],
    )


_GRAPHS = "SELECT g.*, u.alias AS owner_alias, u.name AS owner_name FROM graphs g JOIN users u ON u.oid = g.owner_oid"


def list_graphs(conn):
    return conn.execute(f"{_GRAPHS} ORDER BY u.alias, g.name").fetchall()


def get_graph(conn, name, *, alias=None, oid=None):
    """Look a deployed graph up by its owner's alias (what URLs carry) or object id."""
    column, owner = ("u.alias", alias) if alias is not None else ("g.owner_oid", oid)
    return conn.execute(f"{_GRAPHS} WHERE {column} = %s AND g.name = %s", [owner, name]).fetchone()


def delete_graph(conn, owner_oid, name):
    """Undeploy. Its schedules and run history go with it; the code stays in Blob Storage."""
    return conn.execute("DELETE FROM graphs WHERE owner_oid = %s AND name = %s", [owner_oid, name]).rowcount == 1


def set_watermark(conn, owner_oid, name, ts):
    conn.execute(
        "UPDATE graphs SET watermark = GREATEST(watermark, %s) WHERE owner_oid = %s AND name = %s",
        [ts, owner_oid, name],
    )


# ---------------------------------------------------------------- schedules

def next_run(cron, tz, after=None):
    """The first time `cron` fires after `after`, read in the schedule's own
    timezone, so "0 8 * * *" stays 08:00 local across daylight saving."""
    after = (after or datetime.now(timezone.utc)).astimezone(ZoneInfo(tz))
    return croniter(cron, after).get_next(datetime)


def create_schedule(conn, owner_oid, graph_name, cron, tz):
    """Raises ValueError for a bad cron or timezone, and ForeignKeyViolation
    when the caller has no deployed graph of that name."""
    if len(cron.split()) != 5 or not croniter.is_valid(cron):
        raise ValueError("cron must have five fields: minute hour day month weekday")
    try:
        ZoneInfo(tz)
    except Exception:
        raise ValueError(f"unknown timezone {tz!r}") from None
    return conn.execute(
        "INSERT INTO schedules (owner_oid, graph_name, cron, timezone, next_run_at) VALUES (%s, %s, %s, %s, %s) RETURNING *",
        [owner_oid, graph_name, cron, tz, next_run(cron, tz)],
    ).fetchone()


def list_schedules(conn):
    return conn.execute(
        "SELECT s.*, u.alias AS owner_alias FROM schedules s JOIN users u ON u.oid = s.owner_oid ORDER BY s.id"
    ).fetchall()


def set_schedule_enabled(conn, owner_oid, schedule_id, enabled):
    row = conn.execute("SELECT * FROM schedules WHERE id = %s AND owner_oid = %s", [schedule_id, owner_oid]).fetchone()
    if row is None:
        return False
    # Recompute the next time, so a schedule paused for a week does not fire the moment it is resumed.
    conn.execute(
        "UPDATE schedules SET enabled = %s, next_run_at = %s WHERE id = %s",
        [enabled, next_run(row["cron"], row["timezone"]), schedule_id],
    )
    return True


def delete_schedule(conn, owner_oid, schedule_id):
    return conn.execute("DELETE FROM schedules WHERE id = %s AND owner_oid = %s", [schedule_id, owner_oid]).rowcount == 1


# ---------------------------------------------------------------- runs

def queue_run(conn, owner_oid, graph_name, trigger, schedule_id=None, lookback_hours=None):
    return conn.execute(
        """
        INSERT INTO runs (owner_oid, graph_name, trigger, status, schedule_id, lookback_hours)
        VALUES (%s, %s, %s, 'queued', %s, %s) RETURNING *
        """,
        [owner_oid, graph_name, trigger, schedule_id, lookback_hours],
    ).fetchone()


def list_runs(conn, limit=50):
    return conn.execute(
        "SELECT r.*, u.alias AS owner_alias FROM runs r JOIN users u ON u.oid = r.owner_oid ORDER BY r.id DESC LIMIT %s",
        [limit],
    ).fetchall()


def get_run(conn, run_id):
    return conn.execute(
        "SELECT r.*, u.alias AS owner_alias FROM runs r JOIN users u ON u.oid = r.owner_oid WHERE r.id = %s", [run_id]
    ).fetchone()


def run_failures(conn, run):
    """Transcripts whose latest failure happened in this run. A later run that
    tries one again takes it over, so this is exact only for the newest run."""
    return conn.execute(
        "SELECT transcript_id, last_error, attempts FROM failed_transcripts "
        "WHERE owner_oid = %s AND graph_name = %s AND last_run_id = %s ORDER BY transcript_id",
        [run["owner_oid"], run["graph_name"], run["id"]],
    ).fetchall()


def enqueue_due_schedules(conn):
    """Turn every schedule whose time has come into a queued run, and move the
    schedule on to its next time. SKIP LOCKED: two workers never take the same one."""
    due = conn.execute("SELECT * FROM schedules WHERE enabled AND next_run_at <= now() FOR UPDATE SKIP LOCKED").fetchall()
    for schedule in due:
        conn.execute(
            "UPDATE schedules SET next_run_at = %s WHERE id = %s",
            [next_run(schedule["cron"], schedule["timezone"]), schedule["id"]],
        )
        queue_run(conn, schedule["owner_oid"], schedule["graph_name"], "schedule", schedule_id=schedule["id"])
    return len(due)


def fail_stale_runs(conn, minutes=10):
    """A run that says 'running' but has not reported for a while lost its worker."""
    return conn.execute(
        """
        UPDATE runs SET status = 'failed', finished_at = now(),
               error = 'the worker stopped without reporting (no heartbeat for ' || %s || ' minutes)'
        WHERE status = 'running' AND heartbeat_at < now() - make_interval(mins => %s)
        RETURNING id
        """,
        [minutes, minutes],
    ).fetchall()


def claim_next_run(conn, worker):
    """Take the oldest queued run whose graph is not already running, or None."""
    return conn.execute(
        """
        UPDATE runs SET status = 'running', started_at = now(), heartbeat_at = now(), worker = %s
        WHERE id = (
            SELECT q.id FROM runs q
            WHERE q.status = 'queued' AND NOT EXISTS (
                SELECT 1 FROM runs x
                WHERE x.status = 'running' AND x.owner_oid = q.owner_oid AND x.graph_name = q.graph_name)
            ORDER BY q.id LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING *
        """,
        [worker],
    ).fetchone()


def report_progress(conn, run_id, counts, graph_version=None):
    """counts: found / ok / failed / tokens_in / tokens_out so far. Also the heartbeat."""
    conn.execute(
        """
        UPDATE runs SET heartbeat_at = now(), found = %s, ok = %s, failed = %s, tokens_in = %s, tokens_out = %s,
               graph_version = COALESCE(%s, graph_version)
        WHERE id = %s
        """,
        [counts["found"], counts["ok"], counts["failed"], counts["tokens_in"], counts["tokens_out"], graph_version, run_id],
    )


def finish_run(conn, run_id, status, error=None):
    conn.execute(
        "UPDATE runs SET status = %s, finished_at = now(), error = COALESCE(%s, error) WHERE id = %s",
        [status, error, run_id],
    )


# ---------------------------------------------------------------- transcripts that failed

def retry_ids(conn, owner_oid, graph_name):
    rows = conn.execute(
        "SELECT transcript_id FROM failed_transcripts WHERE owner_oid = %s AND graph_name = %s AND attempts < %s",
        [owner_oid, graph_name, settings.MAX_ATTEMPTS],
    ).fetchall()
    return [row["transcript_id"] for row in rows]


def record_failure(conn, owner_oid, graph_name, transcript_id, error, run_id):
    conn.execute(
        """
        INSERT INTO failed_transcripts (owner_oid, graph_name, transcript_id, last_error, last_run_id)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (owner_oid, graph_name, transcript_id) DO UPDATE
        SET attempts = failed_transcripts.attempts + 1, last_error = excluded.last_error,
            last_run_id = excluded.last_run_id, updated_at = now()
        """,
        [owner_oid, graph_name, transcript_id, error, run_id],
    )


def clear_failure(conn, owner_oid, graph_name, transcript_id):
    conn.execute(
        "DELETE FROM failed_transcripts WHERE owner_oid = %s AND graph_name = %s AND transcript_id = %s",
        [owner_oid, graph_name, transcript_id],
    )


if __name__ == "__main__":
    with connect() as connection:
        apply_schema(connection)
    print(f"schema applied to {settings.PG_HOST}/{settings.PG_DATABASE}")
