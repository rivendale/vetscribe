"""Unit & API tests for VA Claim & Appointments Planner (100% synthetic, zero PHI)."""

from __future__ import annotations

import io
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from vetscribe.app import create_app
from vetscribe.planner import (
    build_appointment_ics,
    build_lay_statement_markdown,
    build_visit_sheet_markdown,
    compute_itf_status,
    evaluate_mission_act,
    parse_iso_date,
    parse_iso_datetime,
)


def test_parse_dates_and_datetimes() -> None:
    assert parse_iso_date("") is None
    assert parse_iso_date("2026-12-27") == date(2026, 12, 27)
    for bad in ("12/27/2026", "2026-13-01", "9999-01-01", "0026-12-27"):
        with pytest.raises(ValueError):
            parse_iso_date(bad)
    with pytest.raises(ValueError):
        parse_iso_date("2026-12-28", allow_future=False, today=date(2026, 12, 27))

    assert parse_iso_datetime("") is None
    assert parse_iso_datetime("2027-01-15T09:30") is not None
    assert parse_iso_datetime("2027-01-15T09:30:00") is not None
    for bad_dt in ("2027-01-15 09:30", "2027-01-15T09:30Z", "9999-12-31T23:30"):
        with pytest.raises(ValueError):
            parse_iso_datetime(bad_dt)


def test_itf_status_buckets_and_leap_day() -> None:
    assert compute_itf_status("")["status"] == "not_filed"
    ok = compute_itf_status("2026-12-01", today=date(2026, 12, 27))
    assert ok["filed"] is True and ok["expires_date"] == "2027-12-01" and ok["status"] == "ok"

    warn = compute_itf_status("2026-02-01", today=date(2026, 12, 27))
    assert warn["status"] == "warning" and warn["days_remaining"] == 36

    urgent = compute_itf_status("2026-01-05", today=date(2026, 12, 27))
    assert urgent["status"] == "urgent" and urgent["days_remaining"] == 9

    exp = compute_itf_status("2025-12-01", today=date(2026, 12, 27))
    assert exp["status"] == "expired" and exp["days_remaining"] < 0

    leap = compute_itf_status("2024-02-29", today=date(2024, 3, 1))
    assert leap["expires_date"] == "2025-02-28"


def test_mission_act_thresholds_boundary() -> None:
    # Strict > threshold for BOTH requested and scheduled
    req_20 = evaluate_mission_act("primary", "requested", "2026-12-07", "", today=date(2026, 12, 27))
    assert req_20["threshold_days"] == 20 and req_20["days_waiting"] == 20 and req_20["eligible"] is False

    req_21 = evaluate_mission_act("primary", "requested", "2026-12-06", "", today=date(2026, 12, 27))
    assert req_21["days_waiting"] == 21 and req_21["eligible"] is True

    spec_28 = evaluate_mission_act("specialty", "requested", "2026-11-29", "", today=date(2026, 12, 27))
    assert spec_28["days_waiting"] == 28 and spec_28["eligible"] is False

    spec_29 = evaluate_mission_act("specialty", "requested", "2026-11-28", "", today=date(2026, 12, 27))
    assert spec_29["days_waiting"] == 29 and spec_29["eligible"] is True

    mh_sched = evaluate_mission_act("mental_health", "scheduled", "2026-12-01", "2026-12-22T10:00", today=date(2026, 12, 2))
    assert mh_sched["eligible"] is True and mh_sched["days_waiting"] == 21

    bad_order = evaluate_mission_act("primary", "scheduled", "2026-12-20", "2026-12-10T10:00", today=date(2026, 12, 27))
    assert bad_order["days_waiting"] is None and "Check dates" in bad_order["label"]

    cp = evaluate_mission_act("cp_exam", "requested", "2026-01-01", "", today=date(2026, 12, 27))
    assert cp["threshold_days"] is None and cp["eligible"] is False


