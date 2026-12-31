import os
import subprocess
import sys
import sysconfig
from pathlib import Path
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[2]


def test_source_distribution_builds_wheel_without_node(tmp_path):
    archives = tmp_path / "archives"
    wheels = tmp_path / "wheels"
    subprocess.run(
        [sys.executable, "setup.py", "sdist", "--dist-dir", str(archives)], cwd=ROOT, check=True,
        capture_output=True, text=True,
    )
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-index", "--no-deps", "--no-build-isolation",
         "--no-cache-dir", "--wheel-dir", str(wheels), str(next(archives.glob("*.tar.gz")))],
        cwd=tmp_path, env={**os.environ, "PATH": ""}, check=True, capture_output=True, text=True,
    )
    with ZipFile(next(wheels.glob("utsu_core-*.whl"))) as archive:
        assert "core/static/index.html" in archive.namelist()


def test_standard_wheel_serves_core_only_fallback(tmp_path):
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-index", "--no-deps", "--no-build-isolation",
         "--no-cache-dir", "--wheel-dir", str(wheels), str(ROOT)],
        check=True,
    )
    wheel = next(wheels.glob("utsu_core-*.whl"))
    with ZipFile(wheel) as archive:
        files = set(archive.namelist())
        assert "core/static/index.html" in files
        assert "core/static/sso.html" in files
        assert "core/static/checkin.html" not in files
        assert "core/static/finance.html" not in files
        assert any(name.startswith("core/static/assets/") and name.endswith(".js") for name in files)
        assert any(name.startswith("core/static/assets/") and name.endswith(".css") for name in files)

    installed = tmp_path / "installed"
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--no-index", "--no-deps", "--target", str(installed), str(wheel)],
        check=True,
    )
    branding = tmp_path / "branding"
    branding.mkdir()
    script = """
import re
import sys
from pathlib import Path
sys.path[:0] = sys.argv[1:3]
import core
assert Path(core.__file__).is_relative_to(Path(sys.argv[1]))
from core import create_app
from core.settings import Settings
from fastapi.testclient import TestClient
client = TestClient(create_app(Settings(secret='s' * 32, enabled_plugins=(), branding_dir=sys.argv[3])))
html = client.get('/').text
assert 'id="app"' in html
assets = re.findall(r'(?:src|href)="(/static/assets/[^"]+)"', html)
assert any(asset.endswith('.js') for asset in assets)
assert any(asset.endswith('.css') for asset in assets)
assert all(client.get(asset).status_code == 200 for asset in assets)
assert client.get('/static/sso.html').status_code == 200
assert client.get('/static/checkin.html').status_code == 404
"""
    subprocess.run(
        [sys.executable, "-S", "-c", script, str(installed), sysconfig.get_path("purelib"), str(branding)],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": ""}, check=True,
    )
