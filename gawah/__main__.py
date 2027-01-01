"""Run with: python -m gawah setup, migrate or api."""

import logging
import sys

import uvicorn

from gawah import db, setup


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    # psycopg logs raw database messages, which we never want in our logs.
    logging.getLogger("psycopg").setLevel(logging.CRITICAL)
    match sys.argv[1:]:
        case ["setup"]:
            setup.create_secrets(db.secrets_folder())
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
        case _:
            sys.exit("usage: python -m gawah setup|migrate|api")


if __name__ == "__main__":
    main()
