"""Launcher & optional env-driven release hygiene checks for VetScribe."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def test_optional_denylist_hygiene_scan() -> None:
    """Scan all git-tracked paths and contents against RELEASE_HYGIENE_DENYLIST when provided."""
    raw = (os.environ.get("RELEASE_HYGIENE_DENYLIST") or "").strip()
    if not raw:
        pytest.skip("RELEASE_HYGIENE_DENYLIST unset")
    terms = [t.strip() for t in raw.split(",") if t.strip()]
    pattern = re.compile("|".join(re.escape(t) for t in terms), re.IGNORECASE)
    listed_bytes = subprocess.check_output(["git", "-C", str(REPO_ROOT), "ls-files", "-z"], timeout=10)
    for rel_b in listed_bytes.split(b"\x00"):
        if not rel_b:
            continue
        rel = rel_b.decode("utf-8", errors="surrogateescape")
        if pattern.search(rel):
            pytest.fail(f"Denied term found in tracked filename {rel}", pytrace=False)
        path = REPO_ROOT / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if pattern.search(text):
            pytest.fail(f"Denied term found in tracked file {rel}", pytrace=False)


def test_launchers_bind_loopback_and_harden_batch() -> None:
    run_sh = (SCRIPTS_DIR / "run-local.sh").read_text(encoding="utf-8")
    assert "--host 127.0.0.1" in run_sh
    assert "0.0.0.0" not in run_sh

    win_bat = (SCRIPTS_DIR / "launch-windows.bat").read_text(encoding="utf-8")
    assert 'set "HOST=127.0.0.1"' in win_bat
    assert "--host %HOST% --port %PORT%" in win_bat
    assert "0.0.0.0" not in win_bat
    assert not re.search(r"^\s*echo\b.*%VETSCRIBE_VAULT_DIR%", win_bat, re.IGNORECASE | re.MULTILINE)
    assert "sys.version_info >= (3, 11)" in win_bat
    assert "if errorlevel 1 pause" in win_bat
    assert ' -I -c "import vetscribe"' in win_bat
    assert '\\"' not in win_bat  # cmd.exe does not support \" escaping

    mac_cmd = (SCRIPTS_DIR / "launch-macos.command").read_text(encoding="utf-8")
    assert 'HOST="127.0.0.1"' in mac_cmd
    assert '--host "${HOST}" --port "${PORT}"' in mac_cmd
    assert "0.0.0.0" not in mac_cmd
    assert "sys.version_info >= (3, 11)" in mac_cmd
    assert ' -I -c "import vetscribe"' in mac_cmd
    if os.name == "posix":
        assert os.access(SCRIPTS_DIR / "launch-macos.command", os.X_OK)


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_posix_launchers_syntax() -> None:
    for name in ("run-local.sh", "launch-macos.command"):
        proc = subprocess.run(["bash", "-n", str(SCRIPTS_DIR / name)], capture_output=True, text=True, timeout=10)
        assert proc.returncode == 0, f"bash -n failed for {name}: {proc.stderr}"
