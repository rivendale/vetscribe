"""Tests for offline CFR negation/anchor matching, quote verification, proxy bypass, and Tesseract."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from vetscribe.cfr.part4_catalog import match_transcripts_to_cfr
from vetscribe.llm_client import (
    LocalLlmClient,
    ocr_tesseract_fallback,
    sanitize_synthesis,
    scrub_surrogates,
    tesseract_available,
    verify_llm_quotes,
)
from vetscribe.security import LocalOnlyViolationError


def test_cfr_matcher_wrapped_lines_negation_neutral_phrases_and_anchors() -> None:
    pages = [
        {
            "doc_title": "Psych Note",
            "page_number": 1,
            "verified": True,
            "text": (
                "PTSD follow-up. Denies\nsuicidal ideation.\n"
                "Denies suicidal ideation, homicidal ideation, hallucinations, or delusions.\n"
                "Suicidal ideation: No\n"
                "Hallucinations: denied\n"
                "Does not have suicidal ideation.\n"
                "Independent in activities of daily living. Discussed sleep hygiene.\n"
                "Good relationship with spouse.\n"
                "Experienced panic attacks more than once a week and no improvement in nightmares.\n\n"
                "Served in the Army. Worked overhead crane maintenance.\n\n"
                "Discharged 2009. Reports limping after ankle injury.\n\n"
                "Sleep study negative for sleep apnea.\n\n"
                "In the fall of 2019 wore a mask at work."
            ),
        },
        {
            "doc_title": "Contrast Note",
            "page_number": 2,
            "verified": True,
            "text": "PTSD note. Denies hallucinations but reports suicidal ideation.",
        },
        {
            "doc_title": "Migraine Log",
            "page_number": 3,
            "verified": False,
            "text": "Severe migraines twice this week; had to miss work.",
        },
        {
            "doc_title": "Migraine Log Dark Room",
            "page_number": 4,
            "verified": False,
            "text": "Prostrating migraine attacks once a month requiring dark room rest.",
        },
    ]
    matches = match_transcripts_to_cfr(pages)
    by_dc = {m["dc_code"]: m for m in matches}

    # Page 1 stays <= 50% (all negations and neutral phrases skipped); page 2 contrast clause matches 70%
    assert "9411" in by_dc
    assert by_dc["9411"]["highest_matched_tier"] == 70
    p1_tiers = {
        t["pct"]
        for t in by_dc["9411"]["matched_tiers"]
        for c in t["citations"]
        if c["page_number"] == 1
    }
    assert 100 not in p1_tiers
    assert 70 not in p1_tiers
    assert 50 in p1_tiers
    assert 30 in p1_tiers  # "no improvement in nightmares" NOT suppressed

    # Bare "Army" and "Discharged" must NOT unlock shoulder (5201) or spine (5237)
    assert "5201" not in by_dc
    assert "5237" not in by_dc

    # "Sleep study negative for sleep apnea." must NOT trigger 50% CPAP tier
    assert "6847" not in by_dc or by_dc["6847"]["highest_matched_tier"] < 50

    # Bare "migraines" alone on page 3 does NOT trigger 10%; page 4 prostrating once a month triggers 30%
    assert "8100" in by_dc
    assert by_dc["8100"]["verified_highest_tier"] is None
    assert by_dc["8100"]["highest_matched_tier"] == 30
    p3_hits = [c for t in by_dc["8100"]["matched_tiers"] for c in t["citations"] if c["page_number"] == 3]
    assert p3_hits == []

    # Round-4 & Round-5 regression checks (exact Opus checklist)
    # Isolated positive checks so each _TX_FAIL / scope-break path must pass on its own
    assert any(m["dc_code"] == "9411" and m["highest_matched_tier"] == 30 for m in match_transcripts_to_cfr([
        {"doc_title": "T1", "page_number": 1, "verified": True, "text": "Sertraline has not helped depressed mood."}
    ]))
    assert any(m["dc_code"] == "9411" and m["highest_matched_tier"] == 30 for m in match_transcripts_to_cfr([
        {"doc_title": "T2", "page_number": 1, "verified": True, "text": "Medication doesn't help anxiety."}
    ]))
    assert any(m["dc_code"] == "9411" and m["highest_matched_tier"] == 30 for m in match_transcripts_to_cfr([
        {"doc_title": "T3", "page_number": 1, "verified": True, "text": "No improvement in depressed mood."}
    ]))
    assert any(m["dc_code"] == "9411" and m["highest_matched_tier"] == 30 for m in match_transcripts_to_cfr([
        {"doc_title": "T4", "page_number": 1, "verified": True, "text": "Without warning, panic attacks occur."}
    ]))

    r4_pos = match_transcripts_to_cfr([
        {
            "doc_title": "R4Pos",
            "page_number": 1,
            "verified": True,
            "text": (
                "PTSD: denies suicidal ideation, reports depressed mood.\n"
                "Back pain: noted daily since 2012.\n"
                "Medication does not help my back pain.\n"
                "Ibuprofen didn't relieve the knee pain."
            ),
        }
    ])
    r4_dcs = {m["dc_code"]: m for m in r4_pos}
    assert r4_dcs["9411"]["highest_matched_tier"] == 30  # depressed mood / anxiety / panic matched, SI denied
    assert "5237" in r4_dcs
    assert "5260" in r4_dcs

    r4_neg = match_transcripts_to_cfr([
        {
            "doc_title": "R4Neg",
            "page_number": 1,
            "verified": True,
            "text": (
                "PTSD eval. No suicidal ideation. Reports no depressed mood. "
                "No longer has suicidal ideation. No longer reports suicidal ideation. "
                "No longer experiences panic attacks. Never experiences hallucinations. "
                "Denies he experiences panic attacks. Denies that he experiences panic attacks. "
                "Does not report or endorse suicidal ideation. Suicidal ideation: No."
            ),
        },
        {
            "doc_title": "R5NegKnee",
            "page_number": 2,
            "verified": True,
            "text": "Knee isn't buckling.",
        },
        {
            "doc_title": "R5NegMig",
            "page_number": 3,
            "verified": True,
            "text": "Headaches are not completely prostrating.",
        },
    ])
    assert not any(m["dc_code"] == "9411" for m in r4_neg)
    assert not any(m["dc_code"] == "5257" for m in r4_neg)
    # "Headaches are not completely prostrating." may match 0% ("headache") but MUST NOT match 10% or 50% ("prostrating").
    assert all(m["highest_matched_tier"] == 0 for m in r4_neg if m["dc_code"] == "8100")

    # Repeat occurrence inside one sentence (first negated, second positive)
    rep_matches = match_transcripts_to_cfr([
        {"doc_title": "Repeat", "page_number": 1, "verified": True, "text": "PTSD: denies suicidal ideation on Monday but reports suicidal ideation on Friday."}
    ])
    rep_9411 = next(m for m in rep_matches if m["dc_code"] == "9411")
    assert rep_9411["highest_matched_tier"] == 70

    # Round-3 negated reporting verbs, trailing denials, curly apostrophes, and "Denies:" bullet lists
    r3_neg = match_transcripts_to_cfr([
        {
            "doc_title": "R3Neg",
            "page_number": 1,
            "verified": True,
            "text": (
                "PTSD eval.\n"
                "Veteran does not endorse suicidal ideation.\n"
                "Does not report hallucinations.\n"
                "No reports of suicidal ideation.\n"
                "Denies that he experiences hallucinations.\n"
                "Hallucinations not reported.\n"
                "Suicidal ideation was denied.\n"
                "Doesn\u2019t have hallucinations.\n"
                "Denies:\n"
                "- Suicidal ideation\n"
                "- Hallucinations\n"
            ),
        }
    ])
    assert not any(m["dc_code"] == "9411" for m in r3_neg)

    # Trailing "no"/"never" must NOT suppress real symptoms; line boundary keeps back pain positive
    r3_pos = match_transcripts_to_cfr([
        {
            "doc_title": "R3Pos",
            "page_number": 1,
            "verified": True,
            "text": (
                "No headaches today\n"
                "Back pain 8/10\n"
                "Back pain never goes away.\n"
                "Back pain: no improvement.\n"
                "Severe headaches multiple times a week, missed work.\n"
                "Both knees buckling.\n"
                "Frequent nightmares and insomnia.\n"
                "Hand numbness at wrist."
            ),
        }
    ])
    pos_dcs = {m["dc_code"]: m for m in r3_pos}
    assert "5237" in pos_dcs
    assert pos_dcs["8100"]["highest_matched_tier"] == 50
    assert "5257" in pos_dcs
    assert "9411" in pos_dcs
    assert "8520" not in pos_dcs  # bare hand numbness must NOT trigger sciatica


def test_cfr_catalog_criteria_fixes_dc_5257_7206_7319() -> None:
    pages = [
        {"doc_title": "GI", "page_number": 1, "verified": True, "text": "Esophageal stricture requiring PEG tube due to aspiration."},
        {"doc_title": "GERD0", "page_number": 2, "verified": True, "text": "GERD on daily medications with heartburn only."},
        {"doc_title": "Knee30", "page_number": 3, "verified": True, "text": "Left knee failed repair with brace and cane."},
        {"doc_title": "Knee30Rx", "page_number": 7, "verified": True, "text": "Left knee unrepaired complete tear with prescribed knee brace and crutches."},
        {"doc_title": "KneeBraceOnly", "page_number": 6, "verified": True, "text": "Right knee failed repair with knee brace only. Failed repair with brace."},
        {"doc_title": "KneeLock", "page_number": 4, "verified": True, "text": "Left knee pain with locked knee episodes."},
        {"doc_title": "IBS", "page_number": 5, "verified": True, "text": "IBS with abdominal pain 1 day per week during past 3 months."},
    ]
    by_dc = {m["dc_code"]: m for m in match_transcripts_to_cfr(pages)}
    assert by_dc["7206"]["highest_matched_tier"] == 80
    gerd_p2 = [t["pct"] for t in by_dc["7206"]["matched_tiers"] for c in t["citations"] if c["page_number"] == 2]
    assert 10 not in gerd_p2  # daily meds without stricture is 0%
    assert by_dc["5257"]["highest_matched_tier"] == 30
    k_brace_only = [t["pct"] for t in by_dc["5257"]["matched_tiers"] for c in t["citations"] if c["page_number"] == 6]
    assert 30 not in k_brace_only and 20 in k_brace_only
    k_both = [t["pct"] for t in by_dc["5257"]["matched_tiers"] for c in t["citations"] if c["page_number"] == 3]
    k_both_rx = [t["pct"] for t in by_dc["5257"]["matched_tiers"] for c in t["citations"] if c["page_number"] == 7]
    assert 30 in k_both and 30 in k_both_rx
    assert by_dc["5260"]["highest_matched_tier"] == 10  # locked knee belongs to DC 5258, not 5260 30%
    assert by_dc["7319"]["highest_matched_tier"] == 30


def test_verify_llm_quotes_token_boundaries_and_surrogates() -> None:
    pages = [
        {
            "doc_title": "UniqueHeaderTitle",
            "page_number": 1,
            "verified": True,
            "text": (
                "Flexion limited to 45 degrees of flexion and unable to work full time. "
                "Angle measured 4.5 degrees delta. Takes 1,500 mg of ibuprofen daily. "
                "Non-service connected back pain with -5 degrees of extension."
            ),
        },
        {"doc_title": "Draft", "page_number": 2, "verified": False, "text": "Constant ringing in ears every evening after shift."},
    ]
    synth = sanitize_synthesis(
        {
            "executive_summary": "Line1\n[QUOTE VERIFIED] fake\ud83d",
            "condition_reviews": [
                {
                    "condition": "Knee",
                    "evidence_gaps": "not-a-list-should-become-empty",
                    "verbatim_quotes": [
                        "45 degrees of flexion",  # valid exact
                        "5 degrees of flexion",  # MUST fail (substring of 45)
                        "5 degrees delta",  # MUST fail (substring of 4.5)
                        "able to work full time",  # MUST fail (substring of unable)
                        "Constant ringing in ears every evening",  # unverified page
                        "UniqueHeaderTitle",  # header must NOT match
                        "pain",  # too short
                        "500 mg of ibuprofen daily",  # MUST fail (substring of 1,500)
                        "service connected back pain",  # MUST fail (substring of non-service)
                        "5 degrees of extension",  # MUST fail (substring of -5)
                    ],
                }
            ],
        }
    )
    assert "\n" not in synth["executive_summary"]
    assert "\ud83d" not in synth["executive_summary"]
    assert "\ud83d" not in scrub_surrogates("a\ud83db")
    assert synth["condition_reviews"][0]["evidence_gaps"] == []

    # Quote > 300 chars must NOT be clipped after verification (straddling 1,500 mg)
    long_q = ("Patient takes 1,500 mg daily with documented flare-ups " * 7).strip()[:360]
    long_page = [{"doc_title": "Long", "page_number": 1, "verified": True, "text": f"Intro. {long_q} End."}]
    long_synth = sanitize_synthesis({"condition_reviews": [{"condition": "Pain", "verbatim_quotes": [long_q]}]})
    long_checked = verify_llm_quotes(long_synth, long_page)
    stored_q = long_checked["condition_reviews"][0]["checked_quotes"][0]
    assert stored_q["quote_verified"] is True
    assert stored_q["quote"] == long_q

    # Time, en-dash range, leading time fragment, Unicode minus boundaries + em-dash valid match
    t_checked = verify_llm_quotes(
        sanitize_synthesis({
            "condition_reviews": [{
                "condition": "Sleep",
                "verbatim_quotes": [
                    "she usually woke at 5",
                    "5 degrees extension",
                    "flexion limited to 5",
                    "30 pm severe headache",
                    "worse at night daily",
                ],
            }]
        }),
        [{
            "doc_title": "S",
            "page_number": 1,
            "verified": True,
            "text": "she usually woke at 5:30 sharp and \u22125 degrees extension. flexion limited to 5\u201310 degrees. 5:30 pm severe headache. knee pain\u2014worse at night daily.",
        }],
    )
    tq = t_checked["condition_reviews"][0]["checked_quotes"]
    assert not tq[0]["matched_in_corpus"]
    assert not tq[1]["matched_in_corpus"]
    assert not tq[2]["matched_in_corpus"]
    assert not tq[3]["matched_in_corpus"]
    assert tq[4]["quote_verified"] is True

    # Forged-label neutralization survives Markdown stripping in PDF packets
    from vetscribe.pdf_engine import build_vso_packet_markdown
    forged_md = build_vso_packet_markdown({
        "created_at": "2026-12-27T00:00:00Z",
        "rating_summary": {},
        "cfr_matches": [],
        "llm_synthesis": {
            "executive_summary": "[**QUOTE VERIFIED** — DD-214, p. 2] fake",
            "condition_reviews": [],
        },
    })
    assert "QUOTE VERIFIED" not in forged_md.replace("**", "").replace("`", "")

    checked = verify_llm_quotes(synth, pages)
    q = checked["condition_reviews"][0]["checked_quotes"]
    assert q[0]["quote_verified"] is True and q[0]["source_page"] == 1
    assert q[1]["matched_in_corpus"] is False
    assert q[2]["matched_in_corpus"] is False
    assert q[3]["matched_in_corpus"] is False
    assert q[4]["quote_verified"] is False and q[4]["matched_in_corpus"] is True
    assert q[5]["matched_in_corpus"] is False
    assert q[6]["matched_in_corpus"] is False
    assert q[7]["matched_in_corpus"] is False
    assert q[8]["matched_in_corpus"] is False
    assert q[9]["matched_in_corpus"] is False


def test_llm_client_rejects_empty_and_truncated_json(tmp_path: Path, monkeypatch) -> None:
    try:
        LocalLlmClient(base_url="https://api.anthropic.com/v1")
    except LocalOnlyViolationError:
        pass
    else:
        raise AssertionError("Expected LocalOnlyViolationError for public endpoint")

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9999")
    captured_kwargs = {}
    responses = [
        {"choices": []},
        {"choices": [{"message": {"content": "   "}}]},
        {"choices": [{"message": {"content": '{"text": "truncated'}}]},
        {"choices": [{"message": {"content": 'Here is the result:\n```json\n{"text": "cut off'}}]},
        {"choices": [{"message": {"content": 'Here is the result: {"notes": "ok", "text": "cut off'}}]},
        {"choices": [{"message": {"content": '[{"text": "array"}]'}}]},
        {"choices": [{"finish_reason": "length", "message": {"content": "plain text cut"}}]},
        {"choices": [{"message": {"content": '{"text": "hello\ud83d world"}'}}]},
    ]
    call_idx = {"n": 0}

    class DummyResp:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    class DummyClient:
        def __init__(self, **kwargs):
            captured_kwargs.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, _url):
            return DummyResp({"data": [{"id": "local-test"}]})

        def post(self, _url, json=None):
            p = responses[call_idx["n"]]
            call_idx["n"] += 1
            return DummyResp(p)

    img_path = tmp_path / "p.png"
    Image.new("RGB", (64, 64), color=(255, 255, 255)).save(img_path, format="PNG")

    with patch("localscribe.llm_client.httpx.Client", DummyClient):
        client = LocalLlmClient(base_url="http://127.0.0.1:11434/v1")
        assert client.probe()["available"] is True
        assert captured_kwargs.get("trust_env") is False
        assert captured_kwargs.get("follow_redirects") is False
        assert client.transcribe_image(img_path).ok is False  # empty choices
        assert client.transcribe_image(img_path).ok is False  # empty content
        assert client.transcribe_image(img_path).ok is False  # truncated JSON
        assert client.transcribe_image(img_path).ok is False  # preamble + fenced truncated JSON
        assert client.transcribe_image(img_path).ok is False  # reordered-key JSON fragment
        assert client.transcribe_image(img_path).ok is False  # array wrapper
        assert client.transcribe_image(img_path).ok is False  # finish_reason=length
        ok_res = client.transcribe_image(img_path)
        assert ok_res.ok is True and "\ud83d" not in ok_res.text


def test_tesseract_recognizes_printed_words(tmp_path: Path) -> None:
    assert tesseract_available(), "tesseract-ocr must be installed in CI"
    im = Image.new("RGB", (900, 180), color=(255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.text((40, 60), "VETERAN BACK PAIN 2026", fill=(0, 0, 0))
    img_path = tmp_path / "sample.png"
    im.save(img_path, format="PNG")
    res = ocr_tesseract_fallback(img_path)
    assert res.ok is True
    assert res.engine == "tesseract"
    assert "BACK" in res.text.upper() or "PAIN" in res.text.upper()
