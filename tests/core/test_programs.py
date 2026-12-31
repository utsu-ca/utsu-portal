import ast
from importlib.util import resolve_name
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src"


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


def test_core_entrypoints_do_not_import_programs():
    assert_no_imports(imported_packages("core", recursive=False), {"senate", "sabp", "agm"})


def test_program_boundary_allows_own_submodules(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "SRC", tmp_path)
    package = tmp_path / "agm"
    package.mkdir()
    (package / "module.py").write_text("import agm.state\n", encoding="utf-8")
    test_a_program_depends_on_the_core_and_not_on_the_other_programs("agm")


@pytest.mark.parametrize("statement", ["import agm", "import sabp", "import senate"])
def test_core_boundary_rejects_program_imports(tmp_path, monkeypatch, statement):
    monkeypatch.setitem(globals(), "SRC", tmp_path)
    core = tmp_path / "core"
    core.mkdir()
    (core / "app.py").write_text(statement + "\n", encoding="utf-8")
    with pytest.raises(AssertionError):
        test_core_entrypoints_do_not_import_programs()
