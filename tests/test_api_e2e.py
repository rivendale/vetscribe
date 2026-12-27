"""End-to-end FastAPI tests with synthetic documents in tmp_path (zero PHI)."""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from vetscribe.app import create_app


def _sample_png() -> bytes:
    im = Image.new("RGB", (600, 200), color=(255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.text((20, 60), "DAILY LOG: back pain and ringing in ears", fill=(0, 0, 0))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_full_api_workflow_security_staleness_and_cleanup(tmp_path: Path) -> None:
    vault_dir = tmp_path / "va-vault"
    app = create_app(vault_dir=vault_dir, llm_url="http://127.0.0.1:1")
    client = TestClient(app, base_url="http://127.0.0.1")

    # Assert literal strict CSP directives (not compared against app constant)
    h = client.get("/api/health")
    assert h.status_code == 200
    csp = h.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert h.headers["x-content-type-options"] == "nosniff"
    assert h.headers["cache-control"] == "no-store"
    assert h.headers["referrer-policy"] == "no-referrer"
    assert h.headers["x-frame-options"] == "DENY"

    # Reject hostile Host header (DNS rebinding guard)
    assert client.get("/api/health", headers={"Host": "evil.example.com"}).status_code == 400

    # Reject cross-origin, Origin: null, alternate localhost port, and cross-site Sec-Fetch-Site
    for bad_headers in (
        {"Origin": "https://evil.example.com"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:9999"},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        assert client.post("/api/conditions", json={"name": "Plant", "rating_pct": 100}, headers=bad_headers).status_code == 403

    # Reject public LLM endpoint & DNS hostname
    assert client.post("/api/config", json={"base_url": "https://api.openai.com/v1"}).status_code == 400
    assert client.post("/api/config", json={"base_url": "http://my-llm.lan:11434/v1"}).status_code == 400

    # Reject encoded traversal & newline-suffixed IDs
    assert client.get("/api/documents/%2e%2e%2fetc").status_code in {400, 404}
    assert client.get("/api/documents/not-hex!").status_code == 400
    assert client.get("/api/documents/0123456789abcdef%0a").status_code == 400

    # Upload synthetic note using tesseract fallback
    up = client.post(
        "/api/documents",
        data={"title": "pain", "doc_type": "notes", "ocr_engine": "tesseract"},
        files={"file": ("note.png", _sample_png(), "image/png")},
    )
    assert up.status_code == 200
    doc = up.json()["document"]
    doc_id = doc["id"]
    page_id = doc["pages"][0]["id"]

    # Hand-edit saved draft (verified=False) and ensure OCR re-run protects it unless replace_verified=true
    client.patch(
        f"/api/pages/{page_id}",
        json={"verified_text": "My hand-edited draft note.", "verified": False},
    )
    kept_draft = client.post(f"/api/pages/{page_id}/ocr?engine=tesseract&replace_verified=false")
    assert kept_draft.status_code == 200
    assert kept_draft.json()["page"]["verified_text"] == "My hand-edited draft note."

    # Mark verified and test replace_verified=false vs replace_verified=true (clears verified badge)
    client.patch(
        f"/api/pages/{page_id}",
        json={"verified_text": "Constant ringing in ears (tinnitus).", "verified": True},
    )
    assert client.post(f"/api/pages/{page_id}/ocr?engine=vlm").status_code == 503
    kept = client.post(f"/api/pages/{page_id}/ocr?engine=tesseract&replace_verified=false")
    assert kept.status_code == 200
    assert kept.json()["page"]["verified"] is True
    assert kept.json()["page"]["verified_text"] == "Constant ringing in ears (tinnitus)."

    replaced = client.post(f"/api/pages/{page_id}/ocr?engine=tesseract&replace_verified=true")
    assert replaced.status_code == 200
    assert replaced.json()["page"]["verified"] is False
    assert replaced.json()["page"]["verified_text"] != "Constant ringing in ears (tinnitus)."

    # Restore verified tinnitus text for audit test
    client.patch(
        f"/api/pages/{page_id}",
        json={"verified_text": "Constant ringing in ears (tinnitus).", "verified": True},
    )

    # Download searchable PDF and verify temp export file is cleaned up immediately by BackgroundTask
    pdf_resp = client.get(f"/api/documents/{doc_id}/searchable.pdf")
    assert pdf_resp.status_code == 200 and pdf_resp.content.startswith(b"%PDF-")
    assert list((vault_dir / "exports").glob(f"{doc_id}_*.pdf")) == []

    # Upload second doc with common-word title to confirm audit purge matches doc_id only
    up2 = client.post(
        "/api/documents",
        data={"title": "Unverified Draft", "doc_type": "notes", "ocr_engine": "tesseract"},
        files={"file": ("draft.png", _sample_png(), "image/png")},
    )
    doc2_id = up2.json()["document"]["id"]
    page2_id = up2.json()["document"]["pages"][0]["id"]
    client.patch(
        f"/api/pages/{page2_id}",
        json={"verified_text": "Prostrating migraine attacks once a month requiring dark room rest.", "verified": False},
    )

    audit_resp = client.post("/api/audit/run", json={"use_llm": False, "verified_only": True})
    assert audit_resp.status_code == 200
    audit = audit_resp.json()["audit"]
    assert audit["stale"] is False
    dcs = {m["dc_code"] for m in audit["cfr_matches"]}
    assert "6260" in dcs and "8100" not in dcs

    # Adding a condition makes latest audit persistently stale (and marks packet exports outdated)
    client.post("/api/conditions", json={"name": "Left Knee", "dc_code": "5260", "rating_pct": 20, "extremity": "lower_left"})
    client.post("/api/conditions", json={"name": "Right Knee", "dc_code": "5260", "rating_pct": 20, "extremity": "lower_right"})
    calc = client.get("/api/rating/calculate")
    assert calc.json()["summary"]["bilateral_applied"] is True
    assert calc.json()["summary"]["final_rating"] == 40
    assert client.get("/api/audit/latest").json()["audit"]["stale"] is True

    # Export packet MD & PDF and verify stale warning + immediate temp file cleanup
    md_resp = client.get(f"/api/audit/{audit['id']}/packet.md")
    assert md_resp.status_code == 200 and "OUTDATED AUDIT" in md_resp.text and "38 CFR § 14.629" in md_resp.text
    pkt_resp = client.get(f"/api/audit/{audit['id']}/packet.pdf")
    assert pkt_resp.status_code == 200 and pkt_resp.content.startswith(b"%PDF-")
    assert list((vault_dir / "exports").glob(f"vso_packet_{audit['id']}*.pdf")) == []

    # Create a separate audit referencing only doc2 (doc1 is titled "pain" — must NOT purge doc2's audit!)
    client.patch(
        f"/api/pages/{page2_id}",
        json={"verified_text": "Migraine pain log once a month.", "verified": True},
    )
    # Plant a stale leftover packet using mkstemp naming for doc1's audit
    leftover_pkt = vault_dir / "exports" / f"vso_packet_{audit['id']}_ab12cd34.pdf"
    leftover_pkt.write_bytes(b"%PDF-leftover")

    # Deleting doc1 with a simulated unlink failure retains DB row so deletion is retryable
    with patch.object(Path, "unlink", side_effect=OSError("disk locked")):
        fail_del = client.delete(f"/api/documents/{doc_id}")
        assert fail_del.status_code == 500
    assert client.get(f"/api/documents/{doc_id}").status_code == 200

    # Normal delete succeeds, removes leftover mkstemp packet, and purges only doc1's audit
    del_resp = client.delete(f"/api/documents/{doc_id}")
    assert del_resp.status_code == 200
    assert del_resp.json()["purged_audits"] == 1
    assert not leftover_pkt.exists()
    assert client.get(f"/api/documents/{doc_id}").status_code == 404
    assert client.get(f"/api/audit/{audit['id']}/packet.md").status_code == 404
    assert not (vault_dir / "uploads" / doc_id).exists()

    # Whitespace title gets "Untitled" fallback; unrelated audit survives failed upload
    up3 = client.post(
        "/api/documents",
        data={"title": "   ", "doc_type": "notes", "ocr_engine": "tesseract"},
        files={"file": ("   .png", _sample_png(), "image/png")},
    )
    assert up3.status_code == 200
    assert up3.json()["document"]["title"] == "Untitled"
    doc3_id = up3.json()["document"]["id"]

    audit2 = client.post("/api/audit/run", json={"use_llm": False, "verified_only": True}).json()["audit"]
    assert client.delete(f"/api/documents/{doc3_id}").status_code == 200
    # doc3 was included in audit2 so audit2 is purged cleanly; now create doc2-only audit and test corrupt upload
    audit_d2 = client.post("/api/audit/run", json={"use_llm": False, "verified_only": True}).json()["audit"]
    bad_up = client.post(
        "/api/documents",
        data={"title": "pain", "doc_type": "notes", "ocr_engine": "tesseract"},
        files={"file": ("bad.png", b"not-an-image", "image/png")},
    )
    assert bad_up.status_code == 400
    assert client.get(f"/api/audit/{audit_d2['id']}/packet.md").status_code == 200

    # Malformed Origin fails closed with 403 (not 500)
    assert client.post("/api/conditions", json={"name": "X", "rating_pct": 10}, headers={"Origin": "http://["}).status_code == 403

    # Atomic save_audit refuses to save an audit referencing a deleted doc
    from vetscribe.vault import VaultStore
    vstore = VaultStore(vault_dir)
    assert vstore.save_audit({"document_ids": ["deadbeefdeadbeef"], "cfr_matches": []}) is None

    # [ILLEGIBLE: ...] marker is preserved in uncertain_spans after manual save
    p_ill = client.patch(
        f"/api/pages/{page2_id}",
        json={"verified_text": "Note [ILLEGIBLE: smudged ink] here.", "verified": False},
    )
    assert p_ill.status_code == 200
    assert "[ILLEGIBLE: smudged ink]" in p_ill.json()["page"]["uncertain_spans"]

    client.delete(f"/api/documents/{doc2_id}")
