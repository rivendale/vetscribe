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

    # First seed inserts exactly 1 fictional [SAMPLE] record per category (counts-only response)
    first = client.post("/api/demo/seed")
    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-store"
    body1 = first.json()
    assert body1 == {
        "seeded": True,
        "already_seeded": False,
        "created_count": 4,
        "created": {
            "conditions": 1,
            "appointments": 1,
            "symptom_logs": 1,
            "evidence_items": 1,
        },
    }

    # Second seed is strictly idempotent (zero duplicate rows)
    second = client.post("/api/demo/seed")
    assert second.status_code == 200
    body2 = second.json()
    assert body2 == {
        "seeded": True,
        "already_seeded": True,
        "created_count": 0,
        "created": {
            "conditions": 0,
            "appointments": 0,
            "symptom_logs": 0,
            "evidence_items": 0,
        },
    }

    conds = client.get("/api/conditions").json()["conditions"]
    summary = client.get("/api/planner/summary").json()
    assert len(conds) == 1 and conds[0]["name"].startswith("[SAMPLE]")
    assert len(summary["appointments"]) == 1 and summary["appointments"][0]["title"].startswith("[SAMPLE]")
    assert "mission_act" in summary["appointments"][0]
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


def test_demo_seed_refuses_populated_vault_without_mutation(tmp_path: Path) -> None:
    app = create_app(vault_dir=tmp_path / "populated_vault", llm_url="http://127.0.0.1:1")
    client = TestClient(app, base_url="http://127.0.0.1")

    # Populate with a real 30% condition and an unrelated appointment whose title starts with "[sample]"
    add_c = client.post(
        "/api/conditions",
        json={
            "name": "Lumbosacral Strain",
            "dc_code": "5237",
            "rating_pct": 30,
            "extremity": "none",
            "service_connected": True,
        },
    )
    assert add_c.status_code == 200
    add_a = client.post(
        "/api/planner/appointments",
        json={
            "title": "[sample] unrelated",
            "clinic": "Private PT",
            "care_type": "specialty",
            "status": "scheduled",
            "scheduled_at": "2026-12-30T10:00",
        },
    )
    assert add_a.status_code == 200

    before_calc = client.get("/api/rating/calculate").json()
    assert before_calc["summary"]["final_rating"] == 30

    resp = client.post("/api/demo/seed")
    assert resp.status_code == 409
    assert resp.headers["cache-control"] == "no-store"

    after_conds = client.get("/api/rating/calculate").json()
    assert len(after_conds["conditions"]) == 1
    assert after_conds["conditions"][0]["name"] == "Lumbosacral Strain"
    assert after_conds["summary"]["final_rating"] == 30

    summary = client.get("/api/planner/summary").json()
    assert len(summary["appointments"]) == 1
    assert summary["appointments"][0]["title"] == "[sample] unrelated"
    assert summary["symptom_logs"] == []
    assert summary["evidence_items"] == []


def test_demo_seed_refuses_claim_meta_and_modified_demo_record(tmp_path: Path) -> None:
    # 1) Nonempty claim_meta triggers 409 without inserting sample rows
    app_meta = create_app(vault_dir=tmp_path / "meta_vault", llm_url="http://127.0.0.1:1")
    client_meta = TestClient(app_meta, base_url="http://127.0.0.1")
    assert client_meta.put("/api/planner/meta", json={"preferred_clinic": "Fixture Clinic"}).status_code == 200
    r_meta = client_meta.post("/api/demo/seed")
    assert r_meta.status_code == 409
    assert client_meta.get("/api/conditions").json()["conditions"] == []
    assert client_meta.get("/api/planner/summary").json()["appointments"] == []

    # 2) User edits a seeded appointment into a personal note, deletes sample condition -> reseed must refuse (409)
    app_edit = create_app(vault_dir=tmp_path / "edit_vault", llm_url="http://127.0.0.1:1")
    client_edit = TestClient(app_edit, base_url="http://127.0.0.1")
    assert client_edit.post("/api/demo/seed").status_code == 200
    appt = client_edit.get("/api/planner/summary").json()["appointments"][0]
    cond = client_edit.get("/api/conditions").json()["conditions"][0]
    assert client_edit.patch(
        f"/api/planner/appointments/{appt['id']}",
        json={"title": "Personal appointment", "clinic": "Fixture Clinic", "notes": ""},
    ).status_code == 200
    assert client_edit.delete(f"/api/conditions/{cond['id']}").status_code == 200
    r_edit = client_edit.post("/api/demo/seed")
    assert r_edit.status_code == 409
    assert client_edit.get("/api/conditions").json()["conditions"] == []
    assert client_edit.get("/api/planner/summary").json()["appointments"][0]["title"] == "Personal appointment"

    # 3) Date-only edits (requested_date, scheduled_at, entry_date) also refuse reseeding (409)
    for field, value in (
        ("requested_date", "2020-01-01"),
        ("scheduled_at", "2030-02-01T11:30"),
        ("entry_date", "2020-01-01"),
    ):
        app_dt = create_app(vault_dir=tmp_path / f"dt_{field}", llm_url="http://127.0.0.1:1")
        client_dt = TestClient(app_dt, base_url="http://127.0.0.1")
        assert client_dt.post("/api/demo/seed").status_code == 200
        cond_dt = client_dt.get("/api/conditions").json()["conditions"][0]
        assert client_dt.delete(f"/api/conditions/{cond_dt['id']}").status_code == 200
        if field == "entry_date":
            import sqlite3
            with sqlite3.connect(tmp_path / f"dt_{field}" / "db" / "vetscribe.sqlite3") as conn:
                conn.execute("UPDATE symptom_logs SET entry_date = ?", (value,))
                conn.commit()
        else:
            appt_dt = client_dt.get("/api/planner/summary").json()["appointments"][0]
            assert client_dt.patch(f"/api/planner/appointments/{appt_dt['id']}", json={field: value}).status_code == 200
        assert client_dt.post("/api/demo/seed").status_code == 409
        assert client_dt.get("/api/conditions").json()["conditions"] == []

    # 4) Unmodified rows seeded on a prior UTC calendar day still reseed idempotently (200)
    app_prev = create_app(vault_dir=tmp_path / "prev_day", llm_url="http://127.0.0.1:1")
    client_prev = TestClient(app_prev, base_url="http://127.0.0.1")
    assert client_prev.post("/api/demo/seed").status_code == 200
    import sqlite3
    with sqlite3.connect(tmp_path / "prev_day" / "db" / "vetscribe.sqlite3") as conn:
        conn.execute(
            "UPDATE appointments SET created_at = '2026-12-01T12:00:00+00:00', updated_at = '2026-12-01T12:00:00+00:00', requested_date = '2026-11-21', scheduled_at = '2026-12-08T09:30'"
        )
        conn.execute(
            "UPDATE symptom_logs SET created_at = '2026-12-01T12:00:00+00:00', entry_date = '2026-11-29'"
        )
        conn.commit()
    res_prev = client_prev.post("/api/demo/seed")
    assert res_prev.status_code == 200
    assert res_prev.json()["already_seeded"] is True


def test_social_preview_png_dimensions_format_and_version() -> None:
    import vetscribe

    assert vetscribe.__version__ == "0.1.1"
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "0.1.1"' in pyproject
    preview = REPO_ROOT / "docs" / "social-preview.png"
    assert preview.is_file(), "docs/social-preview.png must exist"
    with Image.open(preview) as im:
        assert im.format == "PNG"
        assert im.size == (1200, 630)
