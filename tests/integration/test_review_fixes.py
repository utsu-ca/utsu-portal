"""Regression tests for the code-review fixes."""
import csv
import json
import logging
import smtplib
import sqlite3
from pathlib import Path

import pytest

from test_agm import students_db
from test_sap import LC_ROW, fill_sheet, form_csv as sap_form, students_db as sap_students
from agm import program as agm
from sabp import program as sap, wfni
from core.dataio.utils import absfile
from core.resources import package_text
from core.pipeline.verification import construct_lookup_tables


# ---- SABP ------------------------------------------------------------------------------------------------------

def test_sabp_form_without_a_student_number_column_is_processed(tmp_path):
    keys = [k for k in construct_lookup_tables(Path(absfile("data/conversion_table_sap.csv")))[0]
            if k != "Student Number"]
    path = tmp_path / "nonum.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(keys)
        writer.writerow([LC_ROW.get(k, "") for k in keys])
    conn = sap_students(("Ann", "Lee", 3161))
    result = sap.process_sap(path, conn, output_dir=tmp_path / "out", batch_size=5)
    assert len(result["verified"]) == 1
    assert conn.execute("SELECT student_number FROM student_aid").fetchone() == ("",)


def test_the_database_keeps_only_the_last_four_digits_of_a_student_number(tmp_path):
    conn = sap_students(("Ann", "Lee", 3161))
    sap.process_sap(sap_form(tmp_path / "1.csv", [LC_ROW]), conn, output_dir=tmp_path / "out", batch_size=5)
    assert conn.execute("SELECT student_number FROM student_aid").fetchone() == ("3161",)
    assert "1001231617" not in str(conn.execute("SELECT * FROM student_aid").fetchall())


def test_amounts_must_be_positive_and_finite():
    assert [sap.parse_amount(v) for v in ("nan", "inf", "-50", "0", "", "$1,500")] == [None] * 5 + [1500.0]
    assert sap.parse_amount("0", allow_zero=True) == 0.0
    app = sap.build_application({"bursary_type": "Living-costs", "lc_amount": "nan"})
    assert "no_amount" in app["flags"] and app["requested_amount"] == ""


def test_a_decision_can_award_nothing_and_a_repeat_keeps_the_amount(tmp_path, caplog):
    conn = sap_students(("Ann", "Lee", 3161))
    out = tmp_path / "out"
    sap.process_sap(sap_form(tmp_path / "1.csv", [LC_ROW]), conn, output_dir=out, batch_size=5)
    (uuid,) = conn.execute("SELECT uuid FROM student_aid").fetchone()
    path = tmp_path / "d.csv"

    path.write_text(f"uuid,decision,awarded_amount\n{uuid},declined,0\n", encoding="utf-8")
    assert sap.record_decisions(conn, path)["recorded"] == 1
    assert conn.execute("SELECT decision, awarded_amount FROM student_aid").fetchone() == ("declined", 0.0)

    path.write_text(f"uuid,decision,awarded_amount\n{uuid},approved,650\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        sap.record_decisions(conn, path)
    assert "replacing it" in caplog.text
    path.write_text(f"uuid,decision,awarded_amount\n{uuid},approved,\n", encoding="utf-8")
    sap.record_decisions(conn, path)  # the same decision again, no amount: the stored amount stays
    assert conn.execute("SELECT decision, awarded_amount FROM student_aid").fetchone() == ("approved", 650.0)


def test_reviewer_names_cannot_climb_out_of_the_folder():
    assert sap.reviewer_id("..") == "" and sap.reviewer_id(".hidden") == "hidden"
    assert sap.parse_reviewers("..,Ann,.") == ["Ann"]


def test_ratings_only_count_from_the_assigned_reviewers(tmp_path):
    conn = sap_students(("Ann", "Lee", 3161))
    out = tmp_path / "out"
    sap.process_sap(sap_form(tmp_path / "1.csv", [LC_ROW]), conn, output_dir=out, batch_size=5, reviewers="A,B")
    by_reviewer = out / "sap_batches" / "by_reviewer"
    stray = by_reviewer / "Stray"
    stray.mkdir()
    (stray / "batch_001.csv").write_bytes((by_reviewer / "A" / "batch_001.csv").read_bytes())
    for sheet in (by_reviewer / "A" / "batch_001.csv", stray / "batch_001.csv"):
        fill_sheet(sheet, [3])
    result = sap.merge_reviews(conn, out)
    assert result["rows"][0]["ratings"] == "A=3" and any("Stray" in p for p in result["problems"])


def test_a_rating_taken_back_is_removed(tmp_path):
    conn = sap_students(("Ann", "Lee", 3161))
    out = tmp_path / "out"
    sap.process_sap(sap_form(tmp_path / "1.csv", [LC_ROW]), conn, output_dir=out, batch_size=5, reviewers="A,B")
    sheets = sorted((out / "sap_batches" / "by_reviewer").glob("*/batch_001.csv"))
    for sheet in sheets:
        fill_sheet(sheet, [3])
    sap.merge_reviews(conn, out)
    assert conn.execute("SELECT COUNT(*) FROM sap_review").fetchone() == (2,)

    fill_sheet(sheets[0], [None])
    result = sap.merge_reviews(conn, out)
    assert conn.execute("SELECT reviewer FROM sap_review").fetchall() == [(sheets[1].parent.name,)]
    assert result["rows"][0]["status"] == "incomplete"


def test_a_rating_of_infinity_is_a_problem_not_a_crash(tmp_path):
    conn = sap_students(("Ann", "Lee", 3161))
    out = tmp_path / "out"
    sap.process_sap(sap_form(tmp_path / "1.csv", [LC_ROW]), conn, output_dir=out, batch_size=5, reviewers="A,B")
    sheet = next((out / "sap_batches" / "by_reviewer").glob("*/batch_001.csv"))
    fill_sheet(sheet, ["inf"])
    assert "invalid need level" in sap.merge_reviews(conn, out)["problems"][0]


def test_redact_finds_short_and_accented_names():
    assert sap.redact("Li said Jos\u00e9 Wu, and JOSE", ["Li", "Jose Wu"]) == "[name] said [name] [name], and [name]"
    assert sap.redact("Anna lives in Liverpool", ["Ann", "Li"]) == "Anna lives in Liverpool"


# ---- WFNI, AGM --------------------------------------------------------------------------------------------------

def test_only_options_marked_with_a_star_match_by_their_start():
    weights = wfni.current_weights()
    assert wfni.points_for(weights.tables["dependents"], "10") is None
    assert wfni.points_for(weights.tables["external_supports"], "None of the above") is None
    assert wfni.points_for(weights.tables["disposable_income"], "A negative amount (taking on debt)") == 5
    app = sap.build_application({"living_situation": "Stably Housed", "external_supports": "None of the above"})
    assert "wfni_incomplete" in app["flags"]


def test_a_negated_in_person_answer_is_not_in_person():
    assert not agm.is_in_person("No, I will not be attending in person")
    assert agm.is_in_person("Yes, I'll be attending in-person.")


