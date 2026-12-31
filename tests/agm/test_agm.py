import csv
import logging
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from test_financial_profiles import account
from core import create_app
from core.mail.live import OutboxMailer
from agm import program as agm
from core.resources import package_text
from core.settings import Settings
from core.pipeline.verification import construct_lookup_tables
from core.dataio.utils import absfile

HEADERS = ["Timestamp", "Username", "Preferred Name", "Preferred Pronouns", "ACORN-registered First Name",
           "ACORN-registered Last Name ", "UofT Email Address", "Meeting Preference",
           "Do you have any dietary restrictions or food allergies?", "Accessibility Requirements",
           "Data Processing Confirmation", "Contact Consent"]


def test_verifier_manifest_matches_its_registered_capabilities():
    from agm.verify import AgmVerifyModule
    from core.plugins.host import discover_manifests

    assert AgmVerifyModule.manifest == discover_manifests(external_entry_points=[])["agm_verify"]


def test_attendance_paginate_in_uuid_order_and_validate_parameters():
    app = create_app(Settings(secret="s" * 32), mailer=OutboxMailer())
    ctx = app.state.ctx
    admin = account(ctx, "checkin", roles=("checkin",))
    user = account(ctx, "student")
    client = TestClient(app)
    path = "/api/admin/agm/attendance"
    assert client.get(path, headers=admin).json() == {"items": [], "next_cursor": None}
    records = []
    for i in reversed(range(203)):
        uid = f"00000000-0000-0000-0000-{i:012d}"
        record = {"uuid": uid, "mode": "online" if i % 2 else "in_person", "at": i, "by": "checkin"}
        ctx.store.put("agm_attendance", uid, record)
        records.append(record)
    first = client.get(path, headers=admin).json()
    assert len(first["items"]) == 100 and first["next_cursor"]
    large = client.get(path, headers=admin, params={"limit": 200}).json()
    assert len(large["items"]) == 200 and large["next_cursor"]
    second = client.get(path, headers=admin, params={"cursor": first["next_cursor"], "limit": 200}).json()
    assert second["items"] and second["next_cursor"] is None
    assert first["items"] + second["items"] == sorted(records, key=lambda record: record["uuid"])
    one = client.get(path, headers=admin, params={"limit": 1}).json()
    following = client.get(path, headers=admin, params={"cursor": one["next_cursor"], "limit": 1}).json()
    assert [one["items"][0]["uuid"], following["items"][0]["uuid"]] == [
        record["uuid"] for record in sorted(records, key=lambda record: record["uuid"])[:2]
    ]
    for params in ({"limit": 0}, {"limit": 201}, {"limit": "bad"}, {"cursor": "not!valid"},
                   {"cursor": "WzFd"}, {"cursor": "a" * 2049}):
        assert client.get(path, headers=admin, params=params).status_code == 422
    assert client.get(path, headers=user).status_code == 403


def form_csv(path, rows, extra_header=None):
    header = HEADERS + ([extra_header] if extra_header else [])
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def rsvp(ts, first, last, email="", dietary="", confirm="Yes", extra=None, meeting="Online"):
    row = [ts, "p@gmail.com", "", "she/her", first, last, email, meeting, dietary, "", confirm, "Yes"]
    return row + ([extra] if extra is not None else [])


