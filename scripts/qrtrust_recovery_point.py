#!/usr/bin/env python3
"""Record and verify a coordinated PostgreSQL and JetStream recovery point."""

import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory


POINT_FILES = (
    "postgres/database.dump",
    "postgres/collector-role-map.json",
    "postgres/manifest.json",
    "jetstream.tar",
    "broker-catalog.json",
    "drain.json",
)
QUEUES = ("artifact_publication", "verifier_cache", "outbox")
INDEX = "recovery-point.json"
BROKER_IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
JOB_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}")
JOB_LOCK = ".scheduled-backup.lock"
JOB_DIR = ".backup-jobs"
RESUME_MARKER = "needs-resume.json"
VERIFIED_COPY = {"copied-and-verified", "already-verified"}


def read_json(path: Path) -> dict:
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path.name}.")
    return value


def summarize(directory: Path, point_id: str, broker_image: str) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", point_id):
        raise ValueError("Recovery point ID must contain only letters, digits, underscores or hyphens.")
    if not BROKER_IMAGE.fullmatch(broker_image):
        raise ValueError("Expected the broker image digest in sha256 format.")
    if (directory / "postgres").is_symlink():
        raise ValueError("The postgres directory must be part of the recovery point.")
    files = {}
    for filename in POINT_FILES:
        path = directory / filename
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing or invalid recovery file {filename}.")
        with path.open("rb") as handle:
            files[filename] = {
                "bytes": os.fstat(handle.fileno()).st_size,
                "sha256": hashlib.file_digest(handle, "sha256").hexdigest(),
            }
        if files[filename]["bytes"] == 0:
            raise ValueError(f"Empty recovery file {filename}.")

    postgres = read_json(directory / "postgres/manifest.json")
    if postgres.get("schema") != "qrtrust.postgres-backup.v1":
        raise ValueError("Unexpected PostgreSQL manifest schema.")
    if postgres.get("collector_role_map_complete") is not True:
        raise ValueError("The recovery point needs a complete collector role map.")
    for name in ("database.dump", "collector-role-map.json"):
        if postgres["files"][name] != files[f"postgres/{name}"]:
            raise ValueError(f"PostgreSQL manifest does not match {name}.")

    drain = read_json(directory / "drain.json")
    for queue in QUEUES:
        count = drain[queue]["in_flight"]
        if type(count) is not int or count != 0:
            raise ValueError(f"Queue {queue} has not drained.")

    broker = read_json(directory / "broker-catalog.json")
    if not broker["catalog"]:
        raise ValueError("The broker catalog must cover the captured streams.")
    streams = {}
    for name, stream in broker["catalog"].items():
        for durable, state in stream["consumers"].items():
            counts = (state["num_pending"], state["num_ack_pending"])
            if any(type(count) is not int or count != 0 for count in counts):
                raise ValueError(f"Durable {name}/{durable} has not drained.")
        messages = stream["messages"]
        streams[name] = {
            "messages": len(messages),
            "first_sequence": messages[0]["seq"] if messages else None,
            "last_sequence": messages[-1]["seq"] if messages else None,
            "durables": {
                durable: state["ack_floor"] for durable, state in stream["consumers"].items()
            },
        }
    return {
        "schema": "qrtrust.recovery-point.v1",
        "recovery_point_id": point_id,
        "postgres_database": postgres["database"],
        "postgres_created_at": postgres["created_at"],
        "alembic_revisions": postgres["alembic_revisions"],
        "broker_image": broker_image,
        "broker_server_name": broker["server_name"],
        "streams": streams,
        "files": files,
    }


