#!/usr/bin/env python3
"""Publish one QR Trust PostgreSQL backup bundle for an operator's scheduler."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import selectors
from shutil import which
import signal
# PostgreSQL clients run directly with resolved executable paths and argument lists.
import subprocess  # nosec B404
import sys
from tempfile import TemporaryDirectory
import time
from typing import BinaryIO
from uuid import uuid4


SNAPSHOT_QUERY = rb"""
begin isolation level repeatable read read only;
select count(*) = 1 as found_ledger, min(n.nspname) as ledger_schema
from pg_catalog.pg_class c
join pg_catalog.pg_namespace n on n.oid = c.relnamespace
where c.relname = 'alembic_version'
  and c.relkind in ('r', 'p') and c.relpersistence <> 't'
\gset
\if :found_ledger
select jsonb_build_object(
  'snapshot', pg_export_snapshot(),
  'database', current_database(),
  'server_version_num', current_setting('server_version_num'),
  'alembic_schema', :'ledger_schema',
  'alembic_revisions', (
    select coalesce(jsonb_agg(version_num order by version_num), '[]'::jsonb)
    from :"ledger_schema".alembic_version
  ),
  'collector_roles', (
    select coalesce(jsonb_agg(
             jsonb_build_object('source_role_oid', b.collector_role_oid, 'role_name', r.rolname)
             order by b.collector_role_oid
           ), '[]'::jsonb)
    from (select distinct collector_role_oid from qr_trust.runtime_collector_bindings) b
    left join pg_catalog.pg_roles r on r.oid = b.collector_role_oid
  )
);
\else
select jsonb_build_object('error', 'Expected exactly one PostgreSQL Alembic ledger.');
\endif
"""


class BackupError(Exception):
    pass


def postgres_client(name: str) -> str:
    executable = which(name)
    if executable is None or not Path(executable).is_absolute():
        raise BackupError(f"Install {name} and put its absolute directory on PATH.")
    return str(Path(executable).resolve(strict=True))


def remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise BackupError("The PostgreSQL backup timed out.")
    return seconds


def read_snapshot(pipe: BinaryIO, deadline: float) -> dict:
    line = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(pipe, selectors.EVENT_READ)
        while b"\n" not in line:
            if not selector.select(remaining(deadline)):
                raise BackupError("Timed out reading the PostgreSQL backup snapshot.")
            chunk = os.read(pipe.fileno(), 8192)
            if not chunk:
                raise BackupError("psql did not return a backup snapshot.")
            line.extend(chunk)
    try:
        return json.loads(line.split(b"\n", 1)[0])
    except ValueError as error:
        raise BackupError("psql returned invalid backup snapshot metadata.") from error


def run_client(command: list[str], env: dict[str, str], deadline: float) -> None:
    # The caller supplies a resolved PostgreSQL client and passes options as argv.
    result = subprocess.run(  # nosec B603
        command,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=remaining(deadline),
    )
    if result.returncode:
        raise BackupError(f"{command[0]} exited with status {result.returncode}.")


def backup(args: argparse.Namespace) -> Path:
    started_at = datetime.now(timezone.utc)
    deadline = time.monotonic() + args.timeout_seconds
    psql = postgres_client("psql")
    pg_dump = postgres_client("pg_dump")
    pg_restore = postgres_client("pg_restore")
    env = {**os.environ}
    env.setdefault("PGCONNECT_TIMEOUT", "5")
    output = args.output_directory.resolve()
    destination = output / f"qrtrust-{started_at:%Y%m%dT%H%M%SZ}-{uuid4().hex[:12]}"

    with TemporaryDirectory(prefix=".qrtrust-backup-", dir=output) as temporary:
        directory = Path(temporary)
        dump = directory / "database.dump"
        # psql receives fixed options and reads the constant snapshot query on stdin.
        exporter = subprocess.Popen(  # nosec B603
            [psql, "-X", "-qAtw", "-v", "ON_ERROR_STOP=1"],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        try:
            exporter.stdin.write(SNAPSHOT_QUERY)
            exporter.stdin.flush()
            metadata = read_snapshot(exporter.stdout, deadline)
            if "error" in metadata:
                raise BackupError(metadata["error"])
            if metadata["database"] != args.expected_database:
                raise BackupError("Connected database differs from --expected-database.")
            run_client(
                [pg_dump, "--no-password", "--format=custom",
                 f"--snapshot={metadata.pop('snapshot')}", f"--file={dump}"],
                env,
                deadline,
            )
            exporter.stdin.close()
            if exporter.wait(timeout=remaining(deadline)) != 0:
                raise BackupError("The backup snapshot session did not close successfully.")
        finally:
            if exporter.poll() is None:
                exporter.kill()
            exporter.wait()
            exporter.stdin.close()
            exporter.stdout.close()

        run_client([pg_restore, "--list", str(dump)], env, deadline)
        role_map = directory / "collector-role-map.json"
        roles = metadata.pop("collector_roles")
        role_map.write_text(json.dumps(roles, indent=2) + "\n", encoding="utf-8")
        files = {}
        for path in (dump, role_map):
            with path.open("rb") as handle:
                files[path.name] = {
                    "bytes": path.stat().st_size,
                    "sha256": hashlib.file_digest(handle, "sha256").hexdigest(),
                }
        manifest = {
            "schema": "qrtrust.postgres-backup.v1",
            **metadata,
            "created_at": started_at.isoformat(),
            "collector_role_map_complete": all(role["role_name"] is not None for role in roles),
            "files": files,
        }
        (directory / "manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        directory.rename(destination)

    return destination


def stop_backup(_signum, _frame):
    raise BackupError("The backup job was interrupted.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--output-directory", required=True, type=Path)
    parser.add_argument("--timeout-seconds", type=int, default=1800)
    args = parser.parse_args()
    if args.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be positive.")
    os.umask(0o077)
    signal.signal(signal.SIGTERM, stop_backup)
    try:
        directory = backup(args)
    except BackupError as error:
        print(str(error), file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print("The PostgreSQL backup timed out.", file=sys.stderr)
        return 1
    except (KeyError, OSError, TypeError, KeyboardInterrupt):
        print("Could not complete the PostgreSQL backup bundle.", file=sys.stderr)
        return 1
    print(json.dumps({"backup_directory": str(directory)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
