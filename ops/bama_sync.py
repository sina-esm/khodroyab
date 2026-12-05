"""Maintain the local PostgreSQL database and refresh Bama listings on Windows."""

import argparse
import logging
import lzma
import msvcrt
import os
import secrets
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from contextlib import contextmanager
from datetime import timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from khodroyab.config import APP_ROLE, DATABASE, LOCAL_PORT, RUNTIME_DIR
from khodroyab.store import PostgresError
from khodroyab.sync import DEFAULT_PAGES, sync_listings

ROOT = Path(os.environ["LOCALAPPDATA"]) / RUNTIME_DIR
CLUSTER = ROOT / "data"
SERVER = ROOT / "server"
ADMIN = "postgres"
PG_VERSION = "18.7.0"
PKG = "embedded-postgres-binaries-windows-amd64"
PKG_URL = (
    "https://repo.maven.apache.org/maven2/io/zonky/test/postgres/"
    f"{PKG}/{PG_VERSION}/{PKG}-{PG_VERSION}.jar"
)

logger = logging.getLogger("bama.sync")


@contextmanager
def run_lock():
    with (ROOT / "sync.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise RuntimeError("Another Bama database operation is running.") from error
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def password(role, create=False):
    path = ROOT / f"{role}.password"
    if create and not path.exists():
        path.write_text(secrets.token_hex(32) + "\n", encoding="ascii")
    return path.read_text(encoding="ascii").strip()


def connect_info(role, database):
    return make_conninfo(
        host="127.0.0.1", port=LOCAL_PORT, user=role, dbname=database,
        password=password(role), connect_timeout=5,
    )


def tool(executable, *args, timeout=60, check=True):
    return subprocess.run(
        [str(SERVER / "bin" / f"{executable}.exe"), *map(str, args)],
        capture_output=True, text=True, errors="replace", timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW, check=check,
    )


def install_server():
    if not (SERVER / "bin" / "pg_ctl.exe").is_file():
        logger.info("Downloading PostgreSQL %s", PG_VERSION)
        with TemporaryDirectory(dir=ROOT, prefix="install-") as workdir:
            stage = Path(workdir)
            archive = stage / "postgres.jar"
            urllib.request.urlretrieve(PKG_URL, archive)
            with zipfile.ZipFile(archive) as package:
                bundle, = [name for name in package.namelist() if name.endswith((".txz", ".tar.xz"))]
                with package.open(bundle) as compressed, lzma.LZMAFile(compressed) as expanded:
                    with tarfile.open(fileobj=expanded, mode="r|") as files:
                        files.extractall(stage / "bundle", filter="data")
            initdb, = (stage / "bundle").rglob("initdb.exe")
            initdb.parent.parent.rename(SERVER)

    if not (CLUSTER / "PG_VERSION").is_file():
        logger.info("Initializing the local PostgreSQL cluster")
        password(ADMIN, create=True)
        with TemporaryDirectory(dir=ROOT, prefix="init-") as workdir:
            initial_data = Path(workdir) / "data"
            tool(
                "initdb", "-D", initial_data, "-U", ADMIN, "-E", "UTF8", "--no-locale",
                "--auth=scram-sha-256", f"--pwfile={ROOT / f'{ADMIN}.password'}",
            )
            with (initial_data / "postgresql.conf").open("a", encoding="ascii") as config:
                config.write(f"\nlisten_addresses = '127.0.0.1'\nport = {LOCAL_PORT}\n")
            initial_data.rename(CLUSTER)


def start_server():
    if not (CLUSTER / "PG_VERSION").is_file():
        raise RuntimeError("Run bama_sync.py --setup to initialize PostgreSQL.")
    if tool("pg_ctl", "status", "-D", CLUSTER, check=False).returncode != 0:
        # The server can inherit the controller's stdout on Windows. A file
        # avoids waiting for EOF from a pipe the long-running server still owns.
        with (ROOT / "pg_ctl.log").open("ab") as log:
            subprocess.run(
                [str(SERVER / "bin" / "pg_ctl.exe"), "start", "-D", str(CLUSTER),
                 "-l", str(ROOT / "postgres.log"), "-w", "-t", "20"],
                stdout=log, stderr=subprocess.STDOUT, timeout=30,
                creationflags=subprocess.CREATE_NO_WINDOW, check=True,
            )


def create_database():
    app_password = password(APP_ROLE, create=True)
    with psycopg.connect(connect_info(ADMIN, "postgres"), autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (APP_ROLE,)).fetchone() is None:
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(APP_ROLE), sql.Literal(app_password)
            ))
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DATABASE,)).fetchone() is None:
            conn.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(DATABASE), sql.Identifier(APP_ROLE)
            ))


def report():
    with psycopg.connect(connect_info(APP_ROLE, DATABASE)) as conn:
        count, sold, last_seen = conn.execute(
            "SELECT count(*), count(*) FILTER (WHERE is_sold), max(last_seen_at) FROM bama_ads"
        ).fetchone()
        logger.info(
            "PostgreSQL %s | database=%s | total=%d | sold=%d | last_seen_utc=%s",
            conn.info.server_version, DATABASE, count, sold,
            last_seen.astimezone(timezone.utc) if last_seen else None,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--setup", action="store_true", help="Install PostgreSQL and fetch the first live batch.")
    operation.add_argument("--status", action="store_true", help="Start PostgreSQL if needed and report totals.")
    operation.add_argument("--pages", type=int, default=DEFAULT_PAGES, help="Pages to refresh (default: %(default)s).")
    args = parser.parse_args()
    if args.pages < 1:
        parser.error("--pages must be at least 1")

    ROOT.mkdir(exist_ok=True)
    handlers = [RotatingFileHandler(ROOT / "sync.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
    )
    try:
        with run_lock():
            if args.setup:
                install_server()
            start_server()
            if args.setup:
                create_database()
            if not args.status:
                sync_listings(connect_info(APP_ROLE, DATABASE), args.pages)
            report()
    except subprocess.CalledProcessError as error:
        details = (error.stderr or error.stdout or "See pg_ctl.log and postgres.log.").strip()
        logger.error("%s failed: %s", Path(error.cmd[0]).name, details)
        return 1
    except psycopg.Error as error:
        logger.error("PostgreSQL operation failed (%s).", error.sqlstate or type(error).__name__)
        return 1
    except (OSError, ValueError, RuntimeError, PostgresError, subprocess.TimeoutExpired) as error:
        logger.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
