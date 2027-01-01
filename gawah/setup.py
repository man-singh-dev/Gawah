"""Creates every secret once, in the Docker volume. Existing files are never changed."""

import os
import secrets
from pathlib import Path

# The numbers are the user IDs inside the containers.
ROOT = 0
POSTGRES_USER = 999
APP_USER = 10001

# Each file can be read only by its owner, so the app cannot read the postgres password.
# Root can read all of them, which is how "migrate" gets both passwords.
OWNERS = {
    "postgres_password": POSTGRES_USER,
    "app_password": APP_USER,
    "device_master_key": APP_USER,
    "entity_key": APP_USER,
    "audit_key": APP_USER,
}


def create_secrets(folder: Path) -> None:
    for name, owner in OWNERS.items():
        target = folder / name
        if target.exists():
            continue
        # Write a complete temporary file first. A crash cannot leave a half-written secret.
        temporary = folder / f".{name}.{secrets.token_hex(8)}"
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
        try:
            with os.fdopen(handle, "w", encoding="ascii") as file:
                file.write(secrets.token_hex(32))
            os.chown(temporary, owner, ROOT)
            # link() refuses to replace an existing file, so two setups cannot overwrite each other.
            os.link(temporary, target)
        except FileExistsError:
            pass
        finally:
            temporary.unlink()
