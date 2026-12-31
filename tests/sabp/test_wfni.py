from pathlib import Path

import pytest

from sabp import wfni

DEFAULT = Path(__file__).resolve().parents[2] / "config/conversion_tables/wfni_weights.csv"


def test_default_weights_match_the_policy_scale():
    w = wfni.parse_weights(DEFAULT.read_text(encoding="utf-8"))
    assert (w.max_score, w.high_threshold) == (33, 17)


# Every option as the form words it, with the points the policy table gives it.
FORM_OPTIONS = [
    ("disability_mobility", "Yes", 2), ("disability_mobility", "No", 0),
    ("disability_invisible", "Yes", 2), ("disability_invisible", "No", 0),
    ("living_situation", "Stably Housed", 0), ("living_situation", "Precariously Housed", 1),
    ("living_situation", "Imminent risk of losing housing", 4), ("living_situation", "Emergency sheltered", 4),
    ("living_situation", "Unsheltered", 6),
    ("disposable_income", "A negative amount (taking on short-term debt to satisfy necessities)", 5),
    ("disposable_income", "Less than $100", 4), ("disposable_income", "$100-200", 3),
    ("disposable_income", "$200-500", 2), ("disposable_income", "$500-1000", 0), ("disposable_income", "$1000+", -3),
    ("liquidity", "$0 to $500", 3), ("liquidity", "$500 to $1000", 1), ("liquidity", "$1000 to $2500", 0),
    ("liquidity", "$2500 to $5000", -1), ("liquidity", "$5000 to $7500", -2),
    ("liquidity", "$7500 to $10,000", -3), ("liquidity", "$10,000+", -5),
    ("dependents", "0", 0), ("dependents", "1", 1), ("dependents", "2", 2), ("dependents", "3", 3),
    ("dependents", "4+", 4), ("external_supports", "Yes", 0), ("external_supports", "No", 1),
]


@pytest.mark.parametrize("field, answer, points", FORM_OPTIONS)
def test_every_form_option_scores_as_the_policy_table_says(field, answer, points):
    weights = wfni.parse_weights(DEFAULT.read_text(encoding="utf-8"))
    assert wfni.points_for(weights.tables[field], answer) == points


@pytest.mark.parametrize("edit, message", [
    (lambda t: t.replace("liquidity,$0 to $500,3", "liquidity,$0 to $500,three"), "whole number"),
    (lambda t: t.replace("dependents,", "kids,"), "unknown field"),
    (lambda t: t.replace("living_situation,Unsheltered,6", "living_situation,Stably Housed,6"), "duplicate"),
    (lambda t: t.replace("circumstances,cap,10\n", ""), "circumstances"),
    (lambda t: t.replace("field,answer,points", "a,b,c"), "header"),
])
def test_bad_weights_are_rejected_with_a_clear_message(edit, message):
    with pytest.raises(wfni.WeightsError, match=message):
        wfni.parse_weights(edit(DEFAULT.read_text(encoding="utf-8")))


def test_thresholds_follow_the_weights():
    text = DEFAULT.read_text(encoding="utf-8").replace("living_situation,Unsheltered,6", "living_situation,Unsheltered,16")
    w = wfni.parse_weights(text)
    assert (w.max_score, w.high_threshold) == (43, 22)
