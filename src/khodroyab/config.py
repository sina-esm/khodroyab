"""Resolve PostgreSQL settings for installed and local Windows setups."""

import os
from pathlib import Path

from psycopg.conninfo import make_conninfo


RUNTIME_DIR = "BamaScrapyRuntime"
LOCAL_PORT = 55432
APP_ROLE = "bama_app"
DATABASE = "bama"


def database_url():
    if dsn := os.environ.get("BAMA_DATABASE_URL", "").strip():
        return dsn
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        password_file = Path(local_appdata) / RUNTIME_DIR / f"{APP_ROLE}.password"
        if password_file.is_file():
            return make_conninfo(
                host="127.0.0.1", port=LOCAL_PORT, dbname=DATABASE, user=APP_ROLE,
                password=password_file.read_text(encoding="ascii").strip(),
            )
    raise ValueError("Set BAMA_DATABASE_URL or initialize the local Windows PostgreSQL database.")
