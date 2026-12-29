"""FastAPI application for VetScribe (loopback-only, Host/Origin guarded, strict CSP)."""

from __future__ import annotations

import os
import re
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware

from vetscribe.cfr.part4_catalog import match_transcripts_to_cfr, serialize_catalog
from vetscribe.cfr.va_math import (
    VALID_EXTREMITIES,
    RatedCondition,
    calculate_combined_rating,
    validate_rating_pct,
)
from vetscribe.llm_client import LocalLlmClient, ocr_tesseract_fallback, scrub_surrogates, tesseract_available
from vetscribe.pdf_engine import (
    MAX_UPLOAD_BYTES,
    PageForPdf,
    build_searchable_pdf,
    build_vso_packet_markdown,
    build_vso_packet_pdf,
    ingest_document,
)
from vetscribe.planner import (
    VALID_APPT_STATUSES,
    VALID_CARE_TYPES,
    VALID_CLAIM_TYPES,
    build_appointment_ics,
    build_lay_statement_markdown,
    build_visit_sheet_markdown,
    compute_itf_status,
    evaluate_mission_act,
    parse_iso_date,
    parse_iso_datetime,
)
from vetscribe.security import (
    DEFAULT_LLM_URL,
    LocalOnlyViolationError,
    is_loopback_endpoint,
    safe_vault_path,
    validate_local_endpoint,
)
from vetscribe.vault import DemoSeedConflictError, VaultStore

STATIC_DIR = Path(__file__).parent / "static"
_ID_RE = re.compile(r"^[a-f0-9]{16}$")
_MAX_REQUEST_BYTES = MAX_UPLOAD_BYTES + 2 * 1024 * 1024  # 50 MB file + multipart envelope
_ALLOWED_HOSTS = ["127.0.0.1", "localhost", "::1", "[::1]"]
_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

STRICT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data: blob:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'self'"
)


def _check_id(value: str) -> str:
    if not _ID_RE.fullmatch(value or ""):
        raise HTTPException(status_code=400, detail="Invalid identifier format.")
    return value


