"""Dual-layer searchable PDF delegation (via localscribe) + VA VSO packet generator."""

from __future__ import annotations

import re
import textwrap
from pathlib import Path
from typing import Any

import fitz  # PyMuPDF

from localscribe.pdf_engine import (
    ALLOWED_EXTENSIONS,
    ALLOWED_IMAGE_FORMATS,
    FITZ_LOCK as _FITZ_LOCK,
    MAX_IMAGE_PIXELS,
    MAX_PAGE_PIXELS,
    MAX_PDF_PAGES,
    MAX_TOTAL_DOC_PIXELS,
    MAX_UPLOAD_BYTES,
    RENDER_DPI,
    PageForPdf,
    build_searchable_pdf as _build_searchable_pdf,
    ingest_document,
    pdf_safe_text as _pdf_safe_text,
    preprocess_image_bytes,
)

_FORGED_LABEL_RE = re.compile(
    r"\[[\s_]*(?:QUOTE[\s_]+VERIFIED|MATCHED[\s_]+UNVERIFIED)", re.IGNORECASE
)


def _neutralize_llm_prose(text: str) -> str:
    collapsed = " ".join(str(text or "").splitlines()).strip()
    rendered = re.sub(r"[*`]", "", collapsed)
    if _FORGED_LABEL_RE.search(rendered):
        return _FORGED_LABEL_RE.sub("(AI text)", rendered)
    return collapsed


def build_searchable_pdf(
    doc_title: str,
    pages: list[PageForPdf],
    out_path: Path,
    *,
    include_appendix: bool = True,
) -> Path:
    """Create a dual-layer archival PDF via localscribe using VetScribe labels and metadata."""
    return _build_searchable_pdf(
        doc_title,
        pages,
        out_path,
        include_appendix=include_appendix,
        producer="VetScribe Local (PyMuPDF)",
        verified_label="VERIFIED BY VETERAN",
        unverified_label="NEEDS HUMAN REVIEW",
    )


