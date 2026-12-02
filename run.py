"""Локальный каталог. Запускайте обычным пользователем из корня проекта."""
import errno
import json
import os
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import time


def windows_postgres(pgdata):
    from embedded_postgres import PostgresServer
    from embedded_postgres._commands import pg_ctl
    from embedded_postgres.utils import PostmasterInfo, find_suitable_port

    class WindowsPostgres(PostgresServer):
        def ensure_postgres_running(self):
            def read_postmaster():
                try:
                    return PostmasterInfo.read_from_pgdata(self.pgdata)
                except (AssertionError, FileNotFoundError, ValueError):
                    # PostgreSQL may still be writing or removing postmaster.pid.
                    return None

            log = self.pgdata.with_suffix(".log")
            try:
                status = read_postmaster()
                if status is None or not status.is_running():
                    port = find_suitable_port("127.0.0.1")
                    # Crash recovery syncs files in PGDATA. Keep the open log outside it.
                    pg_ctl(["-w", "-t", "60", "-o", f"-h 127.0.0.1 -p {port}",
                            "-l", str(log), "start"], pgdata=self.pgdata, timeout=65,
                           creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    status = read_postmaster()
                    if status and status.is_running() and status.status == "ready":
                        self._postmaster_info = status
                        return
                    time.sleep(0.2)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                raise SystemExit(f"PostgreSQL не запустился. Журнал: {log}") from exc
            raise SystemExit(f"PostgreSQL не сообщил о готовности. Журнал: {log}")

    pgdata.mkdir(exist_ok=True)
    return WindowsPostgres(pgdata, cleanup_mode="stop")


@contextmanager
def database():
    if os.environ.get("DATABASE_URL"):
        yield
        return
    try:
        from embedded_postgres import get_server
    except ModuleNotFoundError as exc:
        if exc.name != "embedded_postgres":
            raise
        launch = "start.cmd" if os.name == "nt" else "bash scripts/start.sh"
        raise SystemExit(
            f"В Python {sys.executable} отсутствует embedded-postgres. "
            f"Запустите {launch} из папки проекта. Установка описана в README.md."
        ) from None
    local = Path(__file__).resolve().parent / "local"
    local.mkdir(exist_ok=True)
    pgdata = local / "pgdata"
    server = windows_postgres(pgdata) if os.name == "nt" else get_server(pgdata, cleanup_mode="stop")
    with server:
        os.environ["DATABASE_URL"] = server.get_uri()
        try:
            yield
        finally:
            del os.environ["DATABASE_URL"]


def archive_responds(port):
    connection = HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        connection.request("GET", "/openapi.json")
        response = connection.getresponse()
        if response.status != 200:
            return False
        spec = json.loads(response.read(65536))
        return (spec["info"]["title"] == "Архивная коллекция"
                and {"/search", "/facets", "/upload", "/ask"} <= spec["paths"].keys())
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError):
        return False
    finally:
        connection.close()


def serve():
    try:
        port = int(os.environ.get("PORT", 8000))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise SystemExit("PORT должен быть целым числом от 1 до 65535.") from None

    url = f"http://127.0.0.1:{port}/"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as exc:
            if exc.errno not in {errno.EADDRINUSE, 10048, 10013}:
                raise
            if archive_responds(port):
                print(f"Архив уже запущен. Откройте {url}")
                return
            change_port = "set PORT=8001 && start.cmd" if os.name == "nt" else "PORT=8001 bash scripts/start.sh"
            raise SystemExit(f"Порт {port} недоступен. Для запуска на другом порту: {change_port}") from None

        with database():
            import engine
            import uvicorn

            engine.initialize()
            config = uvicorn.Config("web.main:app", host="127.0.0.1", port=port)
            print(f"Архив: {url}", flush=True)
            uvicorn.Server(config).run(sockets=[listener])


def main():
    if os.name == "nt":
        for stream in (sys.stdout, sys.stderr):
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
    action = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if action not in {"serve", "init", "import", "evaluate", "backup", "restore", "enrich-entities"}:
        raise SystemExit("run.py serve | init | import FILE... | evaluate FILE | backup FILE | restore FILE | enrich-entities")
    if action == "serve":
        serve()
        return
    with database():
        import engine
        engine.initialize()
        if action in {"backup", "restore"}:
            from embedded_postgres._commands import POSTGRES_BIN_PATH
            import psycopg
            if len(sys.argv) != 3:
                raise SystemExit("Укажите один файл .dump")
            path = Path(sys.argv[2])
            dsn = os.environ["DATABASE_URL"]
            if action == "backup":
                with path.open("xb") as dest:
                    subprocess.run([POSTGRES_BIN_PATH / "pg_dump", "--dbname", dsn, "--format=c",
                                    "--schema=archive24", "--data-only"], stdout=dest, check=True)
            else:
                with psycopg.connect(dsn) as conn:
                    if conn.execute("SELECT EXISTS (SELECT FROM archive24.sources)").fetchone()[0]:
                        raise SystemExit("Для восстановления требуется пустой каталог.")
                subprocess.run([POSTGRES_BIN_PATH / "pg_restore", "--dbname", dsn, "--single-transaction",
                                "--no-owner", "--no-acl", path], check=True)
        else:
            sys.argv = ["engine", *sys.argv[1:]]
            runpy.run_module("engine", run_name="__main__")


if __name__ == "__main__":
    main()
