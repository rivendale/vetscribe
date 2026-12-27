"""Pure deterministic helpers for VA Claim & Appointments tracking, MISSION Act wait checks, and exports."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

VALID_CARE_TYPES = frozenset({"primary", "mental_health", "specialty", "imaging", "cp_exam", "other"})
VALID_APPT_STATUSES = frozenset({"not_booked", "requested", "scheduled", "completed", "blue_button_imported"})
VALID_CLAIM_TYPES = frozenset({"increase", "direct", "secondary", "presumptive"})

MIN_VALID_YEAR = 1990
MAX_VALID_YEAR = 2100

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?$")
_ICS_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

CARE_TYPE_LABELS: dict[str, str] = {
    "primary": "Primary Care (PACT)",
    "mental_health": "Mental Health (PCMHI / BH)",
    "specialty": "Specialty Care",
    "imaging": "Diagnostic Imaging / MRI",
    "cp_exam": "C&P Exam",
    "other": "Other VA Visit",
}

APPT_STATUS_LABELS: dict[str, str] = {
    "not_booked": "Not Booked",
    "requested": "Requested",
    "scheduled": "Scheduled",
    "completed": "Completed",
    "blue_button_imported": "Blue Button Imported",
}

MISSION_ACT_DAYS: dict[str, int | None] = {
    "primary": 20,
    "mental_health": 20,
    "specialty": 28,
    "imaging": 28,
    "cp_exam": None,
    "other": None,
}

NOTICE_LINE = (
    "Self-Help & VSO Prep Notice (38 CFR § 14.629): Personal planning draft only — "
    "not legal advice, medical advice, or accredited representation."
)


def parse_iso_date(value: str, *, allow_future: bool = True, today: date | None = None) -> date | None:
    """Validate strict YYYY-MM-DD date within plausible year bounds [1990, 2100]."""
    raw = (value or "").strip()
    if not raw:
        return None
    if not _ISO_DATE_RE.fullmatch(raw):
        raise ValueError(f"Invalid date {raw!r}; expected YYYY-MM-DD.")
    dt = date.fromisoformat(raw)
    if dt.year < MIN_VALID_YEAR or dt.year > MAX_VALID_YEAR:
        raise ValueError(f"Date {raw!r} year must be between {MIN_VALID_YEAR} and {MAX_VALID_YEAR}.")
    if not allow_future and dt > (today or date.today()):
        raise ValueError(f"Date {raw!r} cannot be in the future.")
    return dt


def parse_iso_datetime(value: str) -> datetime | None:
    """Validate strict YYYY-MM-DDTHH:MM[:SS] naive local datetime within [1990, 2100]."""
    raw = (value or "").strip()
    if not raw:
        return None
    if not _ISO_DATETIME_RE.fullmatch(raw):
        raise ValueError(f"Invalid datetime {raw!r}; expected YYYY-MM-DDTHH:MM.")
    dt = datetime.fromisoformat(raw)
    if dt.year < MIN_VALID_YEAR or dt.year > MAX_VALID_YEAR:
        raise ValueError(f"Datetime {raw!r} year must be between {MIN_VALID_YEAR} and {MAX_VALID_YEAR}.")
    return dt


def _add_one_year(dt: date) -> date:
    try:
        return dt.replace(year=dt.year + 1)
    except ValueError:
        # Feb 29 clamps to Feb 28 in non-leap year.
        return dt.replace(year=dt.year + 1, day=28)


def compute_itf_status(itf_filed_date: str, today: date | None = None) -> dict[str, Any]:
    """Compute VA Form 21-0966 Intent-to-File 1-year countdown status."""
    raw = (itf_filed_date or "").strip()
    if not raw:
        return {
            "filed": False,
            "filed_date": "",
            "expires_date": "",
            "days_remaining": None,
            "status": "not_filed",
        }
    ref = today or date.today()
    filed_dt = parse_iso_date(raw, allow_future=True, today=ref)
    assert filed_dt is not None
    expires_dt = _add_one_year(filed_dt)
    days_remaining = (expires_dt - ref).days
    if days_remaining < 0:
        status = "expired"
    elif days_remaining <= 14:
        status = "urgent"
    elif days_remaining <= 60:
        status = "warning"
    else:
        status = "ok"
    return {
        "filed": True,
        "filed_date": filed_dt.isoformat(),
        "expires_date": expires_dt.isoformat(),
        "days_remaining": days_remaining,
        "status": status,
    }


def evaluate_mission_act(
    care_type: str,
    status: str,
    requested_date: str,
    scheduled_at: str,
    today: date | None = None,
) -> dict[str, Any]:
    """Evaluate VA MISSION Act wait-time eligibility (>20 days primary/MH, >28 days specialty/imaging)."""
    threshold = MISSION_ACT_DAYS.get(care_type)
    if threshold is None:
        return {
            "threshold_days": None,
            "days_waiting": None,
            "eligible": False,
            "label": "N/A",
        }

    req_dt = parse_iso_date(requested_date) if (requested_date or "").strip() else None
    sched_dt = parse_iso_datetime(scheduled_at) if (scheduled_at or "").strip() else None
    ref = today or date.today()

    days_waiting: int | None = None
    eligible = False
    if status == "requested" and req_dt is not None:
        delta = (ref - req_dt).days
        if delta < 0:
            return {
                "threshold_days": threshold,
                "days_waiting": None,
                "eligible": False,
                "label": "Check dates (requested in future)",
            }
        days_waiting = delta
        eligible = days_waiting > threshold
    elif status == "scheduled" and req_dt is not None and sched_dt is not None:
        delta = (sched_dt.date() - req_dt).days
        if delta < 0:
            return {
                "threshold_days": threshold,
                "days_waiting": None,
                "eligible": False,
                "label": "Check dates (scheduled before requested)",
            }
        days_waiting = delta
        eligible = days_waiting > threshold

    if days_waiting is None:
        label = f"≤{threshold}d standard"
    elif eligible:
        label = f"Community Care eligible ({days_waiting}d vs {threshold}d)"
    else:
        label = f"Within standard ({days_waiting}d / {threshold}d)"

    return {
        "threshold_days": threshold,
        "days_waiting": days_waiting,
        "eligible": eligible,
        "label": label,
    }


def _ics_escape(value: str) -> str:
    """Escape text per RFC 5545 § 3.3.11 and strip prohibited control characters."""
    s = (value or "").replace("\r\n", "\n").replace("\r", "\n")
    s = _ICS_CTRL_RE.sub("", s)
    s = s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    return s


def _ics_fold(line: str, max_octets: int = 75) -> str:
    """Fold an RFC 5545 content line at <= 75 UTF-8 octets without splitting code points."""
    encoded = line.encode("utf-8")
    if len(encoded) <= max_octets:
        return line
    parts: list[str] = []
    current = ""
    current_bytes = 0
    for ch in line:
        ch_bytes = len(ch.encode("utf-8"))
        if current and current_bytes + ch_bytes > max_octets:
            parts.append(current)
            current = " " + ch
            current_bytes = 1 + ch_bytes
        else:
            current += ch
            current_bytes += ch_bytes
    if current:
        parts.append(current)
    return "\r\n".join(parts)


def _ics_sequence(updated_at: Any) -> int:
    raw = str(updated_at or "").strip()
    if not raw:
        return 0
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int(dt.timestamp()))
    except ValueError:
        return 0


def build_appointment_ics(appt: dict[str, Any], *, include_notes: bool = False) -> str:
    """Build an RFC 5545 .ics calendar invite for a scheduled appointment.

    When include_notes=False (the privacy-safe default), SUMMARY is generic
    ("VA Appointment") and care_type / clinical notes are omitted so syncing
    to a cloud calendar never leaks sensitive medical details.
    """
    sched_raw = (appt.get("scheduled_at") or "").strip()
    start_dt = parse_iso_datetime(sched_raw)
    if start_dt is None:
        raise ValueError("Appointment must have a scheduled date/time before exporting .ics.")
    end_dt = start_dt + timedelta(minutes=60)
    dtstamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    uid = f"vetscribe-{appt.get('id', 'appt')}@local.invalid"
    sequence = _ics_sequence(appt.get("updated_at"))

    clinic = str(appt.get("clinic") or "").strip()
    phone = str(appt.get("phone") or "").strip()

    if include_notes:
        summary = str(appt.get("title") or "VA Appointment").strip() or "VA Appointment"
        care_label = CARE_TYPE_LABELS.get(str(appt.get("care_type") or ""), "VA Appointment")
        desc_lines = [f"Type: {care_label}"]
        if clinic:
            desc_lines.append(f"Clinic: {clinic}")
        if phone:
            desc_lines.append(f"Phone: {phone}")
        if str(appt.get("notes") or "").strip():
            desc_lines.append(f"Notes: {str(appt['notes']).strip()}")
    else:
        summary = "VA Appointment"
        desc_lines = []
        if clinic:
            desc_lines.append(f"Clinic: {clinic}")
        if phone:
            desc_lines.append(f"Phone: {phone}")
        desc_lines.append("See local VetScribe vault for visit details.")

    raw_lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//VetScribe Local//Claim & Appointments//EN",
        "CALSCALE:GREGORIAN",
        "BEGIN:VEVENT",
        f"UID:{_ics_escape(uid)}",
        f"SEQUENCE:{sequence}",
        f"DTSTAMP:{dtstamp}",
        f"DTSTART:{start_dt.strftime('%Y%m%dT%H%M%S')}",
        f"DTEND:{end_dt.strftime('%Y%m%dT%H%M%S')}",
        f"SUMMARY:{_ics_escape(summary)}",
        f"LOCATION:{_ics_escape(clinic)}",
        f"DESCRIPTION:{_ics_escape(chr(10).join(desc_lines))}",
        "BEGIN:VALARM",
        "TRIGGER:-P1D",
        "ACTION:DISPLAY",
        "DESCRIPTION:Reminder: upcoming appointment tomorrow",
        "END:VALARM",
        "BEGIN:VALARM",
        "TRIGGER:-PT30M",
        "ACTION:DISPLAY",
        "DESCRIPTION:Reminder: upcoming appointment in 30 minutes",
        "END:VALARM",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(_ics_fold(line) for line in raw_lines) + "\r\n"


def _md_bool(val: Any) -> str:
    return "YES" if val else "no"


def _md_cell(val: Any) -> str:
    """Escape pipes and collapse newlines so Markdown table rows cannot break."""
    return " ".join(str(val or "").splitlines()).replace("|", "\\|").strip()


def _md_inline(val: Any) -> str:
    """Collapse newlines so Markdown list items stay single-line."""
    return " ".join(str(val or "").splitlines()).strip()


def build_visit_sheet_markdown(
    meta: dict[str, Any],
    appointments: list[dict[str, Any]],
    evidence_items: list[dict[str, Any]],
    symptom_logs: list[dict[str, Any]],
    conditions: list[dict[str, Any]],
) -> str:
    """Build a 1-page printable VA Visit Cheat Sheet + Secure Message template."""
    itf = compute_itf_status(str(meta.get("itf_filed_date") or ""))
    lines = [
        "# VA Visit Cheat Sheet & Secure Message Draft",
        "",
        f"> {NOTICE_LINE}",
        "",
        f"- **Generated:** {date.today().isoformat()}",
        f"- **Preferred Clinic:** {_md_inline(meta.get('preferred_clinic')) or '(not set)'}",
    ]
    if itf["filed"]:
        if itf["status"] == "expired":
            lines.append(
                f"- **Intent to File (21-0966):** Filed {itf['filed_date']} · **EXPIRED** {itf['expires_date']} ({abs(itf['days_remaining'])} days ago)"
            )
        else:
            lines.append(
                f"- **Intent to File (21-0966):** Filed {itf['filed_date']} · Expires {itf['expires_date']} ({itf['days_remaining']} days remaining)"
            )
    else:
        lines.append("- **Intent to File (21-0966):** Not yet recorded")
    if (meta.get("notes") or "").strip():
        lines.append(f"- **Vault Notes:** {_md_inline(meta['notes'])}")

    lines.extend(["", "## Current Rated Conditions on File"])
    if conditions:
        for c in conditions:
            sc_label = "SC" if c.get("service_connected") else "Non-SC"
            dc = f" (DC {_md_inline(c['dc_code'])})" if c.get("dc_code") else ""
            lines.append(f"- **{_md_inline(c['name'])}**{dc} — {c['rating_pct']}% ({sc_label})")
    else:
        lines.append("- *(No conditions entered yet)*")

    lines.extend(["", "## Active Appointments & Consult Pipeline"])
    if appointments:
        for a in appointments:
            st = APPT_STATUS_LABELS.get(str(a.get("status") or ""), str(a.get("status") or ""))
            ct = CARE_TYPE_LABELS.get(str(a.get("care_type") or ""), str(a.get("care_type") or ""))
            ma = a.get("mission_act") or evaluate_mission_act(
                str(a.get("care_type") or ""),
                str(a.get("status") or ""),
                str(a.get("requested_date") or ""),
                str(a.get("scheduled_at") or ""),
            )
            sched_part = f" · Scheduled: {a['scheduled_at']}" if a.get("scheduled_at") else ""
            req_part = f" · Requested: {a['requested_date']}" if a.get("requested_date") else ""
            phone_part = f" · Phone: {_md_inline(a['phone'])}" if a.get("phone") else ""
            lines.append(
                f"- **[{st}] {_md_inline(a['title'])}** ({ct}){req_part}{sched_part}{phone_part} — *{ma['label']}*"
            )
            if (a.get("notes") or "").strip():
                lines.append(f"  - {_md_inline(a['notes'])}")
    else:
        lines.append("- *(No appointments tracked yet)*")

    lines.extend(["", "## Condition Evidence Matrix"])
    if evidence_items:
        lines.append("| Condition | Claim Type | Target % | In-Service | Diagnosis | Test/MRI | Nexus | Lay Stmt |")
        lines.append("|---|---|---:|:---:|:---:|:---:|:---:|:---:|")
        for ev in evidence_items:
            dc = f" (DC {_md_cell(ev['dc_code'])})" if ev.get("dc_code") else ""
            if ev.get("has_nexus"):
                nexus_str = "READY"
            elif ev.get("needs_nexus"):
                nexus_str = "NEEDED"
            else:
                nexus_str = "N/A"
            lines.append(
                f"| {_md_cell(ev['condition_name'])}{dc} | {_md_cell(ev['claim_type'])} | {ev['target_pct']}% | "
                f"{_md_bool(ev.get('has_in_service_hook'))} | {_md_bool(ev.get('has_current_diagnosis'))} | "
                f"{_md_bool(ev.get('has_objective_test'))} | {nexus_str} | {_md_bool(ev.get('has_lay_statement'))} |"
            )
    else:
        lines.append("- *(No evidence items tracked yet)*")

    lines.extend(["", "## Recent Symptom / Flare-Up Highlights (Last 10 Entries)"])
    if symptom_logs:
        for s in symptom_logs[:10]:
            tags = f" [{_md_inline(s['impact_tags'])}]" if (s.get("impact_tags") or "").strip() else ""
            note = f" — {_md_inline(s['notes'])}" if (s.get("notes") or "").strip() else ""
            lines.append(
                f"- **{s['entry_date']}** · {_md_inline(s['condition_name'])} · Severity **{s['severity']}/10**{tags}{note}"
            )
    else:
        lines.append("- *(No symptom entries logged yet)*")

    open_appts = [a for a in appointments if a.get("status") in {"not_booked", "requested"}]
    lines.extend(
        [
            "",
            "## Copy-Paste My HealtheVet Secure Message Template",
            "",
            "```text",
            "Hello PACT Team,",
            "",
            "I am establishing / following up on care for my service-connected and active health concerns.",
            "Could you please help review and place orders/consults for the following items:",
            "",
        ]
    )
    if open_appts:
        for idx, a in enumerate(open_appts, start=1):
            lines.append(f"{idx}. {_md_inline(a['title'])}")
    else:
        lines.append("1. (No open consult requests currently queued in VetScribe)")
    lines.extend(
        [
            "",
            "Please let me know if any baseline labs or imaging should be scheduled ahead of my next visit.",
            "Thank you!",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def build_lay_statement_markdown(symptom_logs: list[dict[str, Any]], condition_filter: str = "") -> str:
    """Build a VA Form 21-4138 Personal Statement draft from local symptom logs."""
    filt = (condition_filter or "").strip()
    if filt:
        fl = filt.casefold()
        selected = [s for s in symptom_logs if fl in str(s.get("condition_name") or "").casefold()]
    else:
        selected = list(symptom_logs)

    selected_chrono = sorted(selected, key=lambda r: (str(r.get("entry_date") or ""), str(r.get("created_at") or "")))
    lines = [
        "# VA Form 21-4138 — Statement in Support of Claim (DRAFT)",
        "",
        f"> {NOTICE_LINE}",
        "",
        f"- **Condition Filter:** {_md_inline(filt) or 'All logged conditions'}",
        f"- **Generated:** {date.today().isoformat()}",
    ]
    if not selected_chrono:
        lines.extend(["", "No matching symptom or flare-up log entries found yet."])
        return "\n".join(lines) + "\n"

    severities = [int(s.get("severity") or 0) for s in selected_chrono]
    avg_sev = sum(severities) / len(severities)
    max_sev = max(severities)
    first_dt = selected_chrono[0].get("entry_date", "")
    last_dt = selected_chrono[-1].get("entry_date", "")

    lines.extend(
        [
            f"- **Entries Included:** {len(selected_chrono)} ({first_dt} to {last_dt})",
            f"- **Severity Summary:** Avg **{avg_sev:.1f}/10** · Peak **{max_sev}/10**",
            "",
            "## Draft Personal Statement Body",
            "",
            "I am submitting this statement to document the frequency, severity, and functional impact of my "
            f"{_md_inline(filt) or 'service-connected / claimed'} symptoms based on my personal log:",
            "",
        ]
    )
    for s in selected_chrono:
        tags = f" | Functional impact: {_md_inline(s['impact_tags'])}" if (s.get("impact_tags") or "").strip() else ""
        note = f" — {_md_inline(s['notes'])}" if (s.get("notes") or "").strip() else ""
        lines.append(
            f"- **{s['entry_date']} — {_md_inline(s['condition_name'])} (Severity {s['severity']}/10{tags})**{note}"
        )
    lines.extend(
        [
            "",
            "I certify that the statements on this form are true and correct to the best of my knowledge and belief.",
            "",
            "Signature: ___________________________    Date: _______________",
            "",
        ]
    )
    return "\n".join(lines)