def build_vso_packet_markdown(report: dict[str, Any]) -> str:
    """Render a clean, printable Markdown VSO Prep Packet + VA Form 21-4138 draft outline."""
    va = report.get("rating_summary") or {}
    lines: list[str] = [
        "# VetScribe — VSO & Doctor Prep Packet",
        "",
    ]
    if report.get("stale"):
        lines.extend([
            "> **WARNING — OUTDATED AUDIT:** Your vault documents, transcripts, or rated conditions have changed ",
            "> since this audit was generated. Re-run the audit in VetScribe before relying on this packet with a VSO.",
            "",
        ])
    lines.extend([
        "> **Important Notice (38 CFR § 14.629):** Prepared locally with VetScribe for personal self-help and ",
        "> organization only. Not legal advice, medical advice, or accredited representation. Review every quote ",
        "> and original scan with an accredited VSO (DAV, VFW, American Legion, county VSO) or VA-accredited attorney.",
        "",
        f"**Generated (UTC):** {report.get('created_at', '')}",
        f"**Verified Pages Included:** {report.get('verified_page_count', 0)} / {report.get('total_page_count', 0)}",
        "",
        "## 1. Deterministic VA Rating Math (38 CFR § 4.25 / § 4.26)",
        f"- **Combined Evaluation:** **{va.get('final_rating', 0)}%** (raw unrounded: `{va.get('raw_combined', 0)}%`)",
        f"- **Bilateral Factor Applied:** {'Yes (' + ', '.join(va.get('bilateral_groups', [])) + ')' if va.get('bilateral_applied') else 'No'}",
    ])
    if va.get("next_bracket_rating") is not None:
        lines.append(
            f"- **To Next Bracket ({va.get('next_bracket_rating')}%):** `{va.get('points_to_next_bracket')}` raw points "
            f"(approx. min single new rating: `{va.get('min_single_rating_for_next_bracket')}%`)"
        )
    lines.append(f"- **TDIU (§ 4.16(a)) Screen:** {'Threshold met' if va.get('tdiu_eligible') else 'Not automatically met'} — {va.get('tdiu_reason', '')}")
    lines.append(f"- **SMC-S (§ 3.350(i)) Screen:** {'Potential match' if va.get('smc_s_eligible') else 'Not met'} — {va.get('smc_s_reason', '')}")
    for note in va.get("notes") or []:
        lines.append(f"- *Note:* {note}")

    lines.extend(["", "## 2. Verbatim Possible Evidence Mapped to Public 38 CFR Part 4 Criteria"])
    matches = report.get("cfr_matches") or []
    if not matches:
        lines.append("- No offline indicator matches yet. Upload and verify symptom notes, then re-run audit.")
    for m in matches:
        v_tier = m.get("verified_highest_tier")
        tier_label = f"{v_tier}% (verified pages)" if v_tier is not None else f"{m['highest_matched_tier']}% (UNVERIFIED pages only)"
        lines.extend([
            "",
            f"### {m['title']} — DC {m['dc_code']} ({m['cfr_section']})",
            f"- **Possible Evidence Highest Tier:** `{tier_label}`",
            f"- **Suggested DBQ:** {m['dbq_name']}",
        ])
        for tier in m.get("matched_tiers") or []:
            lines.append(f"- **{tier['pct']}% criteria:** {tier['summary']}")
            for c in tier.get("citations") or []:
                status = "VERIFIED" if c.get("verified") else "UNVERIFIED"
                lines.append(f'  - [{c["doc_title"]}, p. {c["page_number"]}, {status}] "{c["quote"]}"')
        if m.get("secondary_prompts"):
            lines.append("- **Potential Secondary Conditions to Discuss with Doctor/VSO:**")
            for sp in m["secondary_prompts"]:
                lines.append(f"  - {sp}")

    llm = report.get("llm_synthesis")
    if isinstance(llm, dict):
        lines.extend(["", "## 3. Local LLM Synthesis (UNVERIFIED DRAFT — Verify Every Quote Below)", ""])
        if llm.get("truncated"):
            lines.append("> *Note:* Input transcripts exceeded 18,000 chars and were truncated for local LLM synthesis.")
            lines.append("")
        if llm.get("executive_summary"):
            lines.append(f"AI Draft Summary: {_neutralize_llm_prose(llm['executive_summary'])}")
        for rev in llm.get("condition_reviews") or []:
            if not isinstance(rev, dict):
                continue
            safe_cond = _neutralize_llm_prose(rev.get("condition", "Condition"))
            safe_dc = _neutralize_llm_prose(rev.get("dc_code", ""))
            lines.extend(["", f"### AI Draft: {safe_cond} (DC {safe_dc})"])
            if rev.get("observation"):
                lines.append(f"AI Draft Observation: {_neutralize_llm_prose(rev['observation'])}")
            for cq in rev.get("checked_quotes") or []:
                if not isinstance(cq, dict):
                    continue
                if cq.get("quote_verified"):
                    tag = f"QUOTE VERIFIED — {cq.get('source_doc')}, p. {cq.get('source_page')}"
                elif cq.get("matched_in_corpus"):
                    tag = f"MATCHED UNVERIFIED PAGE — {cq.get('source_doc')}, p. {cq.get('source_page')}"
                else:
                    tag = "UNVERIFIED QUOTE — CHECK SOURCE"
                safe_q = _neutralize_llm_prose(cq.get("quote", ""))
                lines.append(f'- [{tag}] "{safe_q}"')
            for gap in (rev.get("evidence_gaps") if isinstance(rev.get("evidence_gaps"), list) else []):
                lines.append(f"- **Gap:** {_neutralize_llm_prose(gap)}")
            for q in (rev.get("doctor_questions") if isinstance(rev.get("doctor_questions"), list) else []):
                lines.append(f"- **Ask Doctor/C&P:** {_neutralize_llm_prose(q)}")

        bullets = llm.get("statement_draft_bullets")
        if isinstance(bullets, list) and bullets:
            lines.extend(["", "## 4. Draft VA Form 21-4138 Talking Points (UNVERIFIED AI DRAFT — Edit in Your Own Words)"])
            for b in bullets:
                lines.append(f"- [DRAFT] {_neutralize_llm_prose(b)}")

    lines.extend([
        "",
        "## Checklist Before Filing or Attending a C&P Exam",
        "- [ ] Confirm every `[UNCERTAIN]` / `[ILLEGIBLE]` marker against the original handwritten page.",
        "- [ ] Bring dated symptom/flare-up logs showing frequency, severity, and work/daily-life impact.",
        "- [ ] Describe your **worst flare-up days**, not just how you feel on a good morning.",
        "- [ ] Review current eCFR Part 4 regulatory text (38 CFR Part 4) with your accredited VSO.",
    ])
    return "\n".join(lines) + "\n"