UOFT_DATA_SCHEMA = """
DROP TABLE IF EXISTS uoft_data;
CREATE TABLE IF NOT EXISTS uoft_data (
    uuid TEXT PRIMARY KEY,
    trunc_id INTEGER,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    full_name TEXT NOT NULL,
    division TEXT NOT NULL,
    faculty TEXT NOT NULL,
    import_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""


def students_db(*people):
    conn = sqlite3.connect(":memory:")
    conn.executescript(UOFT_DATA_SCHEMA)
    for i, (first, last, trunc) in enumerate(people):
        conn.execute("INSERT INTO uoft_data (uuid, trunc_id, first_name, last_name, full_name, division, faculty) "
                     "VALUES (?, ?, ?, ?, ?, 'UC', 'ARTSC')", (f"u{i}", trunc, first, last, f"{first} {last}"))
    conn.commit()
    return conn


def test_lookup_table_matches_the_real_form_headers():
    names = construct_lookup_tables(Path(absfile("data/conversion_table_agm.csv")))[0]
    assert set(names) == {h.strip() for h in HEADERS}


def test_process_agm_verifies_by_name_and_dedupes(tmp_path):
    form = form_csv(tmp_path / "rsvp.csv", [
        rsvp("2026/10/01 9:00:00 a.m. AST", "Ann", "Lee", "ann@mail.utoronto.ca", dietary="Vegan"),
        rsvp("2026/10/02 9:00:00 a.m. AST", "Ann", "Lee", "ann@mail.utoronto.ca", dietary="Halal"),  # newer wins
        rsvp("2026/10/01 10:00:00 a.m. AST", "Bo", "Chan", "bo@mail.utoronto.ca", confirm=""),
        rsvp("2026/10/01 11:00:00 a.m. AST", "Cy", "Doe", "cy@mail.utoronto.ca"),  # not a student
        rsvp("2026/10/01 12:00:00 p.m. AST", "Di", "Park", "di@mail.utoronto.ca"),  # name shared by two students
    ])
    conn = students_db(("Ann", "Lee", 3161), ("Bo", "Chan", 9111), ("Di", "Park", 1111), ("Di", "Park", 2222))
    out = tmp_path / "out"

    result = agm.process_agm(form, conn, output_dir=out)
    assert [r["full_name"] for r in result["verified"]] == ["Ann Lee", "Bo Chan"]
    reasons = {r["full_name"]: r["reason"] for r in result["unverified"]}
    assert reasons == {"Cy Doe": "name not found", "Di Park": "name shared by 2 students; a student number is needed"}
    ann = next(r for r in result["verified"] if r["full_name"] == "Ann Lee")
    assert ann["dietary"] == "Halal" and ann["match_method"] == "name only" and "name_only_match" in ann["flags"]
    bo = next(r for r in result["verified"] if r["full_name"] == "Bo Chan")
    assert "no_data_confirmation" in bo["flags"]

    accommodations = (out / "agm_accommodations.csv").read_text(encoding="utf-8-sig")
    assert "Halal" in accommodations and "Ann" not in accommodations and "ann@" not in accommodations
    assert conn.execute("SELECT status, COUNT(*) FROM agm_rsvp GROUP BY status ORDER BY status").fetchall() \
        == [("superseded", 1), ("unverified", 2), ("verified", 2)]
    # the stored rows carry no names or emails
    assert "Ann" not in str(conn.execute("SELECT * FROM agm_rsvp").fetchall())


def test_everyone_and_in_person_lists(tmp_path):
    form = form_csv(tmp_path / "rsvp.csv", [
        rsvp("2026/10/01 9:00:00 a.m. AST", "Ann", "Lee", "ann@mail.utoronto.ca", meeting="In-person"),
        rsvp("2026/10/01 10:00:00 a.m. AST", "Bo", "Chan", "bo@mail.utoronto.ca", meeting="Online"),
        rsvp("2026/10/01 11:00:00 a.m. AST", "Cy", "Doe", "cy@mail.utoronto.ca", meeting="In-person"),  # unverified
        rsvp("2026/10/01 12:00:00 p.m. AST", "Ed", "Abe", "ed@mail.utoronto.ca", meeting="In person"),
    ])
    conn = students_db(("Ann", "Lee", 3161), ("Bo", "Chan", 9111), ("Ed", "Abe", 1234))
    out = tmp_path / "out"
    result = agm.process_agm(form, conn, output_dir=out)

    def names(file):
        with open(out / file, newline="", encoding="utf-8-sig") as f:
            return [f"{r['first_name']} {r['last_name']}" for r in csv.DictReader(f)]

    assert names("agm_list_all.csv") == ["Ed Abe", "Bo Chan", "Ann Lee"]  # by last name
    assert names("agm_list_in_person.csv") == ["Ed Abe", "Ann Lee"]
    assert result["summary"]["verified_in_person"] == 2 and result["summary"]["unverified_rsvps"] == 1
    assert [r["full_name"] for r in result["in_person"]] == ["Ed Abe", "Ann Lee"]


def test_door_lists_show_a_simple_attendance_and_no_ids(tmp_path):
    form = form_csv(tmp_path / "rsvp.csv", [
        rsvp("2026/10/01 9:00:00 a.m. AST", "Ann", "Lee", "ann@mail.utoronto.ca", meeting="Yes, I'll be attending in-person."),
        rsvp("2026/10/01 10:00:00 a.m. AST", "Bo", "Chan", "bo@mail.utoronto.ca", meeting="No, I will be attending virtually."),
        rsvp("2026/10/01 11:00:00 a.m. AST", "Cy", "Doe", "cy@mail.utoronto.ca", meeting=""),  # blank: Virtual
        rsvp("2026/10/01 12:00:00 p.m. AST", "Di", "Fox", "di@mail.utoronto.ca", meeting="Undecided", dietary="Vegan"),
    ])
    conn = students_db(("Ann", "Lee", 3161), ("Bo", "Chan", 9111), ("Cy", "Doe", 5000), ("Di", "Fox", 6000))
    out = tmp_path / "out"
    result = agm.process_agm(form, conn, output_dir=out)

    with open(out / "agm_list_all.csv", newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert list(rows[0]) == ["last_name", "first_name", "student_number", "preferred_name", "pronouns", "email",
                             "meeting_preference", "contact_ok", "flags", "verification_level", "checked_in"]
    assert {r["first_name"]: r["student_number"] for r in rows} == {
        "Ann": "xxxxx3161x", "Bo": "xxxxx9111x", "Cy": "xxxxx5000x", "Di": "xxxxx6000x"}  # from the database
    assert {r["email"].split("@")[0]: r["meeting_preference"] for r in rows} == {
        "ann": "In-person", "bo": "Virtual", "cy": "Virtual", "di": "Virtual"}  # blank or unclear is Virtual
    assert "uuid" not in rows[0] and "application:" not in (out / "agm_list_all.csv").read_text(encoding="utf-8-sig")
    assert [r["first_name"] for r in csv.DictReader(open(out / "agm_list_in_person.csv", encoding="utf-8-sig"))] == ["Ann"]
    # the same simple values everywhere, including the accommodations and the run summary
    assert {r["meeting_preference"] for r in csv.DictReader(open(out / "agm_accommodations.csv", encoding="utf-8-sig"))} == {"Virtual"}
    assert result["summary"]["attendance"] == {"In-person": 1, "Virtual": 3}
    # the stored row keeps the original answer
    assert conn.execute("SELECT meeting_preference FROM agm_rsvp WHERE meeting_preference = ''").fetchall() == [("",)]


def test_the_run_summary_has_descriptive_names(tmp_path):
    form = form_csv(tmp_path / "rsvp.csv", [
        rsvp("2026/10/01 9:00:00 a.m. AST", "Ann", "Lee", "ann@mail.utoronto.ca"),
        rsvp("2026/10/02 9:00:00 a.m. AST", "Ann", "Lee", "ann@mail.utoronto.ca"),  # a later submission replaces it
        rsvp("2026/10/01 10:00:00 a.m. AST", "Cy", "Doe", "cy@mail.utoronto.ca")])
    conn = students_db(("Ann", "Lee", 3161))
    s = agm.process_agm(form, conn, output_dir=tmp_path / "out")["summary"]
    assert (s["submissions_in_export"], s["binding_rsvps"], s["verified_rsvps"], s["unverified_rsvps"]) == (3, 2, 1, 1)
    assert not {"new", "rsvps", "in_person", "verified", "unverified"} & set(s)
    again = agm.process_agm(form, conn, output_dir=tmp_path / "out")["summary"]  # the full export again: same result
    assert (again["submissions_in_export"], again["binding_rsvps"]) == (3, 2)
    assert conn.execute("SELECT COUNT(*) FROM agm_rsvp").fetchone() == (3,)


def test_in_person_detection():
    assert [agm.is_in_person(v) for v in ("In-person", "in person", "Online", "Virtual", "Hybrid", "")] \
        == [True, True, False, False, False, False]


def test_standalone_verification_only_reports(tmp_path):
    form = form_csv(tmp_path / "rsvp.csv", [
        rsvp("2026/10/01 9:00:00 a.m. AST", "Ann", "Lee", "ann@mail.utoronto.ca"),
        rsvp("2026/10/01 11:00:00 a.m. AST", "Cy", "Doe", "cy@mail.utoronto.ca"),
    ])
    conn = students_db(("Ann", "Lee", 3161))
    rows = agm.verify_file(form, conn.cursor(), tmp_path / "out")
    assert [(r["full_name"], r["status"]) for r in rows] == [("Ann Lee", "verified"), ("Cy Doe", "unverified")]
    with open(tmp_path / "out" / "agm_verification.csv", newline="", encoding="utf-8-sig") as f:
        assert [r["status"] for r in csv.DictReader(f)] == ["verified", "unverified"]
    assert not (tmp_path / "out" / "agm_list_all.csv").exists()
    assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'agm_rsvp'").fetchone() == (0,)


def test_an_rsvp_that_more_than_one_student_fits_is_unverified_until_it_is_resolved(tmp_path, caplog):
    conn = students_db(("Di", "Park", 1111), ("Di", "Park", 2222), ("Ann", "Lee", 3161))
    out = tmp_path / "out"
    ts = "2026/10/01 12:00:00 p.m. AST"
    rows = lambda number: [rsvp(ts, "Di", "Park", "di@mail.utoronto.ca", extra=number),
                           rsvp("2026/10/01 9:00:00 a.m. AST", "Zed", "Zed", "z@mail.utoronto.ca", extra=""),
                           rsvp("2026/10/01 9:30:00 a.m. AST", "Ann", "Lee", "ann@mail.utoronto.ca", extra="")]
    form = form_csv(tmp_path / "1.csv", rows(""), extra_header="Student Number")
    with caplog.at_level(logging.WARNING):
        r = agm.process_agm(form, conn, output_dir=out)
    # only the genuinely ambiguous one is flagged (not "name not found"), in the log and in agm_unverified.csv
    assert [x["full_name"] for x in r["ambiguous"]] == ["Di Park"] and r["summary"]["ambiguous_matches"] == 1
    assert "AMBIGUOUS AGM RSVP" in caplog.text and "more than one student matches" in caplog.text
    assert not (out / "alerts_agm.csv").exists()
    unverified = list(csv.DictReader(open(out / "agm_unverified.csv", encoding="utf-8-sig")))
    assert "shared by 2 students" in next(u for u in unverified if u["full_name"] == "Di Park")["reason"]
    assert "ambiguous_name" in r["ambiguous"][0]["flags"]
    assert "Park" not in (out / "agm_list_all.csv").read_text(encoding="utf-8-sig")  # not on the door list

    # it can be resolved by correcting the row with a student number, which tells the two students apart
    fixed = form_csv(tmp_path / "2.csv", rows("1000011119"), extra_header="Student Number")
    done = agm.process_agm(fixed, conn, output_dir=out)
    assert done["ambiguous"] == []
    assert "Di Park" in [x["full_name"] for x in done["verified"]]


def test_a_division_tells_two_students_with_the_same_name_apart(tmp_path):
    conn = students_db(("Di", "Park", 1111), ("Di", "Park", 2222))
    conn.execute("UPDATE uoft_data SET division = 'TRIN' WHERE trunc_id = 2222")
    ts = "2026/10/01 12:00:00 p.m. AST"
    form = form_csv(tmp_path / "1.csv", [rsvp(ts, "Di", "Park", "di@mail.utoronto.ca", extra="")],
                    extra_header="Division")
    # without a division the name is shared; with one in the form (an optional column) it is not
    assert agm.process_agm(form, conn, output_dir=tmp_path / "a")["summary"]["ambiguous_matches"] == 1
    form2 = form_csv(tmp_path / "2.csv", [rsvp(ts, "Di", "Park", "di@mail.utoronto.ca", extra="TRIN - Trinity College")],
                     extra_header="Division")
    r = agm.process_agm(form2, conn, output_dir=tmp_path / "b")
    assert [x["match_method"] for x in r["verified"]] == ["name + division"] and r["ambiguous"] == []
    assert r["verified"][0]["verification_level"] == 2


def test_agm_unverified_for_other_reasons_is_not_an_ambiguity(tmp_path):
    conn = students_db(("Ann", "Lee", 3161))
    form = form_csv(tmp_path / "1.csv", [rsvp("2026/10/01 9:00:00 a.m. AST", "Zed", "Zed", "z@mail.utoronto.ca")])
    r = agm.process_agm(form, conn, output_dir=tmp_path / "out")
    assert r["ambiguous"] == [] and r["summary"]["ambiguous_matches"] == 0


def test_student_number_column_breaks_name_ties(tmp_path):
    form = form_csv(tmp_path / "rsvp.csv", [
        rsvp("2026/10/01 9:00:00 a.m. AST", "Di", "Park", "di@mail.utoronto.ca", extra="1001232222"),
        rsvp("2026/10/01 9:05:00 a.m. AST", "Di", "Park", "other@mail.utoronto.ca", extra="1001239999"),
    ], extra_header="Student Number")
    # "1001232222" -> truncated 3222; "1001239999" -> 3999
    conn = students_db(("Di", "Park", 1111), ("Di", "Park", 3222))
    result = agm.process_agm(form, conn, output_dir=tmp_path / "out")
    assert [(r["email"], r["match_method"]) for r in result["verified"]] == [("di@mail.utoronto.ca",
                                                                              "name + student number")]
    assert result["unverified"][0]["reason"] == "student number does not match"
