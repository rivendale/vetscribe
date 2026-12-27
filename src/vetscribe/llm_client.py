"""Local-only LLM client delegating OCR/base transport to localscribe + VA synthesis & quote checks."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from localscribe.llm_client import (
    UNCERTAIN_RE as _UNCERTAIN_RE,
    LocalLlmClient as _BaseLocalLlmClient,
    TranscriptionResult,
    coerce_str_list as _coerce_str_list,
    ocr_tesseract_fallback,
    parse_json_object as _parse_json_object,
    scrub_surrogates,
    strip_code_fence as _strip_code_fence,
    tesseract_available,
)
from vetscribe.security import DEFAULT_LLM_URL

_MAX_CORPUS_CHARS = 18_000
_MIN_QUOTE_CHARS = 12
_MIN_QUOTE_WORDS = 3

VISION_SYSTEM_PROMPT = (
    "You transcribe handwritten notes, scanned medical forms, C&P exams, and buddy statements "
    "for a veteran's personal VA records. Accuracy and honesty are critical. "
    "NEVER guess or autocomplete illegible words, dates, numbers, or medication dosages. "
    "Instead write [UNCERTAIN: best1 | best2] when unsure, or [ILLEGIBLE] when unreadable. "
    "Respond strictly with JSON matching: "
    '{"text": "<verbatim transcription preserving line breaks>", "uncertain_spans": ["<exact marker>", ...], "notes": "<brief legibility note>"}'
)

AUDIT_SYSTEM_PROMPT = (
    "You are a careful, local-only VA benefits preparation assistant helping a veteran review "
    "their OWN verified notes against public 38 CFR Part 4 criteria before speaking with an "
    "accredited VSO. You are NOT a lawyer or doctor, and you MUST NOT invent symptoms or do VA math. "
    "Every claim you reference MUST include a verbatim quote copied exactly from the supplied transcripts. "
    "Respond strictly with JSON matching: "
    '{"executive_summary": "...", "condition_reviews": [{"condition": "...", "dc_code": "...", "observation": "...", "evidence_gaps": ["..."], "doctor_questions": ["..."], "verbatim_quotes": ["..."]}], "secondary_leads": ["..."], "statement_draft_bullets": ["..."]}'
)


def _collapse_inline(text: str) -> str:
    """Collapse newlines so untrusted LLM prose cannot forge bracketed verification lines."""
    return re.sub(r"\s+", " ", scrub_surrogates(text)).strip()


def sanitize_synthesis(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate, scrub surrogates, and collapse newlines in untrusted LLM synthesis JSON."""
    reviews_out: list[dict[str, Any]] = []
    raw_reviews = raw.get("condition_reviews")
    if isinstance(raw_reviews, list):
        for rev in raw_reviews[:20]:
            if not isinstance(rev, dict):
                continue
            reviews_out.append(
                {
                    "condition": _collapse_inline(str(rev.get("condition") or "Condition"))[:120],
                    "dc_code": _collapse_inline(str(rev.get("dc_code") or ""))[:16],
                    "observation": _collapse_inline(str(rev.get("observation") or ""))[:1200],
                    "evidence_gaps": _coerce_str_list(rev.get("evidence_gaps"), inline=True),
                    "doctor_questions": _coerce_str_list(rev.get("doctor_questions"), inline=True),
                    "verbatim_quotes": _coerce_str_list(rev.get("verbatim_quotes"), max_len=1000, inline=True),
                }
            )
    return {
        "executive_summary": _collapse_inline(str(raw.get("executive_summary") or ""))[:2000],
        "condition_reviews": reviews_out,
        "secondary_leads": _coerce_str_list(raw.get("secondary_leads"), inline=True),
        "statement_draft_bullets": _coerce_str_list(raw.get("statement_draft_bullets"), inline=True),
    }


def _quote_regex(norm_q: str) -> re.Pattern[str]:
    """Match a normalized quote strictly on token boundaries (blocking numeric/range/time/dash slices)."""
    esc = re.escape(norm_q)
    return re.compile(
        rf"(?<![\w.\-/\u2212\u2010\u2011\u2012\u2013])(?<!\d[,:\u2014]){esc}"
        rf"(?!\w)(?![\-\u2212\u2010\u2011]\w)"
        rf"(?!(?<=\d)[.,/:\u2012\u2013\u2014]\d)",
        re.IGNORECASE,
    )


