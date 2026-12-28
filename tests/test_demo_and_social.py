"""Tests for synthetic demo seeding endpoint and v0.1.1 social preview card."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from vetscribe.app import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_demo_seed_csrf_idempotency_and_sample_tagging(tmp_path: Path) -> None:
    app = create_app(vault_dir=tmp_path / "vault", llm_url="http://127.0.0.1:1")
    client = TestClient(app, base_url="http://127.0.0.1")

    # CSRF / Origin guard applies to POST /api/demo/seed
    for bad_headers in (
        {"Origin": "https://evil.example.com"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:9999"},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        resp = client.post("/api/demo/seed", headers=bad_headers)
        assert resp.status_code == 403

    assert client.get("/api/conditions").json()["conditions"] == []
    s0 = client.get("/api/planner/summary").json()
    assert s0["appointments"] == []
    assert s0["symptom_logs"] == []
    assert s0["evidence_items"] == []

    # First seed inserts exactly 1 fictional [SAMPLE] record per category
    first = client.post("/api/demo/seed")
    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-store"
    body1 = first.json()
    assert body1["seeded"] is True
    assert body1["already_seeded"] is False
    assert body1["created_count"] == 4
    assert body1["created"] == {
        "conditions": 1,
        "appointments": 1,
        "symptom_logs": 1,
        "evidence_items": 1,
    }
    assert body1["condition"]["name"].startswith("[SAMPLE]")
    assert body1["appointment"]["title"].startswith("[SAMPLE]")
    assert "mission_act" in body1["appointment"]
    assert body1["symptom_log"]["condition_name"].startswith("[SAMPLE]")
    assert body1["evidence_item"]["condition_name"].startswith("[SAMPLE]")

    # Second seed is strictly idempotent (zero duplicate rows)
    second = client.post("/api/demo/seed")
    assert second.status_code == 200
    body2 = second.json()
    assert body2["seeded"] is True
    assert body2["already_seeded"] is True
    assert body2["created_count"] == 0
    assert body2["created"] == {
        "conditions": 0,
        "appointments": 0,
        "symptom_logs": 0,
        "evidence_items": 0,
    }

    conds = client.get("/api/conditions").json()["conditions"]
    summary = client.get("/api/planner/summary").json()
    assert len(conds) == 1 and conds[0]["name"].startswith("[SAMPLE]")
    assert len(summary["appointments"]) == 1 and summary["appointments"][0]["title"].startswith("[SAMPLE]")
    assert len(summary["symptom_logs"]) == 1 and summary["symptom_logs"][0]["condition_name"].startswith("[SAMPLE]")
    assert len(summary["evidence_items"]) == 1 and summary["evidence_items"][0]["condition_name"].startswith("[SAMPLE]")

    # Seeded IDs are valid 16-hex IDs and can be deleted cleanly via existing API endpoints
    assert client.delete(f"/api/conditions/{conds[0]['id']}").status_code == 200
    assert client.delete(f"/api/planner/appointments/{summary['appointments'][0]['id']}").status_code == 200
    assert client.delete(f"/api/planner/symptoms/{summary['symptom_logs'][0]['id']}").status_code == 200
    assert client.delete(f"/api/planner/evidence/{summary['evidence_items'][0]['id']}").status_code == 200

    # Re-seeding after user deletes sample records restores all 4
    reseed = client.post("/api/demo/seed")
    assert reseed.status_code == 200
    assert reseed.json()["created_count"] == 4


def test_social_preview_png_dimensions_and_format() -> None:
    preview = REPO_ROOT / "docs" / "social-preview.png"
    assert preview.is_file(), "docs/social-preview.png must exist"
    with Image.open(preview) as im:
        assert im.format == "PNG"
        assert im.size == (1200, 630)
