import ast
import sqlite3
from importlib.util import resolve_name
from pathlib import Path

import pytest

from core.pipeline.specifications import ProgramSpec
from agm.program import SPEC as AGM_SPEC
from sabp.program import SPEC as SAP_SPEC
from senate.program import SPEC as SENATE_SPEC

SRC = Path(__file__).resolve().parents[2] / "src"
SPECS = [SENATE_SPEC, SAP_SPEC, AGM_SPEC]


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.slug)
def test_a_spec_describes_its_table(spec: ProgramSpec):
    conn = sqlite3.connect(":memory:")
    conn.executescript(spec.schema_text)
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (spec.table,)).fetchone()
    if spec.insert:  # what a rebuild saves must fit the table
        row = {c: None for c in ("uuid", "student_uuid", "uoft_uuid", "verification_level", "match_method", "reason",
                                 "submission_ts", "meeting_preference", "contact_ok", "flags", "delegated")}
        conn.execute(spec.insert, {**row, "status": "unverified"})


def imported_packages(package: str, recursive: bool = True) -> set[str]:
    found = set()
    root = SRC / package
    assert root.is_dir(), root
    paths = root.rglob("*.py") if recursive else root.glob("*.py")
    for path in paths:
        package_name = ".".join(path.parent.relative_to(SRC).parts)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if node.level:
                    module = resolve_name("." * node.level + module, package_name)
                if module:
                    found.add(module)
                    found.update(f"{module}.{alias.name}" for alias in node.names if alias.name != "*")
            elif isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
    return found


def assert_no_imports(modules: set[str], forbidden: set[str]) -> None:
    for module in modules:
        assert not any(module == name or module.startswith(f"{name}.") for name in forbidden), module


@pytest.mark.parametrize("program", ["senate", "sabp", "agm"])
def test_a_program_depends_on_the_core_and_not_on_the_other_programs(program):
    others = {"senate", "sabp", "agm"} - {program}
    assert_no_imports(imported_packages(program), others | {"core.mail"})


def test_shared_processing_engine_does_not_import_programs():
    programs = {"senate", "sabp", "agm"}
    assert_no_imports(imported_packages("core", recursive=False), programs)
    assert_no_imports(imported_packages("core/pipeline"), programs | {"core.mail"})


def test_program_boundary_allows_own_submodules(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "SRC", tmp_path)
    package = tmp_path / "agm"
    package.mkdir()
    (package / "program.py").write_text("import agm.models\n", encoding="utf-8")
    test_a_program_depends_on_the_core_and_not_on_the_other_programs("agm")


@pytest.mark.parametrize("statement", ["import agm", "from core import mail", "from .. import mail"])
def test_shared_processing_boundary_rejects_imports_in_pipeline(tmp_path, monkeypatch, statement):
    monkeypatch.setitem(globals(), "SRC", tmp_path)
    pipeline = tmp_path / "core" / "pipeline"
    pipeline.mkdir(parents=True)
    (pipeline / "selection.py").write_text(statement + "\n", encoding="utf-8")
    with pytest.raises(AssertionError):
        test_shared_processing_engine_does_not_import_programs()
