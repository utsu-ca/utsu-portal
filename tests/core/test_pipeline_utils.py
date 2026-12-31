import sqlite3

from core.pipeline.importing_data import ascii_digits, read_uoft_rows
from core.pipeline.integrity import duplicate_verified
from core.pipeline.selection import add_flag, dedupe_by_uuid, parse_submission_ts, select_current, set_statuses


def test_selection_timestamp_dedupe_and_flags():
    assert dedupe_by_uuid([{"uuid": "a", "n": 1}, {"uuid": "b"}, {"uuid": "a", "n": 2}]) == [{"uuid": "a", "n": 2}, {"uuid": "b"}]
    assert parse_submission_ts("2026/08/14 1:30:47 p.m. AST") is not None
    assert parse_submission_ts("garbage") is None

    row = {"flags": "review"}
    add_flag(row, "fuzzy")
    add_flag(row, "fuzzy")
    assert row["flags"] == "review;fuzzy"


def test_select_current_handles_final_verified_and_unverified_rows():
    rows = [
        {"uuid": "old", "email": "a@x.ca", "status": "verified", "submission_ts": "2026/01/01 1:00:00 p.m. AST"},
        {"uuid": "new", "email": "a@x.ca", "status": "unverified", "submission_ts": "2026/02/01 1:00:00 p.m. AST"},
        {"uuid": "final", "email": "a@x.ca", "status": "verified", "submission_ts": "2025/01/01 1:00:00 p.m. AST", "final": True},
    ]

    current, changes = select_current(rows)
    assert [row["uuid"] for row in current] == ["final"]
    assert changes == {"old": "not_considered", "new": "not_considered"}


def test_set_statuses_updates_chunks_and_integrity_reports_duplicates():
    conn = sqlite3.connect(":memory:")
    conn.execute("create table applications (uuid text, status text, student_uuid text)")
    conn.executemany("insert into applications values (?, ?, ?)", [
        ("a", "verified", "student-1"),
        ("b", "verified", "student-1"),
        ("c", "unverified", "student-2"),
    ])

    set_statuses(conn, "applications", {"a": "superseded", "c": "non_binding"})
    assert conn.execute("select status from applications where uuid='a'").fetchone()[0] == "superseded"
    assert conn.execute("select status from applications where uuid='c'").fetchone()[0] == "non_binding"

    found = duplicate_verified(conn, "applications", "test")
    assert found == []


def test_roster_csv_uses_ascii_digits_and_title_case(tmp_path):
    assert ascii_digits("Ａ123-４") == "1234"
    csv_file = tmp_path / "roster.csv"
    csv_file.write_text(
        "First Name,Last Name,Truncated Student Number,Faculty,Division\n"
        "ada,lovelace,xxxxx1234x,ARTSC,UC\n",
        encoding="utf-8",
    )

    rows = read_uoft_rows(csv_file)
    assert len(rows) == 1
    assert rows[0]["first_name"] == "Ada"
    assert rows[0]["last_name"] == "Lovelace"
    assert rows[0]["trunc_id"] == "1234"