def build_vso_packet_pdf(report: dict[str, Any], out_path: Path) -> Path:
    """Render the VSO Prep Packet Markdown into a clean printable US Letter PDF."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    md = build_vso_packet_markdown(report)
    letter_w, letter_h = 612.0, 792.0
    margin = 48.0
    with _FITZ_LOCK:
        pdf = fitz.open()
        try:
            page = pdf.new_page(width=letter_w, height=letter_h)
            y = margin
            for raw_line in md.splitlines():
                fontname = "helv"
                fontsize = 10.0
                color = (0.1, 0.12, 0.16)
                line = raw_line
                if raw_line.startswith("# "):
                    line = raw_line[2:]
                    fontname, fontsize, color = "hebo", 15.0, (0.06, 0.16, 0.30)
                    y += 4.0
                elif raw_line.startswith("## "):
                    line = raw_line[3:]
                    fontname, fontsize, color = "hebo", 12.0, (0.10, 0.24, 0.42)
                    y += 8.0
                elif raw_line.startswith("### "):
                    line = raw_line[4:]
                    fontname, fontsize, color = "hebo", 10.8, (0.12, 0.20, 0.30)
                    y += 5.0
                elif raw_line.startswith("> "):
                    line = raw_line[2:]
                    fontsize = 9.0
                    color = (0.58, 0.15, 0.08) if "WARNING" in raw_line else (0.35, 0.28, 0.12)
                line = _pdf_safe_text(line.replace("**", "").replace("`", ""))
                wrapped = textwrap.wrap(line, width=88 if fontsize <= 10.5 else 68) or [""]
                for wl in wrapped:
                    if y > letter_h - margin:
                        page = pdf.new_page(width=letter_w, height=letter_h)
                        y = margin
                    page.insert_text(fitz.Point(margin, y), wl, fontsize=fontsize, fontname=fontname, color=color)
                    y += fontsize * 1.38
            pdf.set_metadata(
                {
                    "title": "VetScribe VSO & Doctor Prep Packet",
                    "producer": "VetScribe Local (PyMuPDF)",
                }
            )
            pdf.save(out_path, deflate=True, garbage=3)
        finally:
            pdf.close()
    return out_path


__all__ = [
    "ALLOWED_EXTENSIONS",
    "ALLOWED_IMAGE_FORMATS",
    "MAX_IMAGE_PIXELS",
    "MAX_PAGE_PIXELS",
    "MAX_PDF_PAGES",
    "MAX_TOTAL_DOC_PIXELS",
    "MAX_UPLOAD_BYTES",
    "RENDER_DPI",
    "PageForPdf",
    "_FITZ_LOCK",
    "_pdf_safe_text",
    "build_searchable_pdf",
    "build_vso_packet_markdown",
    "build_vso_packet_pdf",
    "ingest_document",
    "preprocess_image_bytes",
]