def seal(directory: Path, point: dict) -> None:
    with NamedTemporaryFile(dir=directory, prefix=".recovery-point-", mode="w", encoding="utf-8") as handle:
        json.dump(point, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.link(handle.name, directory / INDEX)


def verify(directory: Path) -> dict:
    index = directory / INDEX
    if directory.is_symlink() or index.is_symlink() or not index.is_file():
        raise ValueError("Missing or invalid recovery point index.")
    point = read_json(index)
    if point != summarize(directory, point["recovery_point_id"], point["broker_image"]):
        raise ValueError("Recovery point index does not match the captured files.")
    return point


def copy_point(source: Path, storage: Path) -> dict:
    point = verify(source)
    storage = storage.resolve(strict=True)
    source = source.resolve()
    if storage.is_relative_to(source):
        raise ValueError("Backup storage cannot be inside the source recovery point.")
    destination = storage / point["recovery_point_id"]
    if destination == source:
        raise ValueError("The source recovery point is already at the destination path.")
    with (storage / ".qrtrust-copy.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if destination.exists() or destination.is_symlink():
            if verify(destination) != point:
                raise ValueError("The destination already has different contents for this recovery point ID.")
            return {"destination": str(destination), "status": "already-verified"}

        with TemporaryDirectory(dir=storage, prefix=".qrtrust-copy-") as temporary:
            staging = Path(temporary)
            (staging / "postgres").mkdir()
            for filename in (*POINT_FILES, INDEX):
                with (source / filename).open("rb") as incoming, (staging / filename).open("xb") as outgoing:
                    shutil.copyfileobj(incoming, outgoing)
                    outgoing.flush()
                    os.fsync(outgoing.fileno())
            if verify(staging) != point:
                raise ValueError("The destination copy does not match the verified source.")
            staging.rename(destination)
    return {"destination": str(destination), "status": "copied-and-verified"}


def retention_plan(source: Path, storage: Path, keep: int, min_age_days: int) -> dict:
    source = source.resolve(strict=True)
    storage = storage.resolve(strict=True)
    if source == storage:
        raise ValueError("Use a separate replica directory for retention checks.")
    cutoff = datetime.now(timezone.utc) - timedelta(days=min_age_days)
    verified = []
    held = []
    for path in sorted(source.iterdir()):
        if path.name.startswith(".") or not path.is_dir():
            continue
        try:
            point = verify(path)
            if point["recovery_point_id"] != path.name:
                raise ValueError("The directory name does not match the recovery point ID.")
            created_at = datetime.fromisoformat(point["postgres_created_at"])
            if created_at.utcoffset() is None:
                raise ValueError("The recovery point timestamp needs a UTC offset.")
            if verify(storage / path.name) != point:
                raise ValueError("The replica differs from the source.")
        except (ValueError, TypeError, KeyError, AttributeError, OSError) as error:
            held.append({"id": path.name, "reason": str(error)})
            continue
        verified.append((created_at, path.name))

    verified.sort(reverse=True)
    retained = [point_id for _, point_id in verified[:keep]]
    eligible = []
    for created_at, point_id in verified[keep:]:
        if created_at >= cutoff:
            retained.append(point_id)
        else:
            eligible.append(point_id)
    return {"retained": retained, "eligible": eligible, "held": held}


def latest_job(local: Path) -> dict | None:
    jobs = local / JOB_DIR
    reports = []
    for path in jobs.glob("*.json"):
        if not JOB_ID.fullmatch(path.stem):
            continue
        receipt = read_json(path)
        if receipt["recovery_point_id"] != path.stem:
            raise ValueError(f"Job receipt identity does not match {path.name}.")
        reports.append((datetime.fromisoformat(receipt["finished_at"]), path.stem, receipt))
    return max(reports)[2] if reports else None


def job_state(local: Path) -> tuple[bool, str | None]:
    marker = local / JOB_DIR / RESUME_MARKER
    try:
        lock = (local / JOB_LOCK).open("rb")
    except FileNotFoundError:
        return False, str(marker) if marker.exists() else None
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True, None
        return False, str(marker) if marker.exists() else None


def newest_replica(storage: Path, now: datetime) -> tuple[dict | None, list[dict]]:
    candidates = []
    unusable = []
    for path in sorted(storage.iterdir()):
        if path.name.startswith(".") or not path.is_dir():
            continue
        try:
            if path.is_symlink() or (path / INDEX).is_symlink():
                raise ValueError("Recovery point directories and indexes must be local to replica storage.")
            index = read_json(path / INDEX)
            created_at = datetime.fromisoformat(index["postgres_created_at"])
            if created_at.utcoffset() is None or created_at > now:
                raise ValueError("Invalid recovery point timestamp.")
        except (ValueError, TypeError, KeyError, OSError) as error:
            unusable.append({"id": path.name, "reason": str(error)})
            continue
        candidates.append((created_at, path))
    for expected_time, path in sorted(candidates, reverse=True):
        try:
            point = verify(path)
            if point["recovery_point_id"] != path.name:
                raise ValueError("The directory name does not match the recovery point ID.")
            created_at = datetime.fromisoformat(point["postgres_created_at"])
            if created_at != expected_time:
                raise ValueError("The recovery point timestamp changed during verification.")
        except (ValueError, TypeError, KeyError, AttributeError, OSError) as error:
            unusable.append({"id": path.name, "reason": str(error)})
            continue
        return {
            "id": path.name, "created_at": created_at.isoformat(),
            "age_seconds": (now - created_at).total_seconds(),
        }, unusable
    return None, unusable


def backup_status(args: argparse.Namespace) -> dict:
    now = datetime.now(timezone.utc)
    local = args.directory.resolve(strict=True)
    active, pending = job_state(local)
    receipt = latest_job(local)
    issues = []
    storage_error = None
    try:
        storage = args.storage.resolve(strict=True)
        if local == storage or (args.require_separate_filesystem and local.stat().st_dev == storage.stat().st_dev):
            raise ValueError("Backup status requires the configured replica storage.")
        replica, unusable = newest_replica(storage, now)
        free_bytes = shutil.disk_usage(storage).free
    except (ValueError, OSError) as error:
        storage_error = str(error)
        replica, unusable, free_bytes = None, [], None
        issues.append("replica-storage-unavailable")
    if pending:
        issues.append("resume-required")
    if unusable:
        issues.append("replica-verification-failed")
    if replica is None:
        issues.append("no-verified-replica")
    elif replica["age_seconds"] > args.max_age_seconds:
        issues.append("replica-stale")
    if args.min_free_bytes is not None and free_bytes is not None and free_bytes < args.min_free_bytes:
        issues.append("replica-storage-low")
    if receipt:
        point_id = receipt["recovery_point_id"]
        if receipt["replica"] in VERIFIED_COPY and (replica is None or replica["id"] != point_id):
            try:
                if storage_error or verify(storage / point_id)["recovery_point_id"] != point_id:
                    raise ValueError("The recorded replica could not be verified.")
            except (ValueError, TypeError, KeyError, AttributeError, OSError):
                issues.append("last-job-replica-unavailable")
        if receipt["replica"] not in VERIFIED_COPY:
            issues.append("last-job-failed")
            if receipt["replica"] == "failed" and receipt["local"] == "sealed" and not storage_error:
                try:
                    local_point = verify(local / point_id)
                    if local_point["recovery_point_id"] == point_id and local_point == verify(storage / point_id):
                        issues.remove("last-job-failed")
                except (ValueError, TypeError, KeyError, AttributeError, OSError):
                    pass
    return {
        "checked_at": now.isoformat(), "job_in_progress": active,
        "resume_marker": pending, "latest_job": receipt, "latest_verified_replica": replica,
        "unusable_replicas": unusable, "storage_free_bytes": free_bytes, "storage_error": storage_error,
        "issues": issues,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    seal_parser = commands.add_parser("seal", help="Write a new recovery point index.")
    seal_parser.add_argument("directory", type=Path)
    seal_parser.add_argument("--id", required=True)
    seal_parser.add_argument("--broker-image", required=True)
    verify_parser = commands.add_parser("verify", help="Check a complete point before restore.")
    verify_parser.add_argument("directory", type=Path)
    copy_parser = commands.add_parser("copy", help="Copy and verify a complete point in backup storage.")
    copy_parser.add_argument("directory", type=Path)
    copy_parser.add_argument("storage", type=Path)
    retention_parser = commands.add_parser("retention-plan", help="Report which local points could expire.")
    retention_parser.add_argument("directory", type=Path, help="Directory containing sealed recovery points.")
    retention_parser.add_argument("storage", type=Path, help="Directory containing the verified replicas.")
    retention_parser.add_argument("--keep", required=True, type=int)
    retention_parser.add_argument("--min-age-days", required=True, type=int)
    status_parser = commands.add_parser("status", help="Check recovery readiness and replica age.")
    status_parser.add_argument("directory", type=Path, help="Local root used by the scheduled job.")
    status_parser.add_argument("storage", type=Path, help="Directory containing the verified replicas.")
    status_parser.add_argument("--max-age-seconds", required=True, type=int)
    status_parser.add_argument("--min-free-bytes", type=int)
    for command in (copy_parser, retention_parser, status_parser):
        command.add_argument("--require-separate-filesystem", action="store_true",
                             help="Refuse if source and backup storage are on the same filesystem.")
    args = parser.parse_args()
    if args.command == "retention-plan" and (args.keep < 1 or args.min_age_days < 0):
        parser.error("--keep must be positive and --min-age-days must be nonnegative.")
    if args.command == "status" and (args.max_age_seconds < 1 or (args.min_free_bytes or 0) < 0):
        parser.error("--max-age-seconds must be positive and --min-free-bytes must be nonnegative.")
    os.umask(0o077)
    try:
        if args.command != "status" and getattr(args, "require_separate_filesystem", False):
            if args.directory.stat().st_dev == args.storage.stat().st_dev:
                raise ValueError("Backup storage is on the same filesystem as the source.")
        if args.command == "seal":
            point = summarize(args.directory, args.id, args.broker_image)
            seal(args.directory, point)
            result = {"recovery_point_id": point["recovery_point_id"]}
        elif args.command == "verify":
            point = verify(args.directory)
            result = {"recovery_point_id": point["recovery_point_id"]}
        elif args.command == "copy":
            result = copy_point(args.directory, args.storage)
        elif args.command == "retention-plan":
            result = retention_plan(args.directory, args.storage, args.keep, args.min_age_days)
        else:
            result = backup_status(args)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, OverflowError) as error:
        if args.command == "status":
            print(json.dumps({"operation": "status", "issues": ["status-check-failed"], "error": str(error)}))
            return 1
        print(f"Recovery point {args.command} failed. {error}", file=sys.stderr)
        return 1
    print(json.dumps({**result, "operation": args.command}))
    return 1 if result.get("issues") else 0


if __name__ == "__main__":
    raise SystemExit(main())
