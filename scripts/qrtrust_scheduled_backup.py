#!/usr/bin/env python3
"""Run one scheduled recovery-point capture and replicate the verified pair."""

import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import signal
# The scheduler runs the two operator-configured executable paths directly.
import subprocess  # nosec B404
import sys
from tempfile import NamedTemporaryFile
import time
from uuid import uuid4

from qrtrust_recovery_point import (
    BROKER_IMAGE, JOB_DIR, JOB_ID, JOB_LOCK, RESUME_MARKER, VERIFIED_COPY,
    copy_point, read_json, seal, summarize,
)


class JobInterrupted(Exception):
    pass


def interrupt(_signum, _frame):
    raise JobInterrupted("The scheduled backup was interrupted.")


def invoke_hook(path: Path, stage: Path, point_id: str, timeout: int, log, cancelled) -> None:
    if not path.is_absolute():
        raise ValueError("A scheduled backup hook must use an absolute executable path.")
    deadline = time.monotonic() + timeout
    # The CLI resolves and validates the executable. The stage and ID are argv.
    with subprocess.Popen(  # nosec B603
        [str(path), str(stage), point_id],
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    ) as process:
        try:
            while True:
                if cancelled():
                    raise JobInterrupted("The scheduled backup was interrupted during capture.")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"Hook {path.name} exceeded {timeout} seconds.")
                try:
                    status = process.wait(timeout=min(remaining, 0.2))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except (TimeoutError, JobInterrupted, KeyboardInterrupt):
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise
    if status:
        raise RuntimeError(f"Hook {path.name} exited with status {status}.")


def record(receipt: Path, result: dict) -> None:
    with NamedTemporaryFile(dir=receipt.parent, prefix=".receipt-", mode="w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
        os.link(handle.name, receipt)


def recover(args: argparse.Namespace, pending: Path) -> tuple[int, dict]:
    marker = read_json(pending)
    point_id = marker["recovery_point_id"]
    if not JOB_ID.fullmatch(point_id):
        raise ValueError("The pending recovery point ID is invalid.")
    stage = pending.parent.parent / f".capture-{point_id}"
    if marker["resume_hook"] != str(args.resume) or not stage.is_dir():
        raise ValueError("Use the original resume executable and retain its staging directory.")
    log_path = pending.parent / f"{point_id}-resume-{uuid4().hex[:12]}.log"
    result = {"recovery_point_id": point_id, "log": str(log_path)}
    try:
        with log_path.open("xb") as log:
            invoke_hook(args.resume, stage, point_id, args.resume_timeout, log, lambda: False)
    except (RuntimeError, OSError, JobInterrupted, KeyboardInterrupt) as error:
        return 1, {**result, "status": "resume-failed", "error": str(error) or type(error).__name__}
    pending.unlink()
    return 0, {**result, "status": "resumed"}


def run_job(args: argparse.Namespace, local: Path, storage: Path, pending: Path) -> tuple[int, dict]:
    started = datetime.now(timezone.utc)
    point_id = f"{started:%Y%m%dT%H%M%SZ}-{uuid4().hex[:12]}"
    job_dir = pending.parent
    job_dir.mkdir(exist_ok=True)
    stage = local / f".capture-{point_id}"
    log_path = job_dir / f"{point_id}.log"
    receipt = job_dir / f"{point_id}.json"
    result = {
        "recovery_point_id": point_id,
        "started_at": started.isoformat(),
        "receipt": str(receipt),
        "log": str(log_path),
        "capture": "pending",
        "resume": "pending",
        "local": "pending",
        "replica": "pending",
    }
    stage.mkdir()
    with log_path.open("xb") as log:
        cancelled = False

        def cancel(_signum, _frame):
            nonlocal cancelled
            cancelled = True

        def run_phase(phase, is_cancelled):
            try:
                invoke_hook(getattr(args, phase), stage, point_id, getattr(args, f"{phase}_timeout"), log, is_cancelled)
            except (RuntimeError, OSError, JobInterrupted, KeyboardInterrupt) as error:
                result[phase] = "failed"
                result[f"{phase}_error"] = str(error) or type(error).__name__
            else:
                result[phase] = "returned"

        record(pending, {"recovery_point_id": point_id, "resume_hook": str(args.resume)})
        previous = signal.signal(signal.SIGTERM, cancel)
        try:
            try:
                run_phase("capture", lambda: cancelled)
            finally:
                run_phase("resume", lambda: False)
        finally:
            signal.signal(signal.SIGTERM, previous)

    if result["resume"] == "returned":
        pending.unlink()
    if cancelled:
        result["interrupted"] = True
    if result["capture"] == result["resume"] == "returned" and not cancelled:
        try:
            point = summarize(stage, point_id, args.broker_image)
            seal(stage, point)
            destination = local / point_id
            stage.rename(destination)
            result["local"] = "sealed"
            result["local_path"] = str(destination)
            if local.stat().st_dev == storage.stat().st_dev:
                raise ValueError("Replica storage is on the same filesystem as the source.")
            result["replica"] = copy_point(destination, storage)["status"]
        except (ValueError, KeyError, TypeError, AttributeError, OSError, JobInterrupted, KeyboardInterrupt) as error:
            phase = "replica" if result["local"] == "sealed" else "local"
            result[phase] = "failed"
            result[f"{phase}_error"] = str(error) or type(error).__name__
    if stage.exists():
        result["staging_path"] = str(stage)
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    record(receipt, result)
    return (0 if result["replica"] in VERIFIED_COPY else 1), result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-root", required=True, type=Path)
    parser.add_argument("--storage", required=True, type=Path)
    parser.add_argument("--broker-image", required=True)
    parser.add_argument("--capture", required=True, type=Path, help="Site capture executable.")
    parser.add_argument("--resume", required=True, type=Path, help="Site resume executable.")
    parser.add_argument("--capture-timeout", required=True, type=int, help="Capture timeout in seconds.")
    parser.add_argument("--resume-timeout", required=True, type=int, help="Resume timeout in seconds.")
    parser.add_argument("--resume-pending", action="store_true", help="Recover an interrupted job without capturing again.")
    args = parser.parse_args()
    if args.capture_timeout < 1 or args.resume_timeout < 1:
        parser.error("Hook timeouts must be positive.")
    if not BROKER_IMAGE.fullmatch(args.broker_image):
        parser.error("--broker-image must be a SHA-256 digest.")
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupt)
    try:
        local = args.local_root.resolve(strict=True)
        for phase in (("resume",) if args.resume_pending else ("capture", "resume")):
            path = getattr(args, phase).resolve(strict=True)
            if not path.is_file() or not os.access(path, os.X_OK):
                raise ValueError(f"The {phase} hook must be an executable file.")
            setattr(args, phase, path)
        with (local / JOB_LOCK).open("a+b") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print(json.dumps({"status": "overlap-refused"}))
                return 75
            pending = local / JOB_DIR / RESUME_MARKER
            if args.resume_pending:
                status, result = recover(args, pending)
            elif pending.exists():
                status, result = 1, {"status": "resume-required", "marker": str(pending)}
            else:
                storage = args.storage.resolve(strict=True)
                if local.stat().st_dev == storage.stat().st_dev:
                    raise ValueError("Replica storage is on the same filesystem as the source.")
                if not storage.is_dir():
                    raise ValueError("Replica storage must be an existing directory.")
                status, result = run_job(args, local, storage, pending)
    except (ValueError, TypeError, KeyError, OSError, JobInterrupted, KeyboardInterrupt) as error:
        print(json.dumps({"status": "job-refused", "error": str(error) or type(error).__name__}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
