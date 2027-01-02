"""Makes the passwords and keys on first start. Files that already exist are left alone."""

import os
import secrets
from pathlib import Path

# User IDs inside the containers.
ROOT = 0
POSTGRES_USER = 999
APP_USER = 10001

# Only the listed user can read each file, so the app never sees the postgres password.
# migrate runs as root because it needs both passwords.
READABLE_BY = {
    "postgres_password": POSTGRES_USER,
    "app_password": APP_USER,
    "device_master_key": APP_USER,
    "entity_key": APP_USER,
    "audit_key": APP_USER,
}


def create_secrets(folder: Path) -> None:
    for name, user_id in READABLE_BY.items():
        secret_file = folder / name
        if secret_file.exists():
            continue
        # Write to a temporary file first, so a crash never leaves half a secret behind.
        temporary_file = folder / f".{name}.{secrets.token_hex(8)}"
        descriptor = os.open(temporary_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
        try:
            with os.fdopen(descriptor, "w", encoding="ascii") as file:
                file.write(secrets.token_hex(32))
            os.chown(temporary_file, user_id, ROOT)
            # link() fails if the file is already there, so two setups cannot overwrite each other.
            os.link(temporary_file, secret_file)
        except FileExistsError:
            pass
        finally:
            temporary_file.unlink()


def give_to_app(folder: Path) -> None:
    """A new volume belongs to root, but the app must write its audit codes there."""
    folder.mkdir(parents=True, exist_ok=True)
    os.chown(folder, APP_USER, ROOT)
