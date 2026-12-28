"""Node-based frontend regression checks for app.js async state safety (B2-R)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

APP_JS = Path(__file__).resolve().parents[1] / "src" / "vetscribe" / "static" / "app.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_app_js_syntax_and_async_guards() -> None:
    # Syntax check
    proc = subprocess.run(["node", "--check", str(APP_JS)], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"node --check failed: {proc.stderr}"

    src = APP_JS.read_text(encoding="utf-8")
    # Ensure per-page busy/save sets replaced single pendingPageId slot
    assert "pendingPageId" not in src
    assert "busyPages: new Set()" in src
    assert "pendingSaves: new Set()" in src
    # Ensure non-active page completion NEVER calls renderActivePage
    assert "updateProgressBadgeOnly();" in src
    # Ensure openDocument re-checks dirty/pendingSaves AFTER fetch
    open_idx = src.index("async function openDocument(")
    open_body = src[open_idx : open_idx + 900]
    fetch_pos = open_body.index("await api(")
    assert open_body.find("state.pendingSaves.size > 0", fetch_pos) != -1
    assert open_body.find("confirmDiscardIfDirty()", fetch_pos) != -1
    # Ensure index.html starts badge as Checking… rather than hardcoded 100% LOCAL
    html = (APP_JS.parent / "index.html").read_text(encoding="utf-8")
    assert "Checking…" in html
    assert "100% LOCAL" not in html
    # Ensure Load Sample Data button & banner exist and app.js has zero innerHTML sinks
    assert 'id="loadSampleBtn"' in html
    assert 'id="demoStatusBanner"' in html
    assert "loadSampleBtn" in src
    assert "demoStatusBanner" in src
    code_lines = [ln for ln in src.splitlines() if not ln.lstrip().startswith("//") and not ln.lstrip().startswith("/*")]
    assert not any(".innerHTML" in ln for ln in code_lines)
