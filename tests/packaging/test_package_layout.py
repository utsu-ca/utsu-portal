import ast
import os
import importlib
import shutil
import importlib.util
import subprocess
import sys
import tomllib
from importlib import resources
from pathlib import Path
from types import SimpleNamespace
from core.audit import maintenance

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_grouped_core_modules_preserve_legacy_imports():
    from core import (anchor, importing_data, integrity, mailer, maintenance, protection, selection, spec, verification)
    from core.audit import anchor as audit_anchor, maintenance as audit_maintenance
    from core.mail import live
    from core.pipeline import importing_data as roster_import, integrity as pipeline_integrity
    from core.pipeline import selection as pipeline_selection, specifications as pipeline_spec, verification as pipeline_verification
    from core.security import protection as security_protection

    assert anchor.AnchorProvider is audit_anchor.AnchorProvider
    assert maintenance.checkpoint is audit_maintenance.checkpoint
    assert maintenance._run is audit_maintenance._run
    assert protection.SENSITIVE is security_protection.SENSITIVE
    assert mailer.Mailer is live.Mailer
    assert selection.select_current is pipeline_selection.select_current
    assert spec.ProgramSpec is pipeline_spec.ProgramSpec
    assert integrity.duplicate_verified is pipeline_integrity.duplicate_verified
    assert verification.Match is pipeline_verification.Match
    assert importing_data.import_uoft_data is roster_import.import_uoft_data


def test_mail_service_factory_and_models_remain_available():
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("email_validator")
    from core import mailsvc
    from core.mailsvc import models, service

    assert mailsvc.create_mail_app is service.create_mail_app
    assert mailsvc.EmailRecord is models.EmailRecord
    assert mailsvc.EmailStatus is models.EmailStatus


@pytest.mark.parametrize(("old", "new"), [
    ("core.anchor", "core.audit.anchor"),
    ("core.maintenance", "core.audit.maintenance"),
    ("core.protection", "core.security.protection"),
    ("core.mailer", "core.mail.live"),
    ("core.importing_data", "core.pipeline.importing_data"),
    ("core.integrity", "core.pipeline.integrity"),
    ("core.selection", "core.pipeline.selection"),
    ("core.spec", "core.pipeline.specifications"),
    ("core.verification", "core.pipeline.verification"),
    ("core.crypto", "core.store.crypto"),
    ("core.identity", "core.access.identity"),
    ("core.permissions", "core.access.permissions"),
    ("core.role_catalogue", "core.access.role_catalogue"),
    ("core.plugin_host", "core.plugins.host"),
    ("core.plugin_runtime", "core.plugins.runtime"),
    ("core.services.bucket_files", "core.services.uploads.bucket_files"),
    ("core.services.bucket_keys", "core.services.uploads.bucket_keys"),
    ("core.services.bucket_refs", "core.services.uploads.bucket_refs"),
])
def test_grouped_module_aliases_preserve_module_identity(old, new):
    assert importlib.import_module(old) is importlib.import_module(new)


def test_legacy_clubs_module_reexports_canonical_objects():
    from clubs import module
    from core.modules import clubs

    assert clubs.ClubsModule is module.ClubsModule
    assert clubs.record_decision is module.record_decision
    assert clubs.split_tax is module.split_tax


def test_internal_imports_use_grouped_paths():
    legacy = {
        "core.programs", "core.anchor", "core.maintenance", "core.protection", "core.mailer",
        "core.importing_data", "core.integrity", "core.selection", "core.spec", "core.verification",
        "core.crypto", "core.identity", "core.permissions", "core.role_catalogue",
        "core.plugin_host", "core.plugin_runtime", "core.bucket_verify", "core.bucket_maintenance",
        "core.receipt_maintenance", "core.modules.clubs", "core.services.bucket_files", "core.services.bucket_keys",
        "core.services.bucket_refs",
    }
    violations = []
    for root in ("src", "testing", "tools", "tests"):
        for path in (ROOT / root).rglob("*.py"):
            if path == Path(__file__) or (ROOT / "src/core/programs") in path.parents:
                continue
            relative = path.relative_to(ROOT / root).with_suffix("")
            module = ".".join(relative.parts)
            if root == "src" and module in legacy:
                continue
            package = ".".join(relative.parts[:-1])
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))):
                if isinstance(node, ast.Import):
                    imports = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    base = node.module or ""
                    if node.level:
                        base = importlib.util.resolve_name("." * node.level + base, package)
                    imports = [base, *(f"{base}.{alias.name}" for alias in node.names)]
                else:
                    continue
                if any(name == old or name.startswith(f"{old}.") for name in imports for old in legacy):
                    violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not violations, violations


