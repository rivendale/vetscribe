"""Unit tests for deterministic 38 CFR § 4.25 / § 4.26 / § 4.26(d) / § 4.16(a) / § 3.350(i) math."""

from __future__ import annotations

import pytest

from vetscribe.cfr.va_math import (
    RatedCondition,
    calculate_combined_rating,
    combine_raw,
    combine_two,
    round_to_nearest_ten,
)


def test_combine_two_and_rounding_matches_va_table() -> None:
    assert combine_two(50, 30) == 65
    assert combine_two(70, 50) == 85
    assert combine_two(60, 40) == 76
    assert combine_two(10, 10) == 19
    assert combine_two(0, 30) == 30
    assert combine_two(100, 50) == 100
    assert round_to_nearest_ten(74) == 70
    assert round_to_nearest_ten(75) == 80
    assert round_to_nearest_ten(94) == 90
    assert round_to_nearest_ten(95) == 100


def test_rated_condition_and_combine_raw_validate_bounds() -> None:
    with pytest.raises(ValueError):
        RatedCondition("bad", "Bad", 120)
    with pytest.raises(ValueError):
        RatedCondition("bad", "Bad", -10)
    with pytest.raises(ValueError):
        RatedCondition("bad", "Bad", 25)  # Non-multiple of 10 rejected
    with pytest.raises(ValueError):
        combine_raw([50, -10])  # Negatives rejected before filtering


def test_combine_raw_descending_order() -> None:
    assert combine_raw([10, 50, 30]) == 69
    assert combine_raw([50, 30, 10]) == 69
    assert round_to_nearest_ten(combine_raw([70, 50, 30, 10])) == 90


def test_bilateral_factor_lower_upper_and_zero_paired() -> None:
    conds = [
        RatedCondition("1", "Left Knee", 20, "5260", "lower_left"),
        RatedCondition("2", "Right Knee", 20, "5260", "lower_right"),
        RatedCondition("3", "PTSD", 50, "9411", "none"),
    ]
    res = calculate_combined_rating(conds)
    assert res.bilateral_applied is True
    assert res.bilateral_raw_before_bonus == 36
    assert res.bilateral_raw_with_bonus == 40
    assert res.raw_combined == 70
    assert res.final_rating == 70
    assert not any("§ 4.68" in n for n in res.notes)  # Different extremities do not trigger single-extremity cap

    # 0% paired extremity does NOT trigger bilateral factor; § 3.324 NOT shown alongside compensable rating
    zero_pair = [
        RatedCondition("1", "Left Knee", 0, "5260", "lower_left"),
        RatedCondition("2", "Right Knee", 0, "5260", "lower_right"),
        RatedCondition("3", "Tinnitus", 10, "6260", "none"),
    ]
    res_z = calculate_combined_rating(zero_pair)
    assert res_z.bilateral_applied is False
    assert not any("§ 3.324" in n for n in res_z.notes)

    # 0% only (no compensable rating) DOES show § 3.324 caveat
    zero_only = [
        RatedCondition("1", "Left Knee", 0, "5260", "lower_left"),
        RatedCondition("2", "Right Knee", 0, "5260", "lower_right"),
    ]
    res_zo = calculate_combined_rating(zero_only)
    assert res_zo.final_rating == 0
    assert any("§ 3.324" in n and "not in combination" in n for n in res_zo.notes)

    # § 4.68 triggers only when 2+ compensable conditions share the same extremity
    same_ext = [
        RatedCondition("1", "Left Knee", 20, "5260", "lower_left"),
        RatedCondition("2", "Left Sciatica", 20, "8520", "lower_left"),
    ]
    assert any("§ 4.68" in n for n in calculate_combined_rating(same_ext).notes)
    diff_ext = [
        RatedCondition("1", "Left Knee", 20, "5260", "lower_left"),
        RatedCondition("2", "Right Knee", 20, "5260", "lower_right"),
    ]
    assert not any("§ 4.68" in n for n in calculate_combined_rating(diff_ext).notes)

    # Upper + lower pairs form ONE bilateral group
    both_pairs = [
        RatedCondition("1", "Left Arm", 20, "5201", "upper_left"),
        RatedCondition("2", "Right Arm", 20, "5201", "upper_right"),
        RatedCondition("3", "Left Knee", 20, "5260", "lower_left"),
        RatedCondition("4", "Right Knee", 20, "5260", "lower_right"),
    ]
    res_both = calculate_combined_rating(both_pairs)
    assert res_both.bilateral_applied is True
    assert set(res_both.bilateral_groups) == {"upper", "lower"}


