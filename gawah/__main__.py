"""Run with: python -m gawah setup, migrate, api, worker, seed or verify-audit."""

import asyncio
import logging
import sys
from datetime import datetime

import psycopg
import uvicorn

from gawah import db, seed, setup, worker
from gawah.features import audit


def verify_audit() -> None:
    """Reads every owner's entries, which the app role may not, so it connects as postgres."""
    connection_details = db.connection_string("postgres", db.read_secret("postgres_password"))
    with psycopg.connect(connection_details) as conn:
        problem = audit.find_tampering(conn, db.read_secret("audit_key"))
        count = conn.execute("SELECT count(*) FROM erase_audit").fetchone()
    if problem:
        sys.exit(f"verify-audit: PROBLEM, {problem}")
    entries, codes = count[0] if count else 0, len(audit.read_codes())
    print(f"verify-audit: ok, {entries} entries")
    if codes < entries:
        # A crash right after an erase can cause this. So can somebody who empties the file.
        print(f"verify-audit: NOTE, only {codes} of them have a code outside the database")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    # psycopg logs raw database messages, which we never want in our logs.
    logging.getLogger("psycopg").setLevel(logging.CRITICAL)
    match sys.argv[1:]:
        case ["setup"]:
            setup.create_secrets(db.secrets_folder())
            setup.give_to_app(audit.CODES_FILE.parent)
            print("setup: secrets are ready")
        case ["migrate"]:
            print("migrate: applied", ", ".join(db.migrate()) or "nothing new")
        case ["api"]:
            uvicorn.run(
                "gawah.app:create_app",
                factory=True,
                host="0.0.0.0",
                port=8080,
                access_log=False,
            )
        case ["worker"]:
            asyncio.run(worker.run())
        case ["seed"]:
            seed.seed(datetime.now(seed.INDIA).date())
        case ["verify-audit"]:
            verify_audit()
        case _:
            sys.exit("usage: python -m gawah setup|migrate|api|worker|seed|verify-audit")


if __name__ == "__main__":
    main()