def test_ics_export_escaping_folding_and_privacy_default() -> None:
    appt = {
        "id": "abcdef0123456789",
        "title": "PCMHI Mental Health, Intake; Follow\\up\x00\x0b",
        "clinic": "Example Clinic, Building A; Suite 200 — Very Long Address For Line Folding Verification",
        "care_type": "mental_health",
        "phone": "555-0100",
        "scheduled_at": "2027-01-10T09:15",
        "updated_at": "2026-12-27T14:00:00+00:00",
        "notes": "PRIVATE_SYMPTOM_DETAIL_SHOULD_NOT_LEAK",
    }
    with pytest.raises(ValueError):
        build_appointment_ics({**appt, "scheduled_at": ""})

    # Default export MUST omit title, care_type label ("Mental Health" / "PCMHI"), and notes
    ics_private = build_appointment_ics(appt, include_notes=False)
    assert "BEGIN:VCALENDAR\r\n" in ics_private
    assert "METHOD:PUBLISH" not in ics_private
    assert "SEQUENCE:" in ics_private
    assert "DTSTART:20270110T091500\r\n" in ics_private
    assert "DTEND:20270110T101500\r\n" in ics_private
    assert "SUMMARY:VA Appointment\r\n" in ics_private
    assert "Mental Health" not in ics_private
    assert "PCMHI" not in ics_private
    assert "PRIVATE_SYMPTOM_DETAIL_SHOULD_NOT_LEAK" not in ics_private
    assert "\x00" not in ics_private and "\x0b" not in ics_private
    assert "VALARM" in ics_private and "TRIGGER:-P1D" in ics_private and "TRIGGER:-PT30M" in ics_private
    ics_private_unfolded = ics_private.replace("\r\n ", "")
    assert "See local VetScribe vault for visit details." in ics_private_unfolded
    for line in ics_private.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75

    # Explicit opt-in includes escaped title, care_type, and notes without control chars
    ics_full = build_appointment_ics(appt, include_notes=True)
    ics_full_unfolded = ics_full.replace("\r\n ", "")
    assert "PCMHI Mental Health\\, Intake\\; Follow\\\\up" in ics_full_unfolded
    assert "Type: Mental Health" in ics_full_unfolded
    assert "PRIVATE_SYMPTOM_DETAIL_SHOULD_NOT_LEAK" in ics_full_unfolded
    assert "\x00" not in ics_full and "\x0b" not in ics_full


def test_markdown_exports_escaping_and_statuses() -> None:
    meta = {"itf_filed_date": "2025-11-01", "preferred_clinic": "Example Clinic", "notes": "Line1\nLine2"}
    appts = [
        {
            "title": "Primary Intake",
            "care_type": "primary",
            "status": "not_booked",
            "requested_date": "",
            "scheduled_at": "",
            "phone": "555-0100",
            "notes": "Ask for\nbaseline MRI",
        }
    ]
    evidence = [
        {
            "condition_name": "Back | Spine",
            "dc_code": "5242",
            "target_pct": 40,
            "claim_type": "increase",
            "has_in_service_hook": True,
            "has_current_diagnosis": False,
            "has_objective_test": False,
            "needs_nexus": False,
            "has_nexus": True,
            "has_lay_statement": True,
        }
    ]
    symptoms = [
        {
            "entry_date": "2026-12-20",
            "condition_name": "Sample Back",
            "severity": 7,
            "impact_tags": "limited bending",
            "notes": "Flare-up after sitting.",
            "created_at": "2026-12-20T12:00:00+00:00",
        },
        {
            "entry_date": "2026-12-22",
            "condition_name": "Sample Ears",
            "severity": 4,
            "impact_tags": "",
            "notes": "Constant ringing.",
            "created_at": "2026-12-22T12:00:00+00:00",
        },
    ]
    conds = [{"name": "Sample Back", "dc_code": "5242", "rating_pct": 0, "service_connected": True}]

    sheet = build_visit_sheet_markdown(meta, appts, evidence, symptoms, conds)
    assert "38 CFR § 14.629" in sheet
    assert "**EXPIRED**" in sheet
    assert "Line1 Line2" in sheet
    assert "Ask for baseline MRI" in sheet
    assert "Back \\| Spine (DC 5242)" in sheet
    assert "| READY |" in sheet
    assert "Copy-Paste My HealtheVet Secure Message Template" in sheet

    lay = build_lay_statement_markdown(symptoms, condition_filter="back")
    assert "VA Form 21-4138" in lay
    assert "personal log" in lay
    assert "Sample Back" in lay and "Sample Ears" not in lay
    assert "Avg **7.0/10**" in lay