@pytest.mark.parametrize("module", [
    "core.bucket_verify", "core.bucket_maintenance", "core.receipt_maintenance",
    "core.filesvc.verify", "core.filesvc.maintenance", "core.filesvc.quota_maintenance",
])
def test_file_worker_entrypoints_accept_help(tmp_path, module):
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    subprocess.run([sys.executable, "-m", module, "--help"], cwd=tmp_path, env=env, check=True,
                   capture_output=True, text=True)


def test_batch_modules_do_not_require_portal_dependencies(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    subprocess.run(
        [sys.executable, "-S", "-c",
         "import agm.program, sabp.program, "
         "senate.program, core.mail, core.std; "
         "import sys; assert 'fastapi' not in sys.modules"],
        cwd=tmp_path, env=env, check=True,
    )


@pytest.mark.parametrize(("statement", "forbidden"), [
    ("from core.authsvc import create_auth_app",
     ("core.app", "core.programs.")),
    ("from core import create_app",
     ("core.pipeline", "core.programs.sap.program", "core.programs.senate.program",
      "core.programs.agm.program", "sabp.program", "senate.program", "agm.program")),
])
def test_composition_imports_stay_within_their_boundary(tmp_path, statement, forbidden):
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    subprocess.run(
        [sys.executable, "-c",
         f"{statement}; import sys; "
         f"leaked = [name for name in sys.modules if name.startswith({forbidden!r})]; "
         "assert not leaked, leaked"],
        cwd=tmp_path, env=env, check=True,
    )


def test_packaged_program_schemas_and_portal_assets():
    for package, filename in (
        ("core", "schema/uoft_data.sql"),
        ("core.programs.agm", "schema.sql"),
        ("core.programs.sap", "schema.sql"),
        ("core.programs.senate", "schema.sql"),
        ("core.programs.agm", "forms/agm_rsvp.yaml"),
        ("core.programs.senate", "forms/senate_application.yaml"),
        ("core.programs.sap", "forms/student_aid_bursary.yaml"),
        ("core.mail", "templates/live/verification_code.txt"),
        ("core", "plugin_manifests/builtin.json"),
        ("core", "plugin_manifests/protection.json"),
        ("core", "static/index.html"),
        ("core", "static/finance.html"),
        ("branding", "theme.json"),
        ("branding", "logo.svg"),
    ):
        assert resources.files(package).joinpath(filename).is_file()


def test_standard_wheel_is_core_only():
    configuration = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    find = configuration["tool"]["setuptools"]["packages"]["find"]
    assert find["where"] == ["src"]
    assert find["include"] == ["core", "core.*"]
    package_data = configuration["tool"]["setuptools"]["package-data"]
    assert set(package_data) == {"core"}


def test_program_frontend_manifests_exist_for_split_wheels():
    for package in ("agm", "sabp", "clubs", "senate", "chat", "voting"):
        frontend = ROOT / "src" / package / "frontend"
        assert (frontend / "portal-frontend.json").is_file()


def isolated_core(tmp_path):
    """A copy of core alone, so the program packages that sit beside it in src/ count as uninstalled."""
    site = tmp_path / "site"
    shutil.copytree(ROOT / "src/core", site / "core",
                    ignore=shutil.ignore_patterns("frontend", "static", "__pycache__"))
    return site


def test_legacy_schema_discovery_skips_only_uninstalled_programs(tmp_path):
    site = isolated_core(tmp_path)
    package = tmp_path / "agm"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "schema.sql").write_text("CREATE TABLE example (id TEXT);", encoding="utf-8")
    subprocess.run(
        [sys.executable, "-I", "-S", "-c",
         "import sys; sys.path[:0] = sys.argv[1:]; "
         "from pathlib import Path; from core.resources import schema_dirs; "
         "assert schema_dirs('core.programs') == [Path(sys.argv[1]) / 'agm']",
         str(tmp_path), str(site)],
        cwd=tmp_path, check=True,
    )
    (package / "__init__.py").write_text("raise RuntimeError('broken program package')", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c",
         "import sys; sys.path[:0] = sys.argv[1:]; "
         "from core.resources import schema_dirs; schema_dirs('core.programs')",
         str(tmp_path), str(site)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "broken program package" in result.stderr


@pytest.mark.parametrize("api_only", [True, False])
def test_core_only_starts_without_program_imports(tmp_path, api_only):
    static = tmp_path / "static"
    branding = tmp_path / "branding"
    if not api_only:
        static.mkdir()
        branding.mkdir()
        (static / "index.html").write_text("core frontend", encoding="utf-8")
        (branding / "theme.json").write_text("{}", encoding="utf-8")
    script = """
import importlib.abc
import sys

programs = {'agm', 'sabp', 'senate', 'clubs', 'chat', 'voting', 'branding'}
attempted = []

class MissingPrograms(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in programs:
            attempted.append(fullname)
            raise ModuleNotFoundError(fullname)
        return None

sys.meta_path.insert(0, MissingPrograms())
sys.path.insert(0, sys.argv[1])
from core import create_app
from core.settings import Settings
app = create_app(Settings(secret='s' * 32, enabled_plugins=(), api_only=sys.argv[4] == '1',
                          static_dir=sys.argv[2], branding_dir=sys.argv[3]))
assert not app.state.ctx.store.list('form_versions')
if sys.argv[4] == '0':
    from fastapi.testclient import TestClient
    client = TestClient(app)
    assert client.get('/').text == 'core frontend'
    assert client.get('/branding/theme.json').json() == {}
assert not attempted, attempted
"""
    subprocess.run(
        [sys.executable, "-I", "-c", script, str(ROOT / "src"), str(static), str(branding),
         "1" if api_only else "0"],
        cwd=tmp_path, check=True,
    )


def test_senate_legacy_imports_and_resources_resolve_to_extracted_package():
    for name in ("module", "program", "preferences", "seating"):
        assert importlib.import_module(f"core.programs.senate.{name}") is importlib.import_module(f"senate.{name}")
    for filename in ("schema.sql", "forms/senate_application.yaml"):
        assert resources.files("core.programs.senate").joinpath(filename).read_bytes() == (
            resources.files("senate").joinpath(filename).read_bytes()
        )


@pytest.mark.parametrize(("legacy", "package", "modules"), [
    ("discussion", "chat", ("contracts", "plugin")),
    ("voting", "voting", ("contracts", "plugin", "record", "tally")),
    ("clubs", "clubs", ("module",)),
    ("agm", "agm", ("models", "module", "program", "verify")),
    ("sap", "sabp", ("applications", "banking", "eft", "export_banking", "merge_docx", "module", "program",
                      "redaction", "review", "terms", "wfni")),
])
def test_program_legacy_imports_preserve_module_identity(legacy, package, modules):
    for name in modules:
        assert importlib.import_module(f"core.programs.{legacy}.{name}") is importlib.import_module(f"{package}.{name}")


@pytest.mark.parametrize(("legacy", "package", "form"), [
    ("agm", "agm", "agm_rsvp.yaml"),
    ("sap", "sabp", "student_aid_bursary.yaml"),
])
def test_program_legacy_resources_resolve_to_extracted_package(legacy, package, form):
    for filename in ("schema.sql", f"forms/{form}"):
        assert resources.files(f"core.programs.{legacy}").joinpath(filename).read_bytes() == (
            resources.files(package).joinpath(filename).read_bytes()
        )


def test_portal_factory_is_exported_from_core():
    from core import create_app
    from core.app import create_app as factory

    assert create_app is factory


def test_development_version_finds_git_root_from_the_core_package(tmp_path, monkeypatch):
    from core import version

    (tmp_path / ".git").mkdir()
    (tmp_path / "pyproject.toml").touch()
    source = tmp_path / "src/core/version.py"
    source.parent.mkdir(parents=True)
    source.touch()
    monkeypatch.setattr(version, "__file__", str(source))
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(stdout="abcdef1234567890\n")

    monkeypatch.setattr(version.subprocess, "run", run)
    assert version.server_version()["commit"] == "abcdef123456"
    assert calls == [["git", "-C", str(tmp_path), "rev-parse", "HEAD"]]


def test_core_package_installs_portal_runtime_dependencies():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    dependencies = {item.split(">=")[0].lower() for item in project["dependencies"]}
    assert {"fastapi", "pydantic", "uvicorn", "pyyaml", "cryptography", "google-re2", "redis", "segno"} <= dependencies
    assert "portal" in project["optional-dependencies"]


def test_program_command_entry_points_are_retired():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert not ({"utsu-all", "utsu-agm", "utsu-sap", "utsu-senate"} & project.get("scripts", {}).keys())
    for module in (
        "core.cli",
        "core.programs.runner",
        "core.programs.__main__",
        "core.programs.agm.cli",
        "core.programs.agm.__main__",
        "core.programs.sap.cli",
        "core.programs.sap.__main__",
        "core.programs.senate.cli",
        "core.programs.senate.__main__",
        "core.mail.__main__",
    ):
        assert importlib.util.find_spec(module) is None
