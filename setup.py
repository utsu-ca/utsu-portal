"""Build the core wheel with its own core-only frontend."""
import os
import shutil
import subprocess
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist


def build_core_frontend(root: Path) -> None:
    env = os.environ.copy()
    for name in ("PORTAL_FRONTEND_COMPOSITION", "PORTAL_FRONTEND_PROGRAMS", "PORTAL_FRONTEND_MANIFEST"):
        env.pop(name, None)
    subprocess.run(["npm", "--prefix", str(root / "web"), "run", "build:core"], check=True, env=env)


class BuildPy(build_py):
    def run(self):
        super().run()
        root = Path(__file__).resolve().parent
        if not (root / ".core-frontend-prebuilt").is_file():
            build_core_frontend(root)
        destination = Path(self.build_lib) / "core/static"
        if destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(root / "web/.core-dist", destination)


class SourceDistribution(sdist):
    def run(self):
        build_core_frontend(Path(__file__).resolve().parent)
        super().run()

    def make_release_tree(self, base_dir, files):
        super().make_release_tree(base_dir, files)
        root = Path(__file__).resolve().parent
        release = Path(base_dir)
        shutil.copytree(root / "web/.core-dist", release / "web/.core-dist", dirs_exist_ok=True)
        (release / ".core-frontend-prebuilt").touch()


setup(cmdclass={"build_py": BuildPy, "sdist": SourceDistribution})