def test_bilateral_factor_4_26_d_multi_exclusion_and_reporting() -> None:
    # Example 1: 70, 60, 10 + 3x10L + 2x10R reaches 100% only by excluding 2 bilateral 10s.
    conds = [
        RatedCondition("n1", "PTSD", 70, "9411", "none"),
        RatedCondition("n2", "Back", 60, "5237", "none"),
        RatedCondition("n3", "Tinnitus", 10, "6260", "none"),
        RatedCondition("l1", "Left Knee", 10, "5260", "lower_left"),
        RatedCondition("l2", "Left Ankle", 10, "5271", "lower_left"),
        RatedCondition("l3", "Left Sciatica", 10, "8520", "lower_left"),
        RatedCondition("r1", "Right Knee", 10, "5260", "lower_right"),
        RatedCondition("r2", "Right Sciatica", 10, "8520", "lower_right"),
    ]
    res = calculate_combined_rating(conds)
    assert res.raw_combined >= 95
    assert res.final_rating == 100
    assert len(res.excluded_bilateral_ids) >= 2
    assert any("§ 4.26(d)" in n for n in res.notes)

    # Example 2: 90, 30, L10, R10 drops bilateral factor completely -> both L & R reported excluded.
    drop_all = [
        RatedCondition("n1", "Sleep", 90, "", "none"),
        RatedCondition("n2", "Back", 30, "5237", "none"),
        RatedCondition("l1", "Left Knee", 10, "5260", "lower_left"),
        RatedCondition("r1", "Right Knee", 10, "5260", "lower_right"),
    ]
    res_drop = calculate_combined_rating(drop_all)
    assert res_drop.final_rating == 100
    assert res_drop.bilateral_applied is False
    assert set(res_drop.excluded_bilateral_ids) == {"l1", "r1"}

    # Example 3: 90, 40, L10, R10 is already 100% either way -> do NOT churn raw-only exclusion.
    raw_only = [
        RatedCondition("n1", "A", 90, "", "none"),
        RatedCondition("n2", "B", 40, "", "none"),
        RatedCondition("l1", "Left Knee", 10, "5260", "lower_left"),
        RatedCondition("r1", "Right Knee", 10, "5260", "lower_right"),
    ]
    res_raw = calculate_combined_rating(raw_only)
    assert res_raw.final_rating == 100
    assert res_raw.excluded_bilateral_ids == []


def test_bilateral_factor_4_26_d_heuristic_fallback_note() -> None:
    # 14 distinct (extremity, rating_pct) pairs exceed 10,000 combinations -> note disclosed.
    conds = [RatedCondition("n1", "PTSD", 70, "9411", "none")]
    for i, pct in enumerate([10, 20, 30, 40, 50, 60, 70]):
        conds.append(RatedCondition(f"l{i}", f"L{i}", pct, "", "lower_left"))
        conds.append(RatedCondition(f"r{i}", f"R{i}", pct, "", "lower_right"))
    res = calculate_combined_rating(conds)
    assert any("heuristic fallback" in n for n in res.notes)


def test_tdiu_extremity_group_and_100_bradley_note() -> None:
    conds = [
        RatedCondition("1", "Left Leg", 40, "8520", "lower_left"),
        RatedCondition("2", "Right Leg", 30, "8520", "lower_right"),
    ]
    res = calculate_combined_rating(conds)
    assert res.final_rating == 60
    assert res.tdiu_eligible is True

    # Combined 100% with no single 100% references Bradley v. Peake
    comb_100 = [
        RatedCondition("1", "PTSD", 70, "9411", "none"),
        RatedCondition("2", "Back", 60, "5237", "none"),
        RatedCondition("3", "Sleep Apnea", 50, "6847", "none"),
        RatedCondition("4", "Migraines", 30, "8100", "none"),
    ]
    res_c100 = calculate_combined_rating(comb_100)
    assert res_c100.final_rating == 100
    assert res_c100.tdiu_eligible is False
    assert "Bradley v. Peake" in res_c100.tdiu_reason


def test_smc_s_includes_bilateral_factor_and_below_60_case() -> None:
    conds = [
        RatedCondition("1", "PTSD", 100, "9411", "none"),
        RatedCondition("2", "Left Sciatica", 40, "8520", "lower_left"),
        RatedCondition("3", "Right Sciatica", 20, "8520", "lower_right"),
    ]
    assert calculate_combined_rating(conds).smc_s_eligible is True

    below_60 = [
        RatedCondition("1", "PTSD", 100, "9411", "none"),
        RatedCondition("2", "Back", 50, "5237", "none"),
    ]
    res_b = calculate_combined_rating(below_60)
    assert res_b.smc_s_eligible is False
    assert "below the 60%" in res_b.smc_s_reason


def test_non_sc_conditions_ignored_and_rounding_threshold_note() -> None:
    conds = [
        RatedCondition("1", "Back", 40, "5237", "none", service_connected=True),
        RatedCondition("2", "Left Knee", 20, "5260", "lower_left", service_connected=True),
        RatedCondition("3", "Right Knee", 20, "5260", "lower_right", service_connected=True),
        RatedCondition("4", "Other", 40, "", "none", service_connected=False),
    ]
    res = calculate_combined_rating(conds)
    # 40 + 40 = 64 -> 1 point below 65 rounding threshold for 70%
    assert res.raw_combined == 64
    assert res.final_rating == 60
    assert any("65% rounding threshold for 70%" in n for n in res.notes)