def _tiny_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


def test_planner_api_crud_security_and_exports(tmp_path: Path) -> None:
    app = create_app(vault_dir=tmp_path / "vault", llm_url="http://127.0.0.1:1")
    client = TestClient(app, base_url="http://127.0.0.1")

    # Initial summary + strict CSP / no-store
    s0 = client.get("/api/planner/summary")
    assert s0.status_code == 200
    assert s0.headers["cache-control"] == "no-store"
    assert "script-src 'self'" in s0.headers["content-security-policy"]
    assert s0.json()["itf"]["status"] == "not_filed"

    # Cross-origin mutation blocked
    assert (
        client.put(
            "/api/planner/meta",
            json={"itf_filed_date": "2026-12-27"},
            headers={"Origin": "https://evil.example.com"},
        ).status_code
        == 403
    )

    # Invalid / out-of-range / future ITF dates rejected BEFORE saving
    for bad_itf in ("not-a-date", "9999-01-01", "0026-12-27", "2099-01-01"):
        assert client.put("/api/planner/meta", json={"itf_filed_date": bad_itf}).status_code == 400
    assert client.get("/api/planner/summary").json()["meta"]["itf_filed_date"] == ""

    m = client.put(
        "/api/planner/meta",
        json={"itf_filed_date": "2026-12-27", "preferred_clinic": "Test VA Clinic", "notes": "Note"},
    )
    assert m.status_code == 200 and m.json()["itf"]["filed"] is True

    # Invalid appointment enum/date/blank-title/ID rejected
    assert client.post("/api/planner/appointments", json={"title": "   "}).status_code == 400
    assert client.post("/api/planner/appointments", json={"title": "X", "care_type": "bogus"}).status_code == 400
    assert client.post("/api/planner/appointments", json={"title": "X", "requested_date": "2026-99-99"}).status_code == 400
    assert client.post("/api/planner/appointments", json={"title": "X", "status": "scheduled"}).status_code == 400
    assert client.delete("/api/planner/appointments/not-hex!").status_code == 400

    # Create unscheduled mental_health appointment -> .ics returns 400
    a_resp = client.post(
        "/api/planner/appointments",
        json={"title": "PCMHI Mental Health", "clinic": "Test VA Clinic", "care_type": "mental_health", "notes": "PRIVATE_NOTE_TEST"},
    )
    assert a_resp.status_code == 200
    appt_id = a_resp.json()["appointment"]["id"]
    assert client.get(f"/api/planner/appointments/{appt_id}/calendar.ics").status_code == 400
    # Cannot PATCH to scheduled without scheduled_at (nor bypass with explicit null status)
    assert client.patch(f"/api/planner/appointments/{appt_id}", json={"status": "scheduled"}).status_code == 400

    # Schedule appointment -> .ics returns privacy-safe text/calendar
    p_resp = client.patch(
        f"/api/planner/appointments/{appt_id}",
        json={"status": "scheduled", "requested_date": "2026-11-01", "scheduled_at": "2026-12-28T09:00"},
    )
    assert p_resp.status_code == 200
    assert p_resp.json()["appointment"]["mission_act"]["eligible"] is True
    # Explicit null status cannot clear scheduled_at on a scheduled row
    assert client.patch(f"/api/planner/appointments/{appt_id}", json={"status": None, "scheduled_at": ""}).status_code == 400
    ics_resp = client.get(f"/api/planner/appointments/{appt_id}/calendar.ics")
    assert ics_resp.status_code == 200
    assert "text/calendar" in ics_resp.headers["content-type"]
    assert "SUMMARY:VA Appointment\r\n" in ics_resp.text
    assert "Mental Health" not in ics_resp.text
    assert "PRIVATE_NOTE_TEST" not in ics_resp.text
    assert "no-store" in ics_resp.headers["cache-control"]

    # Evidence CRUD + validation
    assert client.post("/api/planner/evidence", json={"condition_name": "   "}).status_code == 400
    assert client.post("/api/planner/evidence", json={"condition_name": "X", "target_pct": 15}).status_code == 400
    assert client.post("/api/planner/evidence", json={"condition_name": "X", "claim_type": "bad"}).status_code == 400
    ev = client.post(
        "/api/planner/evidence",
        json={"condition_name": "Synthetic Spine", "dc_code": "5242", "target_pct": 40, "claim_type": "increase"},
    )
    assert ev.status_code == 200
    ev_id = ev.json()["evidence_item"]["id"]
    ev_p = client.patch(f"/api/planner/evidence/{ev_id}", json={"has_in_service_hook": True, "has_objective_test": True})
    assert ev_p.status_code == 200 and ev_p.json()["evidence_item"]["has_objective_test"] is True

    # Symptoms CRUD + validation (Pydantic ge=1/le=10 returns 422; future/blank returns 400)
    assert client.post(
        "/api/planner/symptoms",
        json={"entry_date": "2026-12-20", "condition_name": "X", "severity": 11},
    ).status_code == 422
    assert client.post(
        "/api/planner/symptoms",
        json={"entry_date": "2099-01-01", "condition_name": "X", "severity": 5},
    ).status_code == 400
    assert client.post(
        "/api/planner/symptoms",
        json={"entry_date": "2026-12-20", "condition_name": "   ", "severity": 5},
    ).status_code == 400
    sym = client.post(
        "/api/planner/symptoms",
        json={
            "entry_date": "2026-12-20",
            "condition_name": "Synthetic Spine",
            "severity": 6,
            "impact_tags": "sleep",
            "notes": "Stiff morning",
        },
    )
    assert sym.status_code == 200
    sym_id = sym.json()["symptom_log"]["id"]

    # Upload blue_button document type and verify it appears in planner summary
    up = client.post(
        "/api/documents",
        data={"title": "Synthetic Blue Button", "doc_type": "blue_button", "ocr_engine": "tesseract"},
        files={"file": ("bb.png", _tiny_png(), "image/png")},
    )
    assert up.status_code == 200
    assert up.json()["document"]["doc_type"] == "blue_button"
    summary = client.get("/api/planner/summary").json()
    assert len(summary["blue_button_docs"]) == 1

    # Seed one rated condition so visit sheet covers real list_conditions() row keys
    assert client.post("/api/conditions", json={"name": "Sample Back", "dc_code": "5242", "rating_pct": 10}).status_code == 200

    # Exports
    vs = client.get("/api/planner/visit-sheet.md")
    assert vs.status_code == 200 and "PCMHI Mental Health" in vs.text and "Synthetic Spine" in vs.text and "Sample Back" in vs.text
    ls = client.get("/api/planner/lay-statement.md?condition=spine")
    assert ls.status_code == 200 and "Stiff morning" in ls.text

    # Delete cleanup
    assert client.delete(f"/api/planner/symptoms/{sym_id}").status_code == 200
    assert client.delete(f"/api/planner/evidence/{ev_id}").status_code == 200
    assert client.delete(f"/api/planner/appointments/{appt_id}").status_code == 200
    assert client.delete(f"/api/planner/appointments/{appt_id}").status_code == 404
