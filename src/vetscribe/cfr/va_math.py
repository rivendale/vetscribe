"""Deterministic VA disability math per 38 CFR § 4.25, § 4.26, § 4.16(a), and § 3.350(i).

Never relies on an LLM for percentage math or statutory screening.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from itertools import product
from typing import Literal

Extremity = Literal["none", "upper_left", "upper_right", "lower_left", "lower_right"]
VALID_EXTREMITIES: frozenset[str] = frozenset({"none", "upper_left", "upper_right", "lower_left", "lower_right"})


def validate_rating_pct(pct: int, *, require_multiple_of_ten: bool = False) -> int:
    if isinstance(pct, bool) or not isinstance(pct, int) or pct < 0 or pct > 100:
        raise ValueError(f"Rating percentage must be an integer 0..100, got {pct!r}")
    if require_multiple_of_ten and pct % 10 != 0:
        raise ValueError(f"Individual VA ratings must be multiples of 10 (0, 10, ..., 100), got {pct!r}")
    return pct


@dataclass(frozen=True)
class RatedCondition:
    id: str
    name: str
    rating_pct: int
    dc_code: str = ""
    extremity: Extremity = "none"
    service_connected: bool = True

    def __post_init__(self) -> None:
        validate_rating_pct(self.rating_pct, require_multiple_of_ten=True)
        if self.extremity not in VALID_EXTREMITIES:
            raise ValueError(f"Invalid extremity {self.extremity!r}")


@dataclass(frozen=True)
class CombinedStep:
    label: str
    prev_raw: int
    added_rating: int
    exact_value: str
    new_raw: int


@dataclass(frozen=True)
class RatingSummary:
    raw_combined: int
    final_rating: int
    bilateral_applied: bool
    bilateral_groups: list[str]
    bilateral_raw_before_bonus: int | None
    bilateral_bonus: str | None
    bilateral_raw_with_bonus: int | None
    excluded_bilateral_ids: list[str]
    steps: list[CombinedStep]
    points_to_next_bracket: int
    next_bracket_rating: int | None
    min_single_rating_for_next_bracket: int | None
    min_single_rating_note: str
    tdiu_eligible: bool
    tdiu_reason: str
    smc_s_eligible: bool
    smc_s_reason: str
    notes: list[str] = field(default_factory=list)


def _round_half_up(val: Decimal | int | float) -> int:
    return int(Decimal(str(val)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def combine_two(a: int, b: int) -> int:
    """Combine two ratings using 38 CFR § 4.25 Table I formula with half-up integer rounding."""
    va = validate_rating_pct(a)
    vb = validate_rating_pct(b)
    if va == 0:
        return vb
    if vb == 0:
        return va
    if va >= 100 or vb >= 100:
        return 100
    exact = Decimal(va) + Decimal(100 - va) * Decimal(vb) / Decimal(100)
    return min(100, _round_half_up(exact))


def combine_raw(ratings: list[int]) -> int:
    """Combine ratings descending per 38 CFR § 4.25, returning the unrounded combined value."""
    validated = [validate_rating_pct(r) for r in ratings]
    active = sorted((r for r in validated if r > 0), reverse=True)
    if not active:
        return 0
    acc = active[0]
    for r in active[1:]:
        acc = combine_two(acc, r)
        if acc >= 100:
            return 100
    return acc


def round_to_nearest_ten(raw: int) -> int:
    """Round unrounded combined value to nearest 10%; values ending in 5 round up (§ 4.25)."""
    v = validate_rating_pct(raw)
    if v >= 95:
        return 100
    return ((v + 5) // 10) * 10


def _active_bilateral_groups(items: list[RatedCondition]) -> tuple[list[str], set[str]]:
    ext_present = {c.extremity for c in items}
    paired: set[str] = set()
    groups: list[str] = []
    if {"upper_left", "upper_right"}.issubset(ext_present):
        paired.update({"upper_left", "upper_right"})
        groups.append("upper")
    if {"lower_left", "lower_right"}.issubset(ext_present):
        paired.update({"lower_left", "lower_right"})
        groups.append("lower")
    return groups, paired


def _combine_with_trace(
    bilateral_items: list[RatedCondition],
    non_bilateral_items: list[RatedCondition],
) -> tuple[int, int, list[str], int | None, str | None, int | None, list[CombinedStep]]:
    groups, paired = _active_bilateral_groups(bilateral_items)
    real_bilateral = [c for c in bilateral_items if c.extremity in paired]
    overflow_non_b = list(non_bilateral_items) + [c for c in bilateral_items if c.extremity not in paired]

    steps: list[CombinedStep] = []
    bilateral_raw_before: int | None = None
    bilateral_bonus_str: str | None = None
    bilateral_raw_with: int | None = None
    combined_pool: list[tuple[str, int]] = []

    if real_bilateral:
        b_sorted = sorted(real_bilateral, key=lambda c: c.rating_pct, reverse=True)
        acc = b_sorted[0].rating_pct
        steps.append(CombinedStep(f"Bilateral start: {b_sorted[0].name}", 0, acc, str(acc), acc))
        for item in b_sorted[1:]:
            exact = Decimal(acc) + Decimal(100 - acc) * Decimal(item.rating_pct) / Decimal(100)
            nxt = min(100, _round_half_up(exact))
            steps.append(CombinedStep(f"Bilateral + {item.name}", acc, item.rating_pct, f"{exact:.2f}", nxt))
            acc = nxt
        bilateral_raw_before = acc
        bonus = Decimal(acc) * Decimal("0.1")
        bilateral_bonus_str = f"{bonus:.1f}"
        with_bonus = min(100, _round_half_up(Decimal(acc) + bonus))
        bilateral_raw_with = with_bonus
        steps.append(
            CombinedStep(
                "38 CFR § 4.26 Bilateral Factor (+10%)",
                acc,
                0,
                f"{Decimal(acc) + bonus:.1f}",
                with_bonus,
            )
        )
        combined_pool.append(("Bilateral group (w/ 10% factor)", with_bonus))

    for item in overflow_non_b:
        if item.rating_pct > 0:
            combined_pool.append((item.name, item.rating_pct))

    if not combined_pool:
        return 0, 0, groups, bilateral_raw_before, bilateral_bonus_str, bilateral_raw_with, steps

    combined_pool.sort(key=lambda pair: pair[1], reverse=True)
    acc = combined_pool[0][1]
    steps.append(CombinedStep(f"Combined start: {combined_pool[0][0]}", 0, acc, str(acc), acc))
    for label, val in combined_pool[1:]:
        exact = Decimal(acc) + Decimal(100 - acc) * Decimal(val) / Decimal(100)
        nxt = min(100, _round_half_up(exact))
        steps.append(CombinedStep(f"Combine + {label}", acc, val, f"{exact:.2f}", nxt))
        acc = nxt

    return acc, round_to_nearest_ten(acc), groups, bilateral_raw_before, bilateral_bonus_str, bilateral_raw_with, steps


def _quick_score(kept_bilateral: list[RatedCondition], excluded_and_non_b: list[RatedCondition]) -> tuple[int, int]:
    _, paired = _active_bilateral_groups(kept_bilateral)
    b_vals = [c.rating_pct for c in kept_bilateral if c.extremity in paired]
    pool = [c.rating_pct for c in excluded_and_non_b] + [c.rating_pct for c in kept_bilateral if c.extremity not in paired]
    if b_vals:
        b_raw = combine_raw(b_vals)
        pool.append(min(100, _round_half_up(Decimal(b_raw) * Decimal("1.1"))))
    raw = combine_raw(pool)
    return round_to_nearest_ten(raw), raw


def points_to_next_tier(raw_combined: int, final_rating: int) -> tuple[int, int | None, int | None, int | None]:
    """Return (raw_points_needed, next_bracket_rating, approx_min_single_new_rating, rounding_threshold)."""
    if final_rating >= 100:
        return 0, None, None, None
    next_bracket = min(100, final_rating + 10)
    threshold = 95 if next_bracket == 100 else next_bracket - 5
    needed = max(0, threshold - raw_combined)
    min_single: int | None = None
    for cand in range(10, 101, 10):
        if round_to_nearest_ten(combine_two(raw_combined, cand)) >= next_bracket:
            min_single = cand
            break
    return needed, next_bracket, min_single, threshold


def _extremity_group_rating(conditions: list[RatedCondition], ext_pair: set[str]) -> int:
    grp = [c for c in conditions if c.extremity in ext_pair and c.rating_pct > 0]
    if not grp:
        return 0
    if len({c.extremity for c in grp}) == 2:
        raw = combine_raw([c.rating_pct for c in grp])
        return round_to_nearest_ten(min(100, _round_half_up(Decimal(raw) * Decimal("1.1"))))
    return round_to_nearest_ten(combine_raw([c.rating_pct for c in grp]))


def screen_tdiu(conditions: list[RatedCondition], final_rating: int) -> tuple[bool, str]:
    """Screen 38 CFR § 4.16(a) schedular TDIU thresholds (requires inability to maintain SGE)."""
    active = [c for c in conditions if c.service_connected and c.rating_pct > 0]
    if not active:
        return False, "No active service-connected ratings."
    if final_rating >= 100:
        has_single_100 = any(c.rating_pct == 100 for c in active)
        if has_single_100:
            return (
                False,
                "Already rated 100% schedular (including a single 100% disability); TDIU under § 4.16(a) normally applies only when schedular rating is less than total.",
            )
        return (
            False,
            "Already rated 100% schedular combined (no single 100% disability). Normally TDIU applies below 100%, "
            "but under Bradley v. Peake, TDIU based on a single disability can still be relevant for statutory SMC-S (§ 3.350(i)).",
        )

    max_single = max(c.rating_pct for c in active)
    upper_grp = _extremity_group_rating(active, {"upper_left", "upper_right"})
    lower_grp = _extremity_group_rating(active, {"lower_left", "lower_right"})
    best_group = max(max_single, upper_grp, lower_grp)
    best_label = (
        f"combined upper-extremity group {upper_grp}%"
        if best_group == upper_grp and upper_grp > max_single
        else f"combined lower-extremity group {lower_grp}%"
        if best_group == lower_grp and lower_grp > max_single
        else f"single disability {max_single}%"
    )

    if best_group >= 60:
        return (
            True,
            f"Meets § 4.16(a) 60% threshold ({best_label}). Requires medical/vocational evidence showing inability to maintain substantially gainful employment.",
        )
    if final_rating >= 70 and best_group >= 40:
        return (
            True,
            f"Meets § 4.16(a) combined threshold ({final_rating}% combined >= 70% with {best_label} >= 40%). Requires inability to maintain substantially gainful employment.",
        )
    return (
        False,
        f"Not automatically met by individual/extremity ratings (combined {final_rating}%, highest {best_label}). "
        "May still qualify under § 4.16(a) if disabilities share a common etiology, single accident, single body system, combat injury, or POW origin — or extraschedular under § 4.16(b).",
    )


def screen_smc_s(conditions: list[RatedCondition]) -> tuple[bool, str]:
    """Screen statutory housebound SMC-S under 38 CFR § 3.350(i) (one 100% + separate >= 60%)."""
    active = [c for c in conditions if c.service_connected and c.rating_pct > 0]
    hundreds = [c for c in active if c.rating_pct == 100]
    if not hundreds:
        return (
            False,
            "No single 100% service-connected disability (note: TDIU based on a single disability may satisfy this requirement under Bradley v. Peake, and housebound-in-fact is a separate factual route).",
        )
    primary = hundreds[0]
    others = [c for c in active if c is not primary]
    if not others:
        return (
            False,
            f"'{primary.name}' is 100% with no separate remaining service-connected disabilities (housebound-in-fact may still apply).",
        )
    other_summary = calculate_combined_rating(others, _include_screens=False)
    if other_summary.final_rating >= 60:
        return (
            True,
            f"Potential statutory SMC-S (§ 3.350(i)): '{primary.name}' at 100% plus remaining disabilities combining to {other_summary.final_rating}% (raw {other_summary.raw_combined}%) >= 60%. "
            "Confirm with VSO that remaining disabilities affect separate/distinct anatomical segments or bodily systems.",
        )
    return (
        False,
        f"'{primary.name}' is 100%, but remaining disabilities combine to {other_summary.final_rating}% (raw {other_summary.raw_combined}%), below the 60% § 3.350(i) threshold. Housebound-in-fact may still apply.",
    )


def _find_best_bilateral_subset(
    bilateral_candidates: list[RatedCondition],
    non_bilateral: list[RatedCondition],
) -> tuple[list[RatedCondition], list[RatedCondition], bool]:
    """Exact 38 CFR § 4.26(d) search over all subsets of (extremity, rating_pct) multiplicities.

    Only applies exclusions when doing so raises the rounded evaluation (§ 4.26(d)).
    Returns (kept_bilateral, excluded_bilateral, used_heuristic_fallback).
    """
    baseline_score = _quick_score(bilateral_candidates, non_bilateral)
    best_final = baseline_score[0]
    best_score = baseline_score
    best_kept = list(bilateral_candidates)
    best_excluded: list[RatedCondition] = []
    used_fallback = False

    buckets: dict[tuple[str, int], list[RatedCondition]] = {}
    for c in bilateral_candidates:
        buckets.setdefault((c.extremity, c.rating_pct), []).append(c)

    bucket_keys = list(buckets.keys())
    ranges = [range(len(buckets[k]) + 1) for k in bucket_keys]

    total_combos = 1
    for r in ranges:
        total_combos *= len(r)

    if total_combos <= 10000:
        for counts in product(*ranges):
            kept: list[RatedCondition] = []
            excl: list[RatedCondition] = []
            for k, keep_n in zip(bucket_keys, counts):
                items = buckets[k]
                kept.extend(items[:keep_n])
                excl.extend(items[keep_n:])
            score = _quick_score(kept, non_bilateral + excl)
            # Only consider exclusion if it raises the rounded evaluation (never raw-only churn).
            if score[0] > best_final or (score[0] == best_final and score[0] > baseline_score[0] and score[1] > best_score[1]):
                best_final = score[0]
                best_score = score
                best_kept = kept
                best_excluded = excl
            elif score[0] == best_final and score[0] > baseline_score[0] and score[1] == best_score[1] and len(kept) > len(best_kept):
                best_kept = kept
                best_excluded = excl
    else:
        used_fallback = True
        no_bf = _quick_score([], non_bilateral + bilateral_candidates)
        if no_bf[0] > best_final:
            best_final = no_bf[0]
            best_kept = []
            best_excluded = list(bilateral_candidates)
            best_score = no_bf
        for idx, item in enumerate(bilateral_candidates):
            kept = bilateral_candidates[:idx] + bilateral_candidates[idx + 1 :]
            excl = [item]
            score = _quick_score(kept, non_bilateral + excl)
            if score[0] > best_final or (score[0] == best_final and score[0] > baseline_score[0] and score[1] > best_score[1]):
                best_final = score[0]
                best_kept = kept
                best_excluded = excl
                best_score = score

    # Normalize reporting: move any kept items whose extremity is no longer paired into excluded.
    if best_excluded:
        _, still_paired = _active_bilateral_groups(best_kept)
        if not still_paired:
            best_kept = []
            best_excluded = list(bilateral_candidates)
        else:
            unpaired_kept = [c for c in best_kept if c.extremity not in still_paired]
            if unpaired_kept:
                best_kept = [c for c in best_kept if c.extremity in still_paired]
                best_excluded = list(best_excluded) + unpaired_kept

    return best_kept, best_excluded, used_fallback


def calculate_combined_rating(
    conditions: list[RatedCondition],
    *,
    _include_screens: bool = True,
) -> RatingSummary:
    """Compute exact VA combined rating with § 4.26 bilateral factor and exact § 4.26(d) check."""
    active = [c for c in conditions if c.service_connected and c.rating_pct > 0]
    zero_sc = [c for c in conditions if c.service_connected and c.rating_pct == 0]
    notes: list[str] = []

    if not active:
        tdiu_ok, tdiu_msg = screen_tdiu(active, 0) if _include_screens else (False, "")
        smc_ok, smc_msg = screen_smc_s(active) if _include_screens else (False, "")
        empty_notes = ["Add service-connected conditions to compute combined rating."]
        if len(zero_sc) >= 2:
            empty_notes.append(
                "Note (38 CFR § 3.324): Multiple noncompensable (0%) service-connected disabilities that interfere with normal employability may qualify for a single 10% evaluation (not in combination with any other compensable rating)."
            )
        return RatingSummary(
            raw_combined=0,
            final_rating=0,
            bilateral_applied=False,
            bilateral_groups=[],
            bilateral_raw_before_bonus=None,
            bilateral_bonus=None,
            bilateral_raw_with_bonus=None,
            excluded_bilateral_ids=[],
            steps=[],
            points_to_next_bracket=5,
            next_bracket_rating=10,
            min_single_rating_for_next_bracket=10,
            min_single_rating_note="Approximate single non-bilateral rating needed to reach the next 10% bracket.",
            tdiu_eligible=tdiu_ok,
            tdiu_reason=tdiu_msg,
            smc_s_eligible=smc_ok,
            smc_s_reason=smc_msg,
            notes=empty_notes,
        )

    _, paired_extremities = _active_bilateral_groups(active)
    bilateral_candidates = [c for c in active if c.extremity in paired_extremities]
    non_bilateral = [c for c in active if c.extremity not in paired_extremities]

    if bilateral_candidates:
        kept_b, excl_b, used_fallback = _find_best_bilateral_subset(bilateral_candidates, non_bilateral)
    else:
        kept_b, excl_b, used_fallback = [], [], False

    raw_comb, final_pct, groups, b_before, b_bonus, b_with, steps = _combine_with_trace(kept_b, non_bilateral + excl_b)
    bilateral_applied = bool(groups)
    excluded_ids = [c.id for c in excl_b] if excl_b else []

    if used_fallback:
        notes.append(
            "§ 4.26(d) subset check exceeded 10,000 combinations; used heuristic fallback (drop-all and single-exclusion checks) — verify with a VSO."
        )

    if excl_b:
        excl_names = ", ".join(c.name for c in excl_b[:4])
        if len(excl_b) > 4:
            excl_names += f", +{len(excl_b) - 4} more"
        notes.append(
            f"Applied 38 CFR § 4.26(d): excluding {len(excl_b)} bilateral disability/disabilities ({excl_names}) "
            f"from the bilateral factor yields a higher veteran-favorable evaluation ({final_pct}%, raw {raw_comb}%)."
        )

    ext_counts: dict[str, int] = {}
    for c in active:
        if c.extremity != "none":
            ext_counts[c.extremity] = ext_counts.get(c.extremity, 0) + 1
    if any(n >= 2 for n in ext_counts.values()):
        notes.append(
            "Caveat (38 CFR § 4.68): Combined ratings for multiple disabilities in a single extremity generally cannot exceed the amputation evaluation for that extremity."
        )

    pts_needed, next_b, min_single, threshold = points_to_next_tier(raw_comb, final_pct)
    min_note = (
        "Approximate: ignores descending-order shifts and potential bilateral factor interactions."
        if next_b is not None
        else ""
    )
    tdiu_ok, tdiu_msg = screen_tdiu(active, final_pct) if _include_screens else (False, "")
    smc_ok, smc_msg = screen_smc_s(active) if _include_screens else (False, "")

    if final_pct == 100:
        notes.append("Combined evaluation is 100% schedular.")
    elif pts_needed <= 2 and next_b is not None and threshold is not None:
        notes.append(
            f"Close to next bracket: raw {raw_comb}% is only {pts_needed} raw point(s) below the {threshold}% rounding threshold for {next_b}%."
        )

    return RatingSummary(
        raw_combined=raw_comb,
        final_rating=final_pct,
        bilateral_applied=bilateral_applied,
        bilateral_groups=groups,
        bilateral_raw_before_bonus=b_before if bilateral_applied else None,
        bilateral_bonus=b_bonus if bilateral_applied else None,
        bilateral_raw_with_bonus=b_with if bilateral_applied else None,
        excluded_bilateral_ids=excluded_ids,
        steps=steps,
        points_to_next_bracket=pts_needed,
        next_bracket_rating=next_b,
        min_single_rating_for_next_bracket=min_single,
        min_single_rating_note=min_note,
        tdiu_eligible=tdiu_ok,
        tdiu_reason=tdiu_msg,
        smc_s_eligible=smc_ok,
        smc_s_reason=smc_msg,
        notes=notes,
    )