def verify_llm_quotes(
    synthesis: dict[str, Any],
    pages: list[dict[str, Any]] | str,
) -> dict[str, Any]:
    """Verify every LLM-supplied quote strictly against page body text on full token boundaries.

    Reports source_verified=True only when matched on a human-verified page.
    """
    normalized_pages: list[dict[str, Any]] = []
    if isinstance(pages, str):
        norm = re.sub(r"\s+", " ", scrub_surrogates(pages)).lower().strip()
        if norm:
            normalized_pages.append({"doc_title": "Transcript", "page_number": 0, "verified": False, "norm": norm})
    else:
        for p in pages:
            body = re.sub(r"\s+", " ", scrub_surrogates(str(p.get("text") or ""))).lower().strip()
            if body:
                normalized_pages.append(
                    {
                        "doc_title": str(p.get("doc_title") or "Document"),
                        "page_number": int(p.get("page_number") or 0),
                        "verified": bool(p.get("verified")),
                        "norm": body,
                    }
                )

    reviews = synthesis.get("condition_reviews")
    if isinstance(reviews, list):
        for rev in reviews:
            if not isinstance(rev, dict):
                continue
            raw_quotes = rev.get("verbatim_quotes")
            checked: list[dict[str, Any]] = []
            if isinstance(raw_quotes, list):
                for q in raw_quotes:
                    if not isinstance(q, str) or not q.strip():
                        continue
                    clean_q = _collapse_inline(q)
                    norm_q = clean_q.lower()
                    meaningful = len(norm_q) >= _MIN_QUOTE_CHARS and len(norm_q.split()) >= _MIN_QUOTE_WORDS
                    hit = None
                    if meaningful:
                        qrx = _quote_regex(norm_q)
                        for np in normalized_pages:
                            if np["verified"] and qrx.search(np["norm"]):
                                hit = np
                                break
                        if hit is None:
                            for np in normalized_pages:
                                if qrx.search(np["norm"]):
                                    hit = np
                                    break
                    checked.append(
                        {
                            "quote": clean_q[:1000],
                            "quote_verified": bool(hit and hit["verified"]),
                            "matched_in_corpus": hit is not None,
                            "source_doc": hit["doc_title"] if hit else None,
                            "source_page": hit["page_number"] if hit else None,
                            "source_verified": bool(hit["verified"]) if hit else False,
                        }
                    )
            rev["checked_quotes"] = checked
    return synthesis


class LocalLlmClient(_BaseLocalLlmClient):
    """VetScribe local LLM client inheriting OCR/probe guards from localscribe."""

    def __init__(
        self,
        base_url: str = DEFAULT_LLM_URL,
        vision_model: str = "qwen2.5vl:7b",
        reasoning_model: str = "qwen3:8b",
        timeout_s: float = 120.0,
    ) -> None:
        super().__init__(
            base_url=base_url,
            vision_model=vision_model,
            reasoning_model=reasoning_model,
            timeout_s=timeout_s,
            system_prompt=VISION_SYSTEM_PROMPT,
        )

    def synthesize_audit(
        self,
        verified_pages: list[dict[str, Any]],
        rating_summary: dict[str, Any],
        cfr_matches: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Synthesize a citation-grounded VSO prep narrative with verbatim token-boundary quote checking."""
        url = self._validated_url("/chat/completions")
        corpus_parts: list[str] = []
        for p in verified_pages:
            header = f"--- {p.get('doc_title', 'Doc')} p.{p.get('page_number', 1)} ({'VERIFIED' if p.get('verified') else 'UNVERIFIED'}) ---"
            corpus_parts.append(f"{header}\n{scrub_surrogates(str(p.get('text', '')))}")
        corpus_text = "\n\n".join(corpus_parts)
        truncated = len(corpus_text) > _MAX_CORPUS_CHARS
        prompt_payload = {
            "deterministic_va_math": {
                "raw_combined": rating_summary.get("raw_combined"),
                "final_rating": rating_summary.get("final_rating"),
                "points_to_next_bracket": rating_summary.get("points_to_next_bracket"),
                "next_bracket_rating": rating_summary.get("next_bracket_rating"),
                "tdiu_eligible": rating_summary.get("tdiu_eligible"),
                "smc_s_eligible": rating_summary.get("smc_s_eligible"),
            },
            "cfr_matches_summary": [
                {
                    "dc_code": m["dc_code"],
                    "title": m["title"],
                    "highest_matched_tier": m["highest_matched_tier"],
                    "verified_highest_tier": m.get("verified_highest_tier"),
                    "secondary_prompts": m["secondary_prompts"],
                }
                for m in cfr_matches
            ],
            "transcripts": corpus_text[:_MAX_CORPUS_CHARS],
            "transcripts_truncated": truncated,
        }
        payload = {
            "model": self.reasoning_model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": AUDIT_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(prompt_payload, ensure_ascii=True)},
            ],
        }
        with httpx.Client(timeout=self.timeout_s, follow_redirects=False, trust_env=False) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
        choices = data.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = scrub_surrogates(str(msg.get("content") or ""))
        parsed = _parse_json_object(content)
        if not parsed:
            return None
        clean = sanitize_synthesis(parsed)
        clean["truncated"] = truncated
        return verify_llm_quotes(clean, verified_pages)


__all__ = [
    "AUDIT_SYSTEM_PROMPT",
    "VISION_SYSTEM_PROMPT",
    "LocalLlmClient",
    "TranscriptionResult",
    "_UNCERTAIN_RE",
    "_coerce_str_list",
    "_parse_json_object",
    "_strip_code_fence",
    "ocr_tesseract_fallback",
    "sanitize_synthesis",
    "scrub_surrogates",
    "tesseract_available",
    "verify_llm_quotes",
]
