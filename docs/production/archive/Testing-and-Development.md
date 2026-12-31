# Testing and Development

> Historical batch development reference. See [README](../../README.md) for current setup, testing and retained
> synthetic data generators. Program commands referenced below have been removed.

## Tests

Tests live in topic folders under `tests/` (`core`, `audit`, `finance`, `mail`, `agm`, `sap`, `senate`, `voting`, `discussion`, `clubs`, `verification`, `integration`, `devtools`, `packaging`). `tests/conftest.py` puts every folder on `sys.path`, so shared helpers import by module name (`from test_portal import ...`). Do not add `__init__.py` to `tests/core`: it would shadow the `core` package.

```powershell
python -m pytest                          # tests/ (179 tests at the time of writing)
python -m pytest --doctest-modules src    # doctests embedded in the source (39)
```

`pyproject.toml` sets `testpaths = ["tests"]` and `pythonpath = ["src"]`. With uv: `uv run --extra dev python -m pytest`.
The [opt-in live integration checks](../../../dev_tools/integration/README.md) are separate from this suite.

| File | Covers |
|---|---|
| `verification/test_identity.py` | typed ids, matching levels (name / student number / division), backups |
| `verification/test_unicode.py` | ASCII cleaning, odd inputs, roster import of accented names |
| `integration/test_full_export.py` | full-export re-runs, edited rows as newer submissions, rebuilt tables, SABP rows that left the export |
| `integration/test_review_fixes.py` | roster import, SABP fixes, WFNI matching, mail send |
| `sap/test_completed.py` | completed applications are final per term |
| `sap/test_stages.py` | SABP stages, merge, decisions |
| `sap/test_sap.py`, `sap/test_wfni.py` | batches, reviewers, redaction, WFNI |
| `agm/test_agm.py` | AGM lists and verification |
| `mail/test_mail.py` | templates, recipients, notices, review prompt, send loop |
| `verification/test_lookup.py` | lookup tables |

Not covered by tests (see [Code Review](Code-Review#test-gaps)): `seating.py` and
the real `SmtpSender` connection. `core/test_programs.py` checks that each program's spec and schema agree
and that programs depend only on `core`.

## Fake data

To load generated records into a running dev portal use `scripts/seed.sh` (see
[docs/development/docker.md](../../docs/development/docker.md#load-sample-records)); it calls the HTTP API only.

`python dev_tools/generate_fake_data.py` regenerates the data: the roster first (from the seats file), then Senate,
SABP and AGM exports that each draw applicants from the roster. Flags: `--only`, `--seed`, `--students`, `--sabp-rows`,
`--sabp-unmatched`, `--sabp-start`, `--sabp-end`, `--agm-rows`. Per-form logic is in `dev_tools/generate_fake_*.py`. The
generators are seeded, so output is reproducible.

## Conventions

- Python 3.12+, type hints on public functions, docstrings with doctests for pure helpers.
- No runtime dependencies; keep it that way unless there is a strong reason.
- Never write personal data to the log. Application ids are fine; names, emails and student numbers are not.
- Any CSV that people open must be written with `SafeDictWriter` / `SafeWriter`, and read with `open_csv`.
- Paths: use `absfile(...)`, never the current directory.
- New behaviour on re-runs needs a test in `integration/test_full_export.py` style: build the DB in `tmp_path`, run with the full export twice.

## Publishing this wiki

These pages live in `wiki/` in the main repository so they are reviewed with the code. To publish:

```powershell
git clone https://github.com/utsu-ca/student-matching.wiki.git ..\student-matching.wiki
Copy-Item wiki\*.md ..\student-matching.wiki\
cd ..\student-matching.wiki
git add . ; git commit -m "Update wiki" ; git push
```

(The wiki must have at least one page created in the GitHub UI first so the wiki repository exists.) Links use GitHub
wiki page names (`[Text](Page-Name)`), which resolve on the wiki but not when browsing the `wiki/` folder on the code
side. `_Sidebar.md` and `_Footer.md` are picked up automatically by GitHub. Mermaid diagrams render on GitHub.
