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

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_mail_service_factory_and_models_remain_available():
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("email_validator")
    from core import mailsvc
    from core.mailsvc import models, service

    assert mailsvc.create_mail_app is service.create_mail_app
    assert mailsvc.EmailRecord is models.EmailRecord
    assert mailsvc.EmailStatus is models.EmailStatus


def test_removed_legacy_import_paths_are_unavailable():
    legacy = [
        "core.programs",
        "core.anchor", "core.maintenance", "core.protection", "core.mailer",
        "core.importing_data", "core.integrity", "core.selection", "core.spec", "core.verification",
        "core.crypto", "core.identity", "core.permissions", "core.role_catalogue",
        "core.plugin_host", "core.plugin_runtime", "core.bucket_verify", "core.bucket_maintenance",
        "core.receipt_maintenance", "core.modules.clubs", "core.services.bucket_files",
        "core.services.bucket_keys", "core.services.bucket_refs",
    ]
    for module in legacy:
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(module)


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
    for root in ("src", "dev_tools", "tools", "tests"):
        for path in (ROOT / root).rglob("*.py"):
            if path == Path(__file__) or (ROOT / "src/core/programs") in path.parents:
                continue
            relative = path.relative_to(ROOT / root).with_suffix("")
            module = ".".join(relative.parts)
            if root == "src" and module in legacy:
                continue
            package = ".".join(relative.parts[:-1]) or (root if root != "src" else "")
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
    "core.filesvc.verify", "core.filesvc.maintenance", "core.filesvc.quota_maintenance",
])
def test_file_worker_entrypoints_accept_help(tmp_path, module):
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    subprocess.run([sys.executable, "-m", module, "--help"], cwd=tmp_path, env=env, check=True,
                   capture_output=True, text=True)


@pytest.mark.parametrize("module", [
    "agm.program", "sabp.program", "senate.program", "sabp.export_banking", "sabp.merge_docx",
    "core.pipeline.selection", "core.pipeline.verification",
])
def test_retired_batch_modules_are_unavailable(module):
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(module)


@pytest.mark.parametrize(("statement", "forbidden"), [
    ("from core.authsvc import create_auth_app",
     ("core.app", "agm.", "sabp.", "senate.")),
    ("from core import create_app",
     ("agm.", "sabp.", "senate.")),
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


def test_packaged_program_forms_and_portal_resources():
    for package, filename in (
        ("agm", "forms/agm_rsvp.yaml"),
        ("senate", "forms/senate_application.yaml"),
        ("sabp", "forms/student_aid_bursary.yaml"),
        ("core.mail", "templates/live/verification_code.txt"),
        ("core", "plugin_manifests/builtin.json"),
        ("core", "plugin_manifests/protection.json"),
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
        "core.mail.__main__",
    ):
        assert importlib.util.find_spec(module) is None
