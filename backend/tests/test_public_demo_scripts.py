import os
from pathlib import Path
import subprocess
import sys

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("script", "expected_lines"),
    [
        (
            "narrowed_verifier_poc_demo.py",
            (
                "First valid scan: ALLOW",
                "Repeated presentation of the same code: ALLOW",
                "  no per-presentation state: PASS",
                "Expired credential: BLOCK\n  stage: time_window",
                "Not-yet-valid credential: BLOCK\n  stage: time_window",
                "Revoked signing key: BLOCK\n  stage: key_status",
                "Inactive issuer: BLOCK\n  stage: issuer_status",
                "Destination mismatch: BLOCK\n  stage: payload_revalidation",
            ),
        ),
        (
            "qr_artifact_poc_demo.py",
            (
                "- scan roundtrip exact: True",
                "- first verification stage: accepted",
                "- second verification stage: accepted",
            ),
        ),
    ],
)
def test_public_verifier_demos_run_from_backend(script, expected_lines):
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        [sys.executable, f"scripts/{script}"],
        cwd=BACKEND_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    for expected in expected_lines:
        assert expected in result.stdout
