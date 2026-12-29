"""SQLite local vault storage (owner-only directory, WAL, secure_delete, atomic BEGIN IMMEDIATE)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from vetscribe.llm_client import scrub_surrogates
from vetscribe.security import ensure_vault, safe_vault_path

_UNCERTAIN_RE = re.compile(r"\[(?:UNCERTAIN|ILLEGIBLE)(?::[^\]]*)?\]", re.IGNORECASE)


class DemoSeedConflictError(ValueError):
    """Raised when demo seeding is attempted against a populated vault."""


_DEMO_CONDITION_ID = hashlib.sha256(b"vetscribe:demo:condition:v1").hexdigest()[:16]
_DEMO_APPT_ID = hashlib.sha256(b"vetscribe:demo:appointment:v1").hexdigest()[:16]
_DEMO_SYMPTOM_ID = hashlib.sha256(b"vetscribe:demo:symptom:v1").hexdigest()[:16]
_DEMO_EVIDENCE_ID = hashlib.sha256(b"vetscribe:demo:evidence:v1").hexdigest()[:16]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class VaultStore:
    def __init__(self, vault_dir: Path | None = None) -> None:
        self.vault_dir = ensure_vault(vault_dir)
        self.db_path = safe_vault_path(self.vault_dir, "vetscribe.sqlite3", subdir="db")
        self._init_schema()
        self.sweep_stale_exports()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA secure_delete = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """Run an atomic write transaction under BEGIN IMMEDIATE so check-then-write cannot race."""
        conn = sqlite3.connect(self.db_path, timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA secure_delete = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    original_filename TEXT NOT NULL,
                    doc_type TEXT NOT NULL DEFAULT 'notes',
                    page_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pages (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    page_number INTEGER NOT NULL,
                    image_relpath TEXT NOT NULL,
                    raw_text TEXT NOT NULL DEFAULT '',
                    verified_text TEXT NOT NULL DEFAULT '',
                    uncertain_json TEXT NOT NULL DEFAULT '[]',
                    ocr_engine TEXT NOT NULL DEFAULT '',
                    ocr_notes TEXT NOT NULL DEFAULT '',
                    verified INTEGER NOT NULL DEFAULT 0,
                    verified_at TEXT,
                    manually_edited INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(document_id) REFERENCES documents(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS conditions (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    dc_code TEXT NOT NULL DEFAULT '',
                    rating_pct INTEGER NOT NULL DEFAULT 0,
                    extremity TEXT NOT NULL DEFAULT 'none',
                    service_connected INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audits (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    report_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS claim_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS appointments (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    clinic TEXT NOT NULL DEFAULT '',
                    care_type TEXT NOT NULL DEFAULT 'primary',
                    status TEXT NOT NULL DEFAULT 'not_booked',
                    requested_date TEXT NOT NULL DEFAULT '',
                    scheduled_at TEXT NOT NULL DEFAULT '',
                    phone TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS symptom_logs (
                    id TEXT PRIMARY KEY,
                    entry_date TEXT NOT NULL,
                    condition_name TEXT NOT NULL,
                    severity INTEGER NOT NULL,
                    impact_tags TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS evidence_items (
                    id TEXT PRIMARY KEY,
                    condition_name TEXT NOT NULL,
                    dc_code TEXT NOT NULL DEFAULT '',
                    target_pct INTEGER NOT NULL DEFAULT 0,
                    claim_type TEXT NOT NULL DEFAULT 'direct',
                    has_in_service_hook INTEGER NOT NULL DEFAULT 0,
                    has_current_diagnosis INTEGER NOT NULL DEFAULT 0,
                    has_objective_test INTEGER NOT NULL DEFAULT 0,
                    needs_nexus INTEGER NOT NULL DEFAULT 0,
                    has_nexus INTEGER NOT NULL DEFAULT 0,
                    has_lay_statement INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(pages)").fetchall()}
            if "manually_edited" not in cols:
                conn.execute("ALTER TABLE pages ADD COLUMN manually_edited INTEGER NOT NULL DEFAULT 0")

    def sweep_stale_exports(self) -> int:
        """Remove any temporary PDF exports left behind by crashes."""
        exports_dir = self.vault_dir / "exports"
        removed = 0
        if exports_dir.exists():
            for child in list(exports_dir.iterdir()):
                if child.is_file() and child.suffix.lower() == ".pdf":
                    try:
                        child.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
        return removed

    def remove_upload_dir(self, doc_id: str) -> list[str]:
        """Remove a document's upload directory even if the DB row was already deleted."""
        warnings: list[str] = []
        doc_dir = safe_vault_path(self.vault_dir, doc_id, subdir="uploads")
        if doc_dir.exists():
            for child in list(doc_dir.iterdir()):
                if child.is_file() or child.is_symlink():
                    try:
                        child.unlink(missing_ok=True)
                    except OSError as exc:
                        warnings.append(f"Could not remove {child.name}: {exc}")
            try:
                if doc_dir.exists():
                    doc_dir.rmdir()
            except OSError as exc:
                warnings.append(f"Could not remove upload folder: {exc}")
        return warnings

    def create_document(self, title: str, original_filename: str, doc_type: str = "notes") -> dict[str, Any]:
        doc_id = uuid.uuid4().hex[:16]
        now = _utc_now()
        raw_title = (title or "").strip()
        fallback_title = Path(original_filename).stem.strip() if original_filename else ""
        clean_title = (raw_title or fallback_title or "Untitled")[:120]
        clean_type = doc_type if doc_type in {"notes", "decision", "cp_exam", "buddy_statement", "medical", "blue_button"} else "notes"
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO documents (id, title, original_filename, doc_type, page_count, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                (doc_id, scrub_surrogates(clean_title), scrub_surrogates(original_filename)[:180], clean_type, now),
            )
        return self.get_document(doc_id)  # type: ignore[return-value]

    def add_page(
        self,
        document_id: str,
        page_number: int,
        image_relpath: str,
        raw_text: str,
        uncertain_spans: list[str],
        ocr_engine: str,
        ocr_notes: str = "",
    ) -> dict[str, Any]:
        page_id = uuid.uuid4().hex[:16]
        clean_text = scrub_surrogates(raw_text)
        clean_spans = [scrub_surrogates(str(s))[:200] for s in uncertain_spans[:100]]
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pages (id, document_id, page_number, image_relpath, raw_text, verified_text, uncertain_json, ocr_engine, ocr_notes, verified, manually_edited)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0)
                """,
                (
                    page_id,
                    document_id,
                    int(page_number),
                    image_relpath,
                    clean_text,
                    clean_text,
                    json.dumps(clean_spans),
                    scrub_surrogates(ocr_engine)[:80],
                    scrub_surrogates(ocr_notes)[:400],
                ),
            )
            conn.execute(
                "UPDATE documents SET page_count = (SELECT COUNT(*) FROM pages WHERE document_id = ?) WHERE id = ?",
                (document_id, document_id),
            )
        return self.get_page(page_id)  # type: ignore[return-value]

    def list_documents(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT d.*,
                       COALESCE((SELECT COUNT(*) FROM pages p WHERE p.document_id = d.id AND p.verified = 1), 0) AS verified_pages
                FROM documents d
                ORDER BY d.created_at DESC, d.rowid DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def get_document(self, doc_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
            if not row:
                return None
            pages = conn.execute(
                "SELECT * FROM pages WHERE document_id = ? ORDER BY page_number ASC",
                (doc_id,),
            ).fetchall()
        doc = dict(row)
        doc["pages"] = [self._hydrate_page(p) for p in pages]
        return doc

    def delete_document(self, doc_id: str) -> dict[str, Any]:
        """Atomically delete a document and all audits referencing doc_id under BEGIN IMMEDIATE."""
        doc = self.get_document(doc_id)
        if not doc:
            return {"deleted": False, "not_found": True, "purged_audits": 0, "warnings": []}

        warnings: list[str] = []
        # 1. Remove scan files on disk first so DB row remains retryable on IO errors.
        warnings.extend(self.remove_upload_dir(doc_id))

        # 2. Remove cached searchable PDF exports for this doc_id.
        exports_dir = self.vault_dir / "exports"
        if exports_dir.exists():
            for child in list(exports_dir.glob(f"{doc_id}_*")):
                if child.is_file():
                    try:
                        child.unlink(missing_ok=True)
                    except OSError as exc:
                        warnings.append(f"Could not remove export {child.name}: {exc}")

        if warnings:
            return {"deleted": False, "not_found": False, "purged_audits": 0, "warnings": warnings}

        # 3. Re-scan audits and delete matching audits + document in ONE BEGIN IMMEDIATE transaction.
        purged_audit_ids: list[str] = []
        with self._tx() as conn:
            exists = conn.execute("SELECT 1 FROM documents WHERE id = ?", (doc_id,)).fetchone()
            if not exists:
                return {"deleted": False, "not_found": True, "purged_audits": 0, "warnings": []}
            audit_rows = conn.execute("SELECT id, report_json FROM audits").fetchall()
            for arow in audit_rows:
                try:
                    parsed = json.loads(arow["report_json"])
                except json.JSONDecodeError:
                    continue
                doc_ids = parsed.get("document_ids")
                if isinstance(doc_ids, list) and doc_id in doc_ids:
                    purged_audit_ids.append(arow["id"])
            for aid in purged_audit_ids:
                conn.execute("DELETE FROM audits WHERE id = ?", (aid,))
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))

        # 4. Unlink matching packet PDFs (including mkstemp random suffixes) + WAL checkpoint.
        if exports_dir.exists():
            for aid in purged_audit_ids:
                for pkt in list(exports_dir.glob(f"vso_packet_{aid}*.pdf")):
                    if pkt.is_file():
                        try:
                            pkt.unlink(missing_ok=True)
                        except OSError as exc:
                            warnings.append(f"Could not remove audit packet {pkt.name}: {exc}")

        with self._connect() as conn:
            try:
                chk = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if chk is not None and chk[0] != 0:
                    warnings.append("WAL checkpoint reported busy; remnants will clear on next connection close.")
            except sqlite3.Error as exc:
                warnings.append(f"WAL checkpoint skipped: {exc}")

        return {"deleted": True, "not_found": False, "purged_audits": len(purged_audit_ids), "warnings": warnings}

    def _hydrate_page(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["verified"] = bool(d.get("verified"))
        d["manually_edited"] = bool(d.get("manually_edited")) or (
            (d.get("verified_text") or "").strip() != (d.get("raw_text") or "").strip()
        )
        try:
            d["uncertain_spans"] = json.loads(d.pop("uncertain_json", "[]"))
        except json.JSONDecodeError:
            d["uncertain_spans"] = []
        return d

    def get_page(self, page_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()
        return self._hydrate_page(row) if row else None

    def update_page_ocr(
        self,
        page_id: str,
        raw_text: str,
        uncertain_spans: list[str],
        ocr_engine: str,
        ocr_notes: str = "",
        *,
        replace_verified: bool = False,
        ocr_ok: bool = True,
    ) -> dict[str, Any] | None:
        """Atomically update OCR output without destroying verified or hand-edited transcripts."""
        clean_raw = scrub_surrogates(raw_text)
        clean_notes = scrub_surrogates(ocr_notes)
        clean_engine = scrub_surrogates(ocr_engine)[:80]
        clean_spans = [scrub_surrogates(str(s))[:200] for s in uncertain_spans[:100]]

        with self._tx() as conn:
            row = conn.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()
            if not row:
                return None
            current = self._hydrate_page(row)

            if not ocr_ok or (not clean_raw.strip() and (current.get("verified_text") or "").strip()):
                reason = clean_notes if not ocr_ok else "OCR returned empty text; existing transcript preserved."
                conn.execute(
                    "UPDATE pages SET ocr_notes = ? WHERE id = ?",
                    (f"OCR re-run failed ({clean_engine}): {reason}"[:400], page_id),
                )
            elif (bool(current["verified"]) or bool(current.get("manually_edited"))) and not replace_verified:
                suffix = f" ({clean_notes[:180]})" if clean_notes else ""
                note_out = f"Re-ran OCR ({clean_engine}); kept existing verified/edited transcript intact.{suffix}"
                conn.execute(
                    "UPDATE pages SET raw_text = ?, ocr_notes = ? WHERE id = ?",
                    (clean_raw, note_out[:400], page_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE pages
                    SET raw_text = ?, verified_text = ?, uncertain_json = ?, ocr_engine = ?, ocr_notes = ?, verified = 0, verified_at = NULL, manually_edited = 0
                    WHERE id = ?
                    """,
                    (
                        clean_raw,
                        clean_raw,
                        json.dumps(clean_spans),
                        clean_engine,
                        clean_notes[:400],
                        page_id,
                    ),
                )
            updated = conn.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()
            return self._hydrate_page(updated) if updated else None

    def update_page_verified(
        self,
        page_id: str,
        verified_text: str,
        verified: bool,
    ) -> dict[str, Any] | None:
        clean_text = scrub_surrogates(verified_text)
        recomputed_spans = _UNCERTAIN_RE.findall(clean_text)[:100]
        now = _utc_now() if verified else None
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE pages SET verified_text = ?, uncertain_json = ?, verified = ?, verified_at = ?, manually_edited = 1 WHERE id = ?",
                (clean_text, json.dumps(recomputed_spans), 1 if verified else 0, now, page_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()
            return self._hydrate_page(row) if row else None

    def all_pages_for_audit(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT d.id AS document_id, d.title AS doc_title, d.doc_type,
                       p.id AS page_id, p.page_number, p.verified_text, p.verified
                FROM pages p
                JOIN documents d ON d.id = p.document_id
                ORDER BY d.created_at ASC, p.page_number ASC
                """
            ).fetchall()
        return [
            {
                "document_id": r["document_id"],
                "doc_title": r["doc_title"],
                "doc_type": r["doc_type"],
                "page_id": r["page_id"],
                "page_number": r["page_number"],
                "text": r["verified_text"],
                "verified": bool(r["verified"]),
            }
            for r in rows
        ]

    @staticmethod
    def compute_fingerprint_from_snapshot(
        pages: list[dict[str, Any]],
        conds: list[dict[str, Any]],
        *,
        verified_only: bool = False,
    ) -> str:
        """Compute deterministic SHA-256 directly from the exact snapshot used by an audit."""
        payload = {
            "verified_only": bool(verified_only),
            "pages": [
                {
                    "doc": p["document_id"],
                    "page": p["page_id"],
                    "v": bool(p["verified"]),
                    "text_sha": hashlib.sha256((p["text"] or "").encode("utf-8", errors="replace")).hexdigest(),
                }
                for p in pages
            ],
            "conditions": [
                {
                    "id": c["id"],
                    "name": c["name"],
                    "dc": c["dc_code"],
                    "pct": c["rating_pct"],
                    "ext": c["extremity"],
                    "sc": bool(c["service_connected"]),
                }
                for c in conds
            ],
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def compute_fingerprint(self, *, verified_only: bool = False) -> str:
        pages = self.all_pages_for_audit()
        if verified_only:
            pages = [p for p in pages if p["verified"]]
        conds = self.list_conditions()
        return self.compute_fingerprint_from_snapshot(pages, conds, verified_only=verified_only)

    def list_conditions(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM conditions ORDER BY rating_pct DESC, created_at ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["service_connected"] = bool(d["service_connected"])
            out.append(d)
        return out

    def add_condition(
        self,
        name: str,
        rating_pct: int,
        dc_code: str = "",
        extremity: str = "none",
        service_connected: bool = True,
    ) -> dict[str, Any]:
        cid = uuid.uuid4().hex[:16]
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO conditions (id, name, dc_code, rating_pct, extremity, service_connected, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    cid,
                    scrub_surrogates(name).strip()[:120],
                    scrub_surrogates(dc_code).strip()[:16],
                    int(rating_pct),
                    extremity,
                    1 if service_connected else 0,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM conditions WHERE id = ?", (cid,)).fetchone()
        d = dict(row)
        d["service_connected"] = bool(d["service_connected"])
        return d

    def delete_condition(self, cond_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM conditions WHERE id = ?", (cond_id,))
            deleted = cur.rowcount > 0
            conn.commit()
            if deleted:
                try:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass
            return deleted

    def save_audit(self, report: dict[str, Any]) -> dict[str, Any] | None:
        """Atomically verify all referenced documents exist and insert audit under BEGIN IMMEDIATE."""
        audit_id = uuid.uuid4().hex[:16]
        now = _utc_now()
        doc_ids = list(report.get("document_ids") or [])
        full = {"id": audit_id, "created_at": now, **report}
        with self._tx() as conn:
            if doc_ids:
                unique_ids = list(set(doc_ids))
                placeholders = ",".join("?" for _ in unique_ids)
                found = conn.execute(
                    f"SELECT COUNT(*) FROM documents WHERE id IN ({placeholders})",
                    unique_ids,
                ).fetchone()[0]
                if found != len(unique_ids):
                    return None
            conn.execute(
                "INSERT INTO audits (id, created_at, report_json) VALUES (?, ?, ?)",
                (audit_id, now, json.dumps(full)),
            )
        return full

    def _with_staleness(self, report: dict[str, Any] | None) -> dict[str, Any] | None:
        if report is None:
            return None
        fp = report.get("input_fingerprint")
        verified_only = bool(report.get("verified_only", False))
        current_fp = self.compute_fingerprint(verified_only=verified_only)
        out = dict(report)
        out["stale"] = (fp is None) or (fp != current_fp)
        return out

    def get_audit(self, audit_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT report_json FROM audits WHERE id = ?", (audit_id,)).fetchone()
        return self._with_staleness(json.loads(row["report_json"])) if row else None

    def get_latest_audit(self) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT report_json FROM audits ORDER BY created_at DESC, rowid DESC LIMIT 1").fetchone()
        return self._with_staleness(json.loads(row["report_json"])) if row else None

    # --- Claim & Appointments Planner ---

    def _checkpoint_after_delete(self, conn: sqlite3.Connection) -> None:
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass

    def get_claim_meta(self) -> dict[str, str]:
        defaults = {"itf_filed_date": "", "preferred_clinic": "", "notes": ""}
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM claim_meta").fetchall()
        for r in rows:
            if r["key"] in defaults:
                defaults[r["key"]] = str(r["value"])
        return defaults

    def update_claim_meta(
        self,
        *,
        itf_filed_date: str | None = None,
        preferred_clinic: str | None = None,
        notes: str | None = None,
    ) -> dict[str, str]:
        now = _utc_now()
        updates: list[tuple[str, str]] = []
        if itf_filed_date is not None:
            updates.append(("itf_filed_date", scrub_surrogates(itf_filed_date).strip()[:32]))
        if preferred_clinic is not None:
            updates.append(("preferred_clinic", scrub_surrogates(preferred_clinic).strip()[:200]))
        if notes is not None:
            updates.append(("notes", scrub_surrogates(notes).strip()[:2000]))
        if updates:
            with self._tx() as conn:
                for key, val in updates:
                    conn.execute(
                        """
                        INSERT INTO claim_meta (key, value, updated_at) VALUES (?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                        """,
                        (key, val, now),
                    )
        return self.get_claim_meta()

    def list_appointments(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM appointments
                ORDER BY
                    CASE status
                        WHEN 'scheduled' THEN 0
                        WHEN 'requested' THEN 1
                        WHEN 'not_booked' THEN 2
                        WHEN 'completed' THEN 3
                        ELSE 4
                    END,
                    CASE WHEN scheduled_at = '' THEN 1 ELSE 0 END,
                    scheduled_at ASC,
                    created_at ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def get_appointment(self, appt_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM appointments WHERE id = ?", (appt_id,)).fetchone()
        return dict(row) if row else None

    def add_appointment(
        self,
        *,
        title: str,
        clinic: str = "",
        care_type: str = "primary",
        status: str = "not_booked",
        requested_date: str = "",
        scheduled_at: str = "",
        phone: str = "",
        notes: str = "",
    ) -> dict[str, Any]:
        appt_id = uuid.uuid4().hex[:16]
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO appointments (id, title, clinic, care_type, status, requested_date, scheduled_at, phone, notes, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    appt_id,
                    scrub_surrogates(title).strip()[:160],
                    scrub_surrogates(clinic).strip()[:160],
                    care_type,
                    status,
                    scrub_surrogates(requested_date).strip()[:16],
                    scrub_surrogates(scheduled_at).strip()[:32],
                    scrub_surrogates(phone).strip()[:40],
                    scrub_surrogates(notes).strip()[:2000],
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM appointments WHERE id = ?", (appt_id,)).fetchone()
        return dict(row)

    def update_appointment(self, appt_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {"title", "clinic", "care_type", "status", "requested_date", "scheduled_at", "phone", "notes"}
        caps = {
            "title": 160,
            "clinic": 160,
            "care_type": 32,
            "status": 32,
            "requested_date": 16,
            "scheduled_at": 32,
            "phone": 40,
            "notes": 2000,
        }
        sets: list[str] = []
        vals: list[Any] = []
        for k, v in fields.items():
            if k in allowed and v is not None:
                sets.append(f"{k} = ?")
                vals.append(scrub_surrogates(str(v)).strip()[: caps[k]])
        with self._tx() as conn:
            exists = conn.execute("SELECT 1 FROM appointments WHERE id = ?", (appt_id,)).fetchone()
            if not exists:
                return None
            if sets:
                sets.append("updated_at = ?")
                vals.append(_utc_now())
                vals.append(appt_id)
                conn.execute(f"UPDATE appointments SET {', '.join(sets)} WHERE id = ?", vals)
            row = conn.execute("SELECT * FROM appointments WHERE id = ?", (appt_id,)).fetchone()
        return dict(row) if row else None

    def delete_appointment(self, appt_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM appointments WHERE id = ?", (appt_id,))
            deleted = cur.rowcount > 0
            conn.commit()
            if deleted:
                self._checkpoint_after_delete(conn)
            return deleted

    def list_symptom_logs(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM symptom_logs ORDER BY entry_date DESC, created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def add_symptom_log(
        self,
        *,
        entry_date: str,
        condition_name: str,
        severity: int,
        impact_tags: str = "",
        notes: str = "",
    ) -> dict[str, Any]:
        log_id = uuid.uuid4().hex[:16]
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO symptom_logs (id, entry_date, condition_name, severity, impact_tags, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    log_id,
                    scrub_surrogates(entry_date).strip()[:16],
                    scrub_surrogates(condition_name).strip()[:120],
                    int(severity),
                    scrub_surrogates(impact_tags).strip()[:200],
                    scrub_surrogates(notes).strip()[:2000],
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM symptom_logs WHERE id = ?", (log_id,)).fetchone()
        return dict(row)

    def delete_symptom_log(self, log_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM symptom_logs WHERE id = ?", (log_id,))
            deleted = cur.rowcount > 0
            conn.commit()
            if deleted:
                self._checkpoint_after_delete(conn)
            return deleted

    @staticmethod
    def _hydrate_evidence(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        for key in (
            "has_in_service_hook",
            "has_current_diagnosis",
            "has_objective_test",
            "needs_nexus",
            "has_nexus",
            "has_lay_statement",
        ):
            d[key] = bool(d.get(key))
        return d

    def list_evidence_items(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM evidence_items ORDER BY target_pct DESC, created_at ASC"
            ).fetchall()
        return [self._hydrate_evidence(r) for r in rows]

    def add_evidence_item(
        self,
        *,
        condition_name: str,
        dc_code: str = "",
        target_pct: int = 0,
        claim_type: str = "direct",
        has_in_service_hook: bool = False,
        has_current_diagnosis: bool = False,
        has_objective_test: bool = False,
        needs_nexus: bool = False,
        has_nexus: bool = False,
        has_lay_statement: bool = False,
        notes: str = "",
    ) -> dict[str, Any]:
        item_id = uuid.uuid4().hex[:16]
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO evidence_items (
                    id, condition_name, dc_code, target_pct, claim_type,
                    has_in_service_hook, has_current_diagnosis, has_objective_test,
                    needs_nexus, has_nexus, has_lay_statement, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    scrub_surrogates(condition_name).strip()[:120],
                    scrub_surrogates(dc_code).strip()[:16],
                    int(target_pct),
                    claim_type,
                    1 if has_in_service_hook else 0,
                    1 if has_current_diagnosis else 0,
                    1 if has_objective_test else 0,
                    1 if needs_nexus else 0,
                    1 if has_nexus else 0,
                    1 if has_lay_statement else 0,
                    scrub_surrogates(notes).strip()[:2000],
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM evidence_items WHERE id = ?", (item_id,)).fetchone()
        return self._hydrate_evidence(row)

    def update_evidence_item(self, item_id: str, **fields: Any) -> dict[str, Any] | None:
        bool_cols = {
            "has_in_service_hook",
            "has_current_diagnosis",
            "has_objective_test",
            "needs_nexus",
            "has_nexus",
            "has_lay_statement",
        }
        str_caps = {"condition_name": 120, "dc_code": 16, "claim_type": 24, "notes": 2000}
        sets: list[str] = []
        vals: list[Any] = []
        for k, v in fields.items():
            if v is None:
                continue
            if k in bool_cols:
                sets.append(f"{k} = ?")
                vals.append(1 if v else 0)
            elif k == "target_pct":
                sets.append("target_pct = ?")
                vals.append(int(v))
            elif k in str_caps:
                sets.append(f"{k} = ?")
                vals.append(scrub_surrogates(str(v)).strip()[: str_caps[k]])
        with self._tx() as conn:
            exists = conn.execute("SELECT 1 FROM evidence_items WHERE id = ?", (item_id,)).fetchone()
            if not exists:
                return None
            if sets:
                sets.append("updated_at = ?")
                vals.append(_utc_now())
                vals.append(item_id)
                conn.execute(f"UPDATE evidence_items SET {', '.join(sets)} WHERE id = ?", vals)
            row = conn.execute("SELECT * FROM evidence_items WHERE id = ?", (item_id,)).fetchone()
        return self._hydrate_evidence(row) if row else None

    def delete_evidence_item(self, item_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM evidence_items WHERE id = ?", (item_id,))
            deleted = cur.rowcount > 0
            conn.commit()
            if deleted:
                self._checkpoint_after_delete(conn)
            return deleted

    def seed_demo_data(self) -> dict[str, Any]:
        """Idempotently insert strictly synthetic [SAMPLE] demo records into an empty (or unmodified sample-only) vault.

        Refuses with DemoSeedConflictError (-> HTTP 409) when any non-sample record, nonempty claim_meta,
        or modified sample row exists in the vault. Uses strictly deterministic IDs (no prefix matching).
        """
        now = _utc_now()
        today = datetime.fromisoformat(now).date()
        created = {
            "conditions": 0,
            "appointments": 0,
            "symptom_logs": 0,
            "evidence_items": 0,
        }

        demo_cond = (
            "[SAMPLE] Left Knee Patellofemoral Strain",
            "5260",
            10,
            "lower_left",
            1,
        )
        demo_appt = (
            "[SAMPLE] Primary Care Follow-Up",
            "[SAMPLE] Example VA Outpatient Clinic",
            "primary",
            "scheduled",
            "555-0100",
            "[SAMPLE] Fictional demo appointment — review symptom diary and range-of-motion notes.",
        )
        demo_sym = (
            "[SAMPLE] Left Knee Patellofemoral Strain",
            6,
            "stairs, prolonged standing",
            "[SAMPLE] Fictional flare-up entry for demo purposes (stiffness after climbing stairs).",
        )
        demo_ev = (
            "[SAMPLE] Left Knee Patellofemoral Strain",
            "5260",
            20,
            "increase",
            1,
            1,
            0,
            0,
            0,
            1,
            "[SAMPLE] Fictional checklist item — demonstrates missing objective imaging flag.",
        )

        with self._tx() as conn:
            non_demo_docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            non_demo_meta = conn.execute(
                "SELECT COUNT(*) FROM claim_meta WHERE TRIM(COALESCE(value, '')) != ''"
            ).fetchone()[0]
            non_demo_audits = conn.execute("SELECT COUNT(*) FROM audits").fetchone()[0]
            non_demo_conds = conn.execute(
                "SELECT COUNT(*) FROM conditions WHERE id IS NOT ?", (_DEMO_CONDITION_ID,)
            ).fetchone()[0]
            non_demo_appts = conn.execute(
                "SELECT COUNT(*) FROM appointments WHERE id IS NOT ?", (_DEMO_APPT_ID,)
            ).fetchone()[0]
            non_demo_syms = conn.execute(
                "SELECT COUNT(*) FROM symptom_logs WHERE id IS NOT ?", (_DEMO_SYMPTOM_ID,)
            ).fetchone()[0]
            non_demo_ev = conn.execute(
                "SELECT COUNT(*) FROM evidence_items WHERE id IS NOT ?", (_DEMO_EVIDENCE_ID,)
            ).fetchone()[0]

            existing_cond = conn.execute(
                "SELECT name, dc_code, rating_pct, extremity, service_connected FROM conditions WHERE id = ?",
                (_DEMO_CONDITION_ID,),
            ).fetchone()
            existing_appt = conn.execute(
                """
                SELECT title, clinic, care_type, status, requested_date, scheduled_at, phone, notes, created_at, updated_at
                FROM appointments WHERE id = ?
                """,
                (_DEMO_APPT_ID,),
            ).fetchone()
            existing_sym = conn.execute(
                "SELECT entry_date, condition_name, severity, impact_tags, notes, created_at FROM symptom_logs WHERE id = ?",
                (_DEMO_SYMPTOM_ID,),
            ).fetchone()
            existing_ev = conn.execute(
                """
                SELECT condition_name, dc_code, target_pct, claim_type,
                       has_in_service_hook, has_current_diagnosis, has_objective_test,
                       needs_nexus, has_nexus, has_lay_statement, notes, created_at, updated_at
                FROM evidence_items WHERE id = ?
                """,
                (_DEMO_EVIDENCE_ID,),
            ).fetchone()

            def _appt_matches(row: sqlite3.Row) -> bool:
                try:
                    seeded_day = date.fromisoformat(str(row["created_at"])[:10])
                except ValueError:
                    return False
                return (
                    (row["title"], row["clinic"], row["care_type"], row["status"], row["phone"], row["notes"]) == demo_appt
                    and row["requested_date"] == (seeded_day - timedelta(days=10)).isoformat()
                    and row["scheduled_at"] == (seeded_day + timedelta(days=7)).strftime("%Y-%m-%dT09:30")
                    and row["updated_at"] == row["created_at"]
                )

            def _sym_matches(row: sqlite3.Row) -> bool:
                try:
                    seeded_day = date.fromisoformat(str(row["created_at"])[:10])
                except ValueError:
                    return False
                return (
                    (row["condition_name"], row["severity"], row["impact_tags"], row["notes"]) == demo_sym
                    and row["entry_date"] == (seeded_day - timedelta(days=2)).isoformat()
                )

            def _ev_matches(row: sqlite3.Row) -> bool:
                return tuple(row[:-2]) == demo_ev and row["updated_at"] == row["created_at"]

            modified_demo = (
                (existing_cond is not None and tuple(existing_cond) != demo_cond)
                or (existing_appt is not None and not _appt_matches(existing_appt))
                or (existing_sym is not None and not _sym_matches(existing_sym))
                or (existing_ev is not None and not _ev_matches(existing_ev))
            )

            if (
                non_demo_docs
                or non_demo_meta
                or non_demo_audits
                or non_demo_conds
                or non_demo_appts
                or non_demo_syms
                or non_demo_ev
                or modified_demo
            ):
                raise DemoSeedConflictError(
                    "Sample data can only be loaded into an empty vault (or one containing only unmodified sample records). "
                    "Existing records and rating calculations were left untouched."
                )

            if existing_cond is None:
                conn.execute(
                    "INSERT INTO conditions (id, name, dc_code, rating_pct, extremity, service_connected, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (_DEMO_CONDITION_ID, *demo_cond, now),
                )
                created["conditions"] = 1

            if existing_appt is None:
                conn.execute(
                    """
                    INSERT INTO appointments (id, title, clinic, care_type, status, requested_date, scheduled_at, phone, notes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        _DEMO_APPT_ID,
                        demo_appt[0],
                        demo_appt[1],
                        demo_appt[2],
                        demo_appt[3],
                        (today - timedelta(days=10)).isoformat(),
                        (today + timedelta(days=7)).strftime("%Y-%m-%dT09:30"),
                        demo_appt[4],
                        demo_appt[5],
                        now,
                        now,
                    ),
                )
                created["appointments"] = 1

            if existing_sym is None:
                conn.execute(
                    """
                    INSERT INTO symptom_logs (id, entry_date, condition_name, severity, impact_tags, notes, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        _DEMO_SYMPTOM_ID,
                        (today - timedelta(days=2)).isoformat(),
                        *demo_sym,
                        now,
                    ),
                )
                created["symptom_logs"] = 1

            if existing_ev is None:
                conn.execute(
                    """
                    INSERT INTO evidence_items (
                        id, condition_name, dc_code, target_pct, claim_type,
                        has_in_service_hook, has_current_diagnosis, has_objective_test,
                        needs_nexus, has_nexus, has_lay_statement, notes, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (_DEMO_EVIDENCE_ID, *demo_ev, now, now),
                )
                created["evidence_items"] = 1

        created_count = sum(created.values())
        return {
            "seeded": True,
            "already_seeded": created_count == 0,
            "created": created,
            "created_count": created_count,
        }
