"""Synthetic tests for PDF/TIFF ingestion, searchable PDF round-trip, and VSO packet PDF."""

from __future__ import annotations

import io
from pathlib import Path

import fitz
import pytest
from PIL import Image, ImageDraw, UnidentifiedImageError

from vetscribe.pdf_engine import (
    PageForPdf,
    build_searchable_pdf,
    build_vso_packet_markdown,
    build_vso_packet_pdf,
    ingest_document,
)


def _make_synthetic_note_png() -> bytes:
    im = Image.new("RGB", (900, 400), color=(248, 246, 238))
    draw = ImageDraw.Draw(im)
    draw.text((40, 60), "Symptom log: severe back pain and weekly panic attacks.", fill=(20, 20, 20))
    draw.text((40, 120), "Missed work twice due to migraines and dark room rest.", fill=(20, 20, 20))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_ingest_png_transparent_pdf_100pages_and_multipage_tiff(tmp_path: Path) -> None:
    png_bytes = _make_synthetic_note_png()
    pages = ingest_document(png_bytes, "note.png", tmp_path / "img_pages")
    assert len(pages) == 1

    # Transparent PNG composites onto white (not black)
    rgba = Image.new("RGBA", (200, 100), color=(0, 0, 0, 0))
    rgba_buf = io.BytesIO()
    rgba.save(rgba_buf, format="PNG")
    tp = ingest_document(rgba_buf.getvalue(), "alpha.png", tmp_path / "alpha_pages")
    with Image.open(tp[0]) as out_im:
        assert out_im.getpixel((10, 10)) == (255, 255, 255)

    # 16-bit grayscale image rescales visibly instead of clipping to white
    g16 = Image.new("I;16", (100, 100), color=0)
    g16.putpixel((50, 50), 32000)
    g16_buf = io.BytesIO()
    g16.save(g16_buf, format="PNG")
    gp = ingest_document(g16_buf.getvalue(), "scan16.png", tmp_path / "g16_pages")
    with Image.open(gp[0]) as out_g16:
        assert out_g16.getpixel((0, 0)) == (0, 0, 0)
        assert out_g16.getpixel((50, 50)) == (255, 255, 255)

    # PDF ingestion (2 pages, including one oversized page that downscales safely)
    src_pdf = fitz.open()
    p1 = src_pdf.new_page(width=612, height=792)
    p1.insert_text(fitz.Point(40, 80), "Page 1 back pain log")
    p2 = src_pdf.new_page(width=14400, height=14400)
    p2.insert_text(fitz.Point(100, 100), "Oversized drawing")
    pdf_bytes = src_pdf.tobytes()
    src_pdf.close()

    pdf_pages = ingest_document(pdf_bytes, "scan.pdf", tmp_path / "pdf_pages")
    assert len(pdf_pages) == 2
    with Image.open(pdf_pages[1]) as big_im:
        assert big_im.width * big_im.height <= 12_500_000

    # 100-page Letter PDF must fit pixel budget by lowering DPI cleanly
    big_pdf = fitz.open()
    for i in range(100):
        pg = big_pdf.new_page(width=612, height=792)
        if i == 0:
            pg.insert_text(fitz.Point(40, 80), "First page")
    big_bytes = big_pdf.tobytes()
    big_pdf.close()
    hundred_pages = ingest_document(big_bytes, "hundred.pdf", tmp_path / "p100")
    assert len(hundred_pages) == 100

    # Multi-page TIFF preserves all frames
    f1 = Image.new("RGB", (200, 100), color=(255, 255, 255))
    f2 = Image.new("RGB", (200, 100), color=(240, 240, 240))
    tiff_buf = io.BytesIO()
    f1.save(tiff_buf, format="TIFF", save_all=True, append_images=[f2])
    tiff_pages = ingest_document(tiff_buf.getvalue(), "fax.tiff", tmp_path / "tiff_pages")
    assert len(tiff_pages) == 2


