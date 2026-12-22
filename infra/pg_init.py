"""One-time Postgres setup, run by the server's Entra admin (you, signed in with `az login`):

    uv run python infra/pg_init.py --host <server>.postgres.database.azure.com --admin <admin sign-in name> \
        --web <web identity name>:<its principal id> --runtime <runtime identity name>:<its principal id>

It creates one Postgres role per managed identity (no passwords: they sign in
with Entra tokens), creates the tables from shared/schema.sql, and grants each
role only the statements its code runs. Safe to run again.
"""

import argparse
from pathlib import Path

import psycopg
from azure.identity import AzureCliCredential

# What each side's code actually does to each table (see shared/db.py).
GRANTS = {
    "web": {
        "users": "SELECT, INSERT",
        "graphs": "SELECT, INSERT, UPDATE, DELETE",
        "schedules": "SELECT, INSERT, UPDATE, DELETE",
        "runs": "SELECT, INSERT",
        "failed_transcripts": "SELECT",
    },
    "runtime": {
        "users": "SELECT",
        "graphs": "SELECT, UPDATE",
        "schedules": "SELECT, UPDATE",
        "runs": "SELECT, INSERT, UPDATE",
        "failed_transcripts": "SELECT, INSERT, UPDATE, DELETE",
    },
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--admin", required=True, help="principal name of the Entra admin set on the server")
    parser.add_argument("--web", required=True, help="<identity name>:<principal id>")
    parser.add_argument("--runtime", required=True, help="<identity name>:<principal id>")
    parser.add_argument("--database", default="lgc")
    args = parser.parse_args()
    identities = {"web": args.web.split(":"), "runtime": args.runtime.split(":")}

    token = AzureCliCredential().get_token("https://ossrdbms-aad.database.windows.net/.default").token

    def connect(database):
        return psycopg.connect(host=args.host, dbname=database, user=args.admin, password=token, sslmode="require", autocommit=True)

    # Roles are server-wide and must be created from the `postgres` database.
    with connect("postgres") as conn:
        for name, principal_id in identities.values():
            if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [name]).fetchone():
                print(f"role {name}: already exists")
            else:
                conn.execute("SELECT * FROM pgaadauth_create_principal_with_oid(%s, %s, 'service', false, false)", [name, principal_id])
                print(f"role {name}: created for principal {principal_id}")

    with connect(args.database) as conn:
        conn.execute((Path(__file__).parent.parent / "shared" / "schema.sql").read_text())
        print("tables: created or already present")
        for side, (name, _) in identities.items():
            for table, statements in GRANTS[side].items():
                conn.execute(f'GRANT {statements} ON {table} TO "{name}"')
            conn.execute(f'GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO "{name}"')
            print(f"grants for {name}: {GRANTS[side]}")


if __name__ == "__main__":
    main()