def _cleanup_file(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _expected_origin(request) -> str:
    scheme = (request.url.scheme or "http").lower()
    host = (request.headers.get("host") or "").strip().lower()
    return f"{scheme}://{host}"


def _read_bounded_upload(file_obj, limit: int) -> bytes:
    """Read uploaded bytes in chunks and abort immediately if total exceeds limit."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = file_obj.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413, detail="File exceeds 50 MB safety limit.")
        chunks.append(chunk)
    return b"".join(chunks)


class LlmConfigUpdate(BaseModel):
    base_url: str
    vision_model: str = Field(default="qwen2.5vl:7b", max_length=120)
    reasoning_model: str = Field(default="qwen3:8b", max_length=120)


class PagePatch(BaseModel):
    verified_text: str = Field(max_length=100_000)
    verified: bool = True


class ConditionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    dc_code: str = Field(default="", max_length=16)
    rating_pct: int = Field(ge=0, le=100)
    extremity: str = Field(default="none")
    service_connected: bool = True


class AuditRunRequest(BaseModel):
    use_llm: bool = True
    verified_only: bool = False


class ClaimMetaUpdate(BaseModel):
    itf_filed_date: str | None = Field(default=None, max_length=32)
    preferred_clinic: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)


class AppointmentCreate(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    clinic: str = Field(default="", max_length=160)
    care_type: str = Field(default="primary")
    status: str = Field(default="not_booked")
    requested_date: str = Field(default="", max_length=16)
    scheduled_at: str = Field(default="", max_length=32)
    phone: str = Field(default="", max_length=40)
    notes: str = Field(default="", max_length=2000)


class AppointmentUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    clinic: str | None = Field(default=None, max_length=160)
    care_type: str | None = None
    status: str | None = None
    requested_date: str | None = Field(default=None, max_length=16)
    scheduled_at: str | None = Field(default=None, max_length=32)
    phone: str | None = Field(default=None, max_length=40)
    notes: str | None = Field(default=None, max_length=2000)


class SymptomLogCreate(BaseModel):
    entry_date: str = Field(min_length=10, max_length=16)
    condition_name: str = Field(min_length=1, max_length=120)
    severity: int = Field(ge=1, le=10)
    impact_tags: str = Field(default="", max_length=200)
    notes: str = Field(default="", max_length=2000)


class EvidenceCreate(BaseModel):
    condition_name: str = Field(min_length=1, max_length=120)
    dc_code: str = Field(default="", max_length=16)
    target_pct: int = Field(default=0, ge=0, le=100)
    claim_type: str = Field(default="direct")
    has_in_service_hook: bool = False
    has_current_diagnosis: bool = False
    has_objective_test: bool = False
    needs_nexus: bool = False
    has_nexus: bool = False
    has_lay_statement: bool = False
    notes: str = Field(default="", max_length=2000)


class EvidenceUpdate(BaseModel):
    condition_name: str | None = Field(default=None, min_length=1, max_length=120)
    dc_code: str | None = Field(default=None, max_length=16)
    target_pct: int | None = Field(default=None, ge=0, le=100)
    claim_type: str | None = None
    has_in_service_hook: bool | None = None
    has_current_diagnosis: bool | None = None
    has_objective_test: bool | None = None
    needs_nexus: bool | None = None
    has_nexus: bool | None = None
    has_lay_statement: bool | None = None
    notes: str | None = Field(default=None, max_length=2000)


def create_app(
    vault_dir: Path | None = None,
    llm_url: str | None = None,
    vision_model: str | None = None,
    reasoning_model: str | None = None,
) -> FastAPI:
    store = VaultStore(vault_dir)
    initial_url = validate_local_endpoint(llm_url or os.environ.get("VETSCRIBE_LLM_URL", DEFAULT_LLM_URL))
    runtime_cfg: dict[str, str] = {
        "base_url": initial_url,
        "vision_model": (vision_model or os.environ.get("VETSCRIBE_VISION_MODEL", "qwen2.5vl:7b")).strip(),
        "reasoning_model": (reasoning_model or os.environ.get("VETSCRIBE_REASONING_MODEL", "qwen3:8b")).strip(),
    }
    upload_sem = threading.Semaphore(2)

    def _client() -> LocalLlmClient:
        return LocalLlmClient(
            base_url=runtime_cfg["base_url"],
            vision_model=runtime_cfg["vision_model"],
            reasoning_model=runtime_cfg["reasoning_model"],
        )

    def _run_ocr(image_path: Path, engine_mode: str) -> tuple[str, list[str], str, str, bool]:
        fallback_note = ""
        if engine_mode == "tesseract":
            res = ocr_tesseract_fallback(image_path)
            return res.text, res.uncertain_spans, res.engine, res.notes, res.ok
        if engine_mode in {"auto", "vlm"}:
            client = _client()
            probe = client.probe()
            if probe.get("available"):
                try:
                    res = client.transcribe_image(image_path)
                    if res.ok or engine_mode == "vlm":
                        return res.text, res.uncertain_spans, res.engine, res.notes, res.ok
                    fallback_note = f"Vision LLM returned unusable output ({res.notes}); fell back to Tesseract. "
                except Exception as exc:
                    if engine_mode == "vlm":
                        raise HTTPException(status_code=502, detail=f"Local vision LLM failed: {scrub_surrogates(str(exc))[:180]}") from exc
                    fallback_note = f"Vision LLM failed ({scrub_surrogates(str(exc))[:120]}); fell back to Tesseract. "
            elif engine_mode == "vlm":
                raise HTTPException(
                    status_code=503,
                    detail=f"Local vision LLM unreachable at {runtime_cfg['base_url']} ({probe.get('error')}).",
                )
            else:
                fallback_note = f"Vision LLM offline ({probe.get('error') or 'unreachable'}); fell back to Tesseract. "
        res = ocr_tesseract_fallback(image_path)
        combined_notes = (fallback_note + (res.notes or "")).strip()
        return res.text, res.uncertain_spans, res.engine, combined_notes, res.ok

    def _safe_filename(name: str, fallback: str) -> str:
        base = re.sub(r"[^A-Za-z0-9._-]+", "_", name or "").strip("._")
        return base[:80] or fallback

    app = FastAPI(title="VetScribe Local", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=_ALLOWED_HOSTS)

    @app.middleware("http")
    async def security_and_csrf_middleware(request, call_next):
        # Reject cross-origin/alternate-port/DNS-rebinding CSRF mutations before multipart parsing.
        if request.method in _STATE_CHANGING_METHODS:
            sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if sec_fetch_site == "cross-site":
                return JSONResponse(status_code=403, content={"detail": "Cross-site state-changing requests are blocked."})
            origin = (request.headers.get("origin") or "").strip()
            if origin:
                try:
                    parsed_o = urlsplit(origin)
                except ValueError:
                    return JSONResponse(status_code=403, content={"detail": "Malformed Origin header."})
                o_norm = f"{parsed_o.scheme.lower()}://{parsed_o.netloc.lower()}" if parsed_o.scheme and parsed_o.netloc else ""
                if not o_norm or o_norm != _expected_origin(request):
                    return JSONResponse(status_code=403, content={"detail": "Cross-origin requests are blocked."})
            # Reject oversized uploads early when Content-Length is present.
            if request.url.path == "/api/documents":
                cl_raw = request.headers.get("content-length")
                if cl_raw is not None:
                    try:
                        if int(cl_raw) > _MAX_REQUEST_BYTES:
                            return JSONResponse(status_code=413, content={"detail": "Upload exceeds 50 MB safety limit."})
                    except ValueError:
                        return JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header."})

        resp = await call_next(request)
        resp.headers["Content-Security-Policy"] = STRICT_CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        probe = _client().probe()
        return {
            "ok": True,
            "vault_dir": str(store.vault_dir),
            "tesseract_available": tesseract_available(),
            "llm": probe,
            "llm_is_loopback": is_loopback_endpoint(runtime_cfg["base_url"]),
            "config": dict(runtime_cfg),
        }

    @app.get("/api/config")
    def get_config() -> dict[str, Any]:
        return {
            **runtime_cfg,
            "is_loopback": is_loopback_endpoint(runtime_cfg["base_url"]),
            "probe": _client().probe(),
        }

    @app.post("/api/config")
    def update_config(body: LlmConfigUpdate) -> dict[str, Any]:
        try:
            validated = validate_local_endpoint(body.base_url)
        except LocalOnlyViolationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        runtime_cfg["base_url"] = validated
        runtime_cfg["vision_model"] = body.vision_model.strip() or "qwen2.5vl:7b"
        runtime_cfg["reasoning_model"] = body.reasoning_model.strip() or "qwen3:8b"
        return {
            **runtime_cfg,
            "is_loopback": is_loopback_endpoint(validated),
            "probe": _client().probe(),
        }

    @app.get("/api/documents")
    def list_documents() -> dict[str, Any]:
        return {"documents": store.list_documents()}

    @app.post("/api/documents")
    def upload_document(
        file: UploadFile = File(...),
        title: str = Form(default=""),
        doc_type: str = Form(default="notes"),
        ocr_engine: str = Form(default="auto"),
    ) -> dict[str, Any]:
        if ocr_engine not in {"auto", "vlm", "tesseract"}:
            raise HTTPException(status_code=400, detail="Invalid ocr_engine.")
        if not upload_sem.acquire(blocking=False):
            raise HTTPException(status_code=429, detail="Another upload is currently processing; please wait a moment.")
        try:
            raw = _read_bounded_upload(file.file, MAX_UPLOAD_BYTES)
            orig_name = file.filename or "upload.png"
            doc = store.create_document(title=title, original_filename=orig_name, doc_type=doc_type)
            doc_dir = safe_vault_path(store.vault_dir, doc["id"], subdir="uploads")
            try:
                page_paths = ingest_document(raw, orig_name, doc_dir)
                for idx, p_path in enumerate(page_paths, start=1):
                    # Abort if document was deleted mid-ingest so we never recreate orphaned PHI.
                    if store.get_document(doc["id"]) is None:
                        store.remove_upload_dir(doc["id"])
                        raise HTTPException(status_code=409, detail="Document was deleted while uploading.")
                    rel = str(p_path.relative_to(store.vault_dir))
                    text, spans, eng, notes, _ok = _run_ocr(p_path, ocr_engine)
                    if store.get_document(doc["id"]) is None:
                        store.remove_upload_dir(doc["id"])
                        raise HTTPException(status_code=409, detail="Document was deleted while uploading.")
                    store.add_page(doc["id"], idx, rel, text, spans, eng, notes)
            except HTTPException:
                store.delete_document(doc["id"])
                store.remove_upload_dir(doc["id"])
                raise
            except ValueError as exc:
                store.delete_document(doc["id"])
                store.remove_upload_dir(doc["id"])
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except Exception as exc:
                store.delete_document(doc["id"])
                store.remove_upload_dir(doc["id"])
                raise HTTPException(status_code=400, detail=f"Could not process file: {scrub_surrogates(str(exc))[:160]}") from exc
            return {"document": store.get_document(doc["id"])}
        finally:
            upload_sem.release()

    @app.get("/api/documents/{doc_id}")
    def get_document(doc_id: str) -> dict[str, Any]:
        _check_id(doc_id)
        doc = store.get_document(doc_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found.")
        return {"document": doc}

    @app.delete("/api/documents/{doc_id}")
    def delete_document(doc_id: str) -> dict[str, Any]:
        _check_id(doc_id)
        res = store.delete_document(doc_id)
        if not res["deleted"]:
            if res.get("not_found"):
                raise HTTPException(status_code=404, detail="Document not found.")
            raise HTTPException(
                status_code=500,
                detail=f"Deletion incomplete (DB row retained for retry): {'; '.join(res.get('warnings') or [])}",
            )
        return {"id": doc_id, **res}

    @app.get("/api/pages/{page_id}/image")
    def get_page_image(page_id: str):
        _check_id(page_id)
        page = store.get_page(page_id)
        if not page:
            raise HTTPException(status_code=404, detail="Page not found.")
        img_path = safe_vault_path(store.vault_dir, page["image_relpath"])
        if not img_path.exists():
            raise HTTPException(status_code=404, detail="Page image missing.")
        return FileResponse(img_path, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.post("/api/pages/{page_id}/ocr")
    def rerun_page_ocr(
        page_id: str,
        engine: str = Query(default="auto"),
        replace_verified: bool = Query(default=False),
    ) -> dict[str, Any]:
        _check_id(page_id)
        if engine not in {"auto", "vlm", "tesseract"}:
            raise HTTPException(status_code=400, detail="Invalid OCR engine.")
        page = store.get_page(page_id)
        if not page:
            raise HTTPException(status_code=404, detail="Page not found.")
        img_path = safe_vault_path(store.vault_dir, page["image_relpath"])
        text, spans, eng, notes, ok = _run_ocr(img_path, engine)
        updated = store.update_page_ocr(
            page_id,
            text,
            spans,
            eng,
            notes,
            replace_verified=replace_verified,
            ocr_ok=ok,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="Page was deleted while running OCR.")
        return {"page": updated, "ocr_ok": ok}

    @app.patch("/api/pages/{page_id}")
    def patch_page(page_id: str, body: PagePatch) -> dict[str, Any]:
        _check_id(page_id)
        updated = store.update_page_verified(page_id, body.verified_text, body.verified)
        if not updated:
            raise HTTPException(status_code=404, detail="Page not found.")
        return {"page": updated}

    @app.get("/api/documents/{doc_id}/searchable.pdf")
    def export_searchable_pdf(doc_id: str, appendix: bool = Query(default=True)):
        _check_id(doc_id)
        doc = store.get_document(doc_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found.")
        pages = [
            PageForPdf(
                page_number=p["page_number"],
                image_path=safe_vault_path(store.vault_dir, p["image_relpath"]),
                text=p["verified_text"],
                verified=bool(p["verified"]),
                ocr_engine=p["ocr_engine"],
            )
            for p in doc["pages"]
        ]
        out_name = f"{_safe_filename(doc['title'], doc['id'])}_searchable.pdf"
        exports_dir = store.vault_dir / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f"{doc['id']}_", suffix=".pdf", dir=exports_dir)
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            build_searchable_pdf(doc["title"], pages, tmp_path, include_appendix=appendix)
        except Exception:
            _cleanup_file(tmp_path)
            raise
        return FileResponse(
            tmp_path,
            media_type="application/pdf",
            filename=out_name,
            headers={"Cache-Control": "no-store"},
            background=BackgroundTask(_cleanup_file, tmp_path),
        )

    @app.get("/api/conditions")
    def list_conditions() -> dict[str, Any]:
        return {"conditions": store.list_conditions()}

    @app.post("/api/conditions")
    def add_condition(body: ConditionCreate) -> dict[str, Any]:
        if body.extremity not in VALID_EXTREMITIES:
            raise HTTPException(status_code=400, detail=f"Invalid extremity {body.extremity!r}.")
        try:
            validate_rating_pct(body.rating_pct, require_multiple_of_ten=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        cond = store.add_condition(
            name=body.name,
            rating_pct=body.rating_pct,
            dc_code=body.dc_code,
            extremity=body.extremity,
            service_connected=body.service_connected,
        )
        return {"condition": cond}

    @app.delete("/api/conditions/{cond_id}")
    def delete_condition(cond_id: str) -> dict[str, Any]:
        _check_id(cond_id)
        if not store.delete_condition(cond_id):
            raise HTTPException(status_code=404, detail="Condition not found.")
        return {"deleted": True, "id": cond_id}

    @app.get("/api/rating/calculate")
    def get_rating_calculation() -> dict[str, Any]:
        raw_conds = store.list_conditions()
        typed = [
            RatedCondition(
                id=c["id"],
                name=c["name"],
                rating_pct=int(c["rating_pct"]),
                dc_code=c["dc_code"],
                extremity=c["extremity"],
                service_connected=bool(c["service_connected"]),
            )
            for c in raw_conds
        ]
        summary = calculate_combined_rating(typed)
        return {"conditions": raw_conds, "summary": asdict(summary)}

    @app.get("/api/cfr/catalog")
    def get_cfr_catalog() -> dict[str, Any]:
        return {"catalog": serialize_catalog()}

    @app.post("/api/audit/run")
    def run_audit(body: AuditRunRequest) -> dict[str, Any]:
        # Derive fingerprint from the exact snapshot used by this audit so mid-run edits mark it stale.
        all_pages = store.all_pages_for_audit()
        target_pages = [p for p in all_pages if p["verified"]] if body.verified_only else all_pages
        raw_conds = store.list_conditions()
        input_fp = store.compute_fingerprint_from_snapshot(
            target_pages, raw_conds, verified_only=body.verified_only
        )
        typed = [
            RatedCondition(
                id=c["id"],
                name=c["name"],
                rating_pct=int(c["rating_pct"]),
                dc_code=c["dc_code"],
                extremity=c["extremity"],
                service_connected=bool(c["service_connected"]),
            )
            for c in raw_conds
        ]
        summary = asdict(calculate_combined_rating(typed))
        cfr_matches = match_transcripts_to_cfr(target_pages)

        llm_synthesis: dict[str, Any] | None = None
        llm_status = "skipped"
        if body.use_llm:
            client = _client()
            probe = client.probe()
            if probe.get("available"):
                try:
                    llm_synthesis = client.synthesize_audit(target_pages, summary, cfr_matches)
                    if llm_synthesis is None:
                        llm_status = "unparseable_output"
                    elif llm_synthesis.get("truncated"):
                        llm_status = "ok_truncated"
                    else:
                        llm_status = "ok"
                except Exception as exc:
                    llm_status = f"error: {scrub_surrogates(str(exc))[:120]}"
            else:
                llm_status = "offline_deterministic_only"

        doc_ids_included = sorted({p["document_id"] for p in target_pages if p.get("document_id")})
        saved = store.save_audit(
            {
                "document_ids": doc_ids_included,
                "input_fingerprint": input_fp,
                "verified_page_count": sum(1 for p in all_pages if p["verified"]),
                "total_page_count": len(all_pages),
                "included_page_count": len(target_pages),
                "verified_only": body.verified_only,
                "rating_summary": summary,
                "cfr_matches": cfr_matches,
                "llm_status": llm_status,
                "llm_synthesis": llm_synthesis,
            }
        )
        if saved is None:
            raise HTTPException(
                status_code=409,
                detail="One or more source documents were deleted while the audit was running; please re-run.",
            )
        report = store.get_audit(saved["id"]) or saved
        return {"audit": report}

    @app.get("/api/audit/latest")
    def get_latest_audit() -> dict[str, Any]:
        return {"audit": store.get_latest_audit()}

    @app.get("/api/audit/{audit_id}/packet.md")
    def export_audit_markdown(audit_id: str):
        _check_id(audit_id)
        report = store.get_audit(audit_id)
        if not report:
            raise HTTPException(status_code=404, detail="Audit not found.")
        md = build_vso_packet_markdown(report)
        return PlainTextResponse(
            md,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="vetscribe-vso-packet-{audit_id[:8]}.md"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/audit/{audit_id}/packet.pdf")
    def export_audit_pdf(audit_id: str):
        _check_id(audit_id)
        report = store.get_audit(audit_id)
        if not report:
            raise HTTPException(status_code=404, detail="Audit not found.")
        exports_dir = store.vault_dir / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f"vso_packet_{audit_id}_", suffix=".pdf", dir=exports_dir)
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            build_vso_packet_pdf(report, tmp_path)
        except Exception:
            _cleanup_file(tmp_path)
            raise
        return FileResponse(
            tmp_path,
            media_type="application/pdf",
            filename=f"vetscribe-vso-packet-{audit_id[:8]}.pdf",
            headers={"Cache-Control": "no-store"},
            background=BackgroundTask(_cleanup_file, tmp_path),
        )

    # --- Claim & Appointments Planner API ---

    def _hydrate_appt(appt: dict[str, Any]) -> dict[str, Any]:
        out = dict(appt)
        out["mission_act"] = evaluate_mission_act(
            str(appt.get("care_type") or ""),
            str(appt.get("status") or ""),
            str(appt.get("requested_date") or ""),
            str(appt.get("scheduled_at") or ""),
        )
        return out

    def _validate_non_empty(val: str | None, field_name: str) -> None:
        if val is not None and not val.strip():
            raise HTTPException(status_code=400, detail=f"{field_name} cannot be blank.")

    def _validate_appt_fields(
        *,
        title: str | None = None,
        care_type: str | None = None,
        status: str | None = None,
        requested_date: str | None = None,
        scheduled_at: str | None = None,
    ) -> None:
        _validate_non_empty(title, "title")
        if care_type is not None and care_type not in VALID_CARE_TYPES:
            raise HTTPException(status_code=400, detail=f"Invalid care_type {care_type!r}.")
        if status is not None and status not in VALID_APPT_STATUSES:
            raise HTTPException(status_code=400, detail=f"Invalid status {status!r}.")
        try:
            if requested_date is not None:
                parse_iso_date(requested_date)
            if scheduled_at is not None:
                parse_iso_datetime(scheduled_at)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/planner/summary")
    def planner_summary() -> dict[str, Any]:
        meta = store.get_claim_meta()
        itf = compute_itf_status(meta.get("itf_filed_date", ""))
        appts = [_hydrate_appt(a) for a in store.list_appointments()]
        symptoms = store.list_symptom_logs()
        evidence = store.list_evidence_items()
        blue_button_docs = [d for d in store.list_documents() if d.get("doc_type") == "blue_button"]
        return {
            "meta": meta,
            "itf": itf,
            "appointments": appts,
            "symptom_logs": symptoms,
            "evidence_items": evidence,
            "blue_button_docs": blue_button_docs,
        }

    @app.put("/api/planner/meta")
    def planner_update_meta(body: ClaimMetaUpdate) -> dict[str, Any]:
        itf_status: dict[str, Any] | None = None
        normalized_itf = body.itf_filed_date
        if body.itf_filed_date is not None:
            try:
                parsed = parse_iso_date(body.itf_filed_date, allow_future=False)
                normalized_itf = parsed.isoformat() if parsed else ""
                # Compute status BEFORE writing so bad dates never persist.
                itf_status = compute_itf_status(normalized_itf)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        meta = store.update_claim_meta(
            itf_filed_date=normalized_itf,
            preferred_clinic=body.preferred_clinic,
            notes=body.notes,
        )
        return {"meta": meta, "itf": itf_status or compute_itf_status(meta.get("itf_filed_date", ""))}

    @app.post("/api/planner/appointments")
    def planner_add_appointment(body: AppointmentCreate) -> dict[str, Any]:
        _validate_appt_fields(
            title=body.title,
            care_type=body.care_type,
            status=body.status,
            requested_date=body.requested_date,
            scheduled_at=body.scheduled_at,
        )
        if body.status == "scheduled" and not body.scheduled_at.strip():
            raise HTTPException(status_code=400, detail="scheduled_at is required when status is 'scheduled'.")
        appt = store.add_appointment(
            title=body.title,
            clinic=body.clinic,
            care_type=body.care_type,
            status=body.status,
            requested_date=body.requested_date,
            scheduled_at=body.scheduled_at,
            phone=body.phone,
            notes=body.notes,
        )
        return {"appointment": _hydrate_appt(appt)}

    @app.patch("/api/planner/appointments/{appt_id}")
    def planner_update_appointment(appt_id: str, body: AppointmentUpdate) -> dict[str, Any]:
        _check_id(appt_id)
        existing = store.get_appointment(appt_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Appointment not found.")
        changes = body.model_dump(exclude_unset=True, exclude_none=True)
        _validate_appt_fields(
            title=changes.get("title"),
            care_type=changes.get("care_type"),
            status=changes.get("status"),
            requested_date=changes.get("requested_date"),
            scheduled_at=changes.get("scheduled_at"),
        )
        merged_status = changes.get("status", existing["status"])
        merged_sched = (changes.get("scheduled_at", existing["scheduled_at"]) or "").strip()
        if merged_status == "scheduled" and not merged_sched:
            raise HTTPException(status_code=400, detail="scheduled_at is required when status is 'scheduled'.")
        updated = store.update_appointment(appt_id, **changes)
        if not updated:
            raise HTTPException(status_code=404, detail="Appointment not found.")
        return {"appointment": _hydrate_appt(updated)}

    @app.delete("/api/planner/appointments/{appt_id}")
    def planner_delete_appointment(appt_id: str) -> dict[str, Any]:
        _check_id(appt_id)
        if not store.delete_appointment(appt_id):
            raise HTTPException(status_code=404, detail="Appointment not found.")
        return {"deleted": True, "id": appt_id}

    @app.get("/api/planner/appointments/{appt_id}/calendar.ics")
    def planner_appointment_ics(appt_id: str, include_notes: bool = Query(default=False)):
        _check_id(appt_id)
        appt = store.get_appointment(appt_id)
        if not appt:
            raise HTTPException(status_code=404, detail="Appointment not found.")
        try:
            ics = build_appointment_ics(appt, include_notes=include_notes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return PlainTextResponse(
            ics,
            media_type="text/calendar; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="va-appointment-{appt_id[:8]}.ics"',
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/planner/symptoms")
    def planner_add_symptom(body: SymptomLogCreate) -> dict[str, Any]:
        _validate_non_empty(body.condition_name, "condition_name")
        try:
            dt = parse_iso_date(body.entry_date, allow_future=False)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if dt is None:
            raise HTTPException(status_code=400, detail="entry_date is required (YYYY-MM-DD).")
        log = store.add_symptom_log(
            entry_date=dt.isoformat(),
            condition_name=body.condition_name,
            severity=body.severity,
            impact_tags=body.impact_tags,
            notes=body.notes,
        )
        return {"symptom_log": log}

    @app.delete("/api/planner/symptoms/{log_id}")
    def planner_delete_symptom(log_id: str) -> dict[str, Any]:
        _check_id(log_id)
        if not store.delete_symptom_log(log_id):
            raise HTTPException(status_code=404, detail="Symptom log entry not found.")
        return {"deleted": True, "id": log_id}

    @app.get("/api/planner/lay-statement.md")
    def planner_lay_statement(condition: str = Query(default="")):
        md = build_lay_statement_markdown(store.list_symptom_logs(), condition_filter=condition)
        return PlainTextResponse(
            md,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="vetscribe-21-4138-draft.md"',
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/planner/evidence")
    def planner_add_evidence(body: EvidenceCreate) -> dict[str, Any]:
        _validate_non_empty(body.condition_name, "condition_name")
        if body.claim_type not in VALID_CLAIM_TYPES:
            raise HTTPException(status_code=400, detail=f"Invalid claim_type {body.claim_type!r}.")
        try:
            validate_rating_pct(body.target_pct, require_multiple_of_ten=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        item = store.add_evidence_item(
            condition_name=body.condition_name,
            dc_code=body.dc_code,
            target_pct=body.target_pct,
            claim_type=body.claim_type,
            has_in_service_hook=body.has_in_service_hook,
            has_current_diagnosis=body.has_current_diagnosis,
            has_objective_test=body.has_objective_test,
            needs_nexus=body.needs_nexus,
            has_nexus=body.has_nexus,
            has_lay_statement=body.has_lay_statement,
            notes=body.notes,
        )
        return {"evidence_item": item}

    @app.patch("/api/planner/evidence/{item_id}")
    def planner_update_evidence(item_id: str, body: EvidenceUpdate) -> dict[str, Any]:
        _check_id(item_id)
        _validate_non_empty(body.condition_name, "condition_name")
        if body.claim_type is not None and body.claim_type not in VALID_CLAIM_TYPES:
            raise HTTPException(status_code=400, detail=f"Invalid claim_type {body.claim_type!r}.")
        if body.target_pct is not None:
            try:
                validate_rating_pct(body.target_pct, require_multiple_of_ten=True)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        updated = store.update_evidence_item(item_id, **body.model_dump(exclude_unset=True))
        if not updated:
            raise HTTPException(status_code=404, detail="Evidence item not found.")
        return {"evidence_item": updated}

    @app.delete("/api/planner/evidence/{item_id}")
    def planner_delete_evidence(item_id: str) -> dict[str, Any]:
        _check_id(item_id)
        if not store.delete_evidence_item(item_id):
            raise HTTPException(status_code=404, detail="Evidence item not found.")
        return {"deleted": True, "id": item_id}

    @app.get("/api/planner/visit-sheet.md")
    def planner_visit_sheet():
        md = build_visit_sheet_markdown(
            meta=store.get_claim_meta(),
            appointments=[_hydrate_appt(a) for a in store.list_appointments()],
            evidence_items=store.list_evidence_items(),
            symptom_logs=store.list_symptom_logs(),
            conditions=store.list_conditions(),
        )
        return PlainTextResponse(
            md,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="vetscribe-va-visit-sheet.md"',
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/demo/seed")
    def seed_demo_data() -> dict[str, Any]:
        try:
            return store.seed_demo_data()
        except DemoSeedConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.exception_handler(LocalOnlyViolationError)
    async def handle_local_violation(_req, exc: LocalOnlyViolationError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
    return app