def test_searchable_pdf_round_trip_unicode_and_long_title_status(tmp_path: Path) -> None:
    png_bytes = _make_synthetic_note_png()
    pages = ingest_document(png_bytes, "note.png", tmp_path / "img_pages")
    out_pdf = tmp_path / "searchable.pdf"
    long_title = "Very Long Veteran Medical Symptom Journal Title " * 3  # > 120 chars
    long_body = ("Symptom log: severe back pain — missed work >= 2 times due to migraines. " * 80).strip()
    transcript = f"Header — missed work ≥ 2 times.\n{long_body}"
    build_searchable_pdf(
        long_title[:120],
        [PageForPdf(page_number=1, image_path=pages[0], text=transcript, verified=False, ocr_engine="tesseract")],
        out_pdf,
        include_appendix=True,
    )
    with fitz.open(out_pdf) as doc:
        assert doc.page_count >= 3  # Scan page + multi-page appendix
        scan_text = doc.load_page(0).get_text()
        assert "severe back pain" in scan_text
        assert "--" in scan_text  # '—' transliterated
        assert ">=" in scan_text  # '≥' transliterated
        # Every appendix page (including continuation pages) MUST carry full status label
        for idx in range(1, doc.page_count):
            ap_text = doc.load_page(idx).get_text()
            assert "NEEDS HUMAN REVIEW" in ap_text
            assert "VERIFIED BY VETERAN" not in ap_text


def test_ingest_rejects_bad_extensions_empty_encrypted_and_disguised_eps(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        ingest_document(b"", "empty.png", tmp_path)
    with pytest.raises(ValueError):
        ingest_document(b"hello", "malware.exe", tmp_path)
    with pytest.raises(UnidentifiedImageError):
        ingest_document(b"%!PS-Adobe-3.0 EPSF-3.0\nshowpage\n", "fake.png", tmp_path)

    # Encrypted PDF rejected
    enc = fitz.open()
    pg = enc.new_page(width=200, height=200)
    pg.insert_text(fitz.Point(20, 40), "Secret")
    enc_bytes = enc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="pass", owner_pw="owner")
    enc.close()
    with pytest.raises(ValueError, match="Encrypted"):
        ingest_document(enc_bytes, "locked.pdf", tmp_path)


def test_vso_packet_markdown_and_pdf_with_stale_warning(tmp_path: Path) -> None:
    report = {
        "created_at": "2026-12-27T00:00:00+00:00",
        "stale": True,
        "verified_page_count": 1,
        "total_page_count": 1,
        "rating_summary": {
            "final_rating": 70,
            "raw_combined": 68,
            "bilateral_applied": False,
            "bilateral_groups": [],
            "next_bracket_rating": 80,
            "points_to_next_bracket": 7,
            "min_single_rating_for_next_bracket": 30,
            "tdiu_eligible": True,
            "tdiu_reason": "Meets § 4.16(a) threshold.",
            "smc_s_eligible": False,
            "smc_s_reason": "No 100% disability.",
            "notes": [],
        },
        "cfr_matches": [
            {
                "dc_code": "8100",
                "title": "Migraine Headaches",
                "cfr_section": "38 CFR § 4.124a",
                "dbq_name": "DBQ Headaches",
                "highest_matched_tier": 50,
                "verified_highest_tier": 50,
                "matched_tiers": [
                    {
                        "pct": 50,
                        "summary": "Very frequent completely prostrating attacks.",
                        "citations": [
                            {
                                "doc_title": "Log",
                                "page_number": 1,
                                "verified": True,
                                "quote": "Missed work twice due to migraines.",
                            }
                        ],
                    }
                ],
                "secondary_prompts": ["Secondary to PTSD"],
            }
        ],
        "llm_synthesis": {
            "executive_summary": "Documented migraine impact aligns with 50% indicators.",
            "truncated": False,
            "condition_reviews": [
                {
                    "condition": "Migraines",
                    "dc_code": "8100",
                    "observation": "Check frequency logs.",
                    "evidence_gaps": ["Add duration"],
                    "doctor_questions": ["Ask about prostrating log"],
                    "checked_quotes": [
                        {
                            "quote": "Missed work twice due to migraines.",
                            "quote_verified": True,
                            "matched_in_corpus": True,
                            "source_doc": "Log",
                            "source_page": 1,
                        }
                    ],
                }
            ],
            "statement_draft_bullets": ["Log dark-room rest hours."],
        },
    }
    md = build_vso_packet_markdown(report)
    assert "OUTDATED AUDIT" in md
    assert "38 CFR § 14.629" in md
    assert "QUOTE VERIFIED" in md
    assert "[DRAFT]" in md
    out_pdf = tmp_path / "packet.pdf"
    build_vso_packet_pdf(report, out_pdf)
    with fitz.open(out_pdf) as doc:
        full_text = "\n".join(p.get_text() for p in doc)
        assert "OUTDATED AUDIT" in full_text
        assert "8100" in full_text
