"""The engine is installed from PyPI, and the backend reports its version.

``pyproject.toml`` pins one exact version from PyPI (ADR 0095), and the
version in ``uv.lock`` and the version of the installed package must agree.
"""

import tomllib
from importlib.metadata import version
from typing import Any

import open_engine
from django.conf import settings

from apps.ratings.engine_adapter import engine_version

ENGINE_DISTRIBUTION = "openpickleball-engine"
PYPI = "https://pypi.org/simple"
# The release the backend runs. An upgrade changes it (docs/engine.md).
EXPECTED_ENGINE_VERSION = "1.0.0"


def _read_toml(name: str) -> dict[str, Any]:
    with (settings.BASE_DIR / name).open("rb") as file:
        return tomllib.load(file)


def test_engine_version_is_the_installed_engine() -> None:
    assert engine_version() == open_engine.__version__
    assert engine_version() == version(ENGINE_DISTRIBUTION)


def test_lock_installs_the_engine_from_pypi_with_hashes() -> None:
    packages = _read_toml("uv.lock")["package"]
    [engine] = [p for p in packages if p["name"] == ENGINE_DISTRIBUTION]

    assert engine["source"] == {"registry": PYPI}
    assert engine["version"] == engine_version()
    artifacts = [engine["sdist"], *engine["wheels"]]
    assert engine["wheels"]
    assert all(a["hash"].startswith("sha256:") for a in artifacts)
    assert all(
        a["url"].startswith("https://files.pythonhosted.org/") for a in artifacts
    )


def test_pyproject_pins_the_engine_to_the_installed_version() -> None:
    dependencies = _read_toml("pyproject.toml")["project"]["dependencies"]
    entries = [d for d in dependencies if d.startswith(ENGINE_DISTRIBUTION)]

    assert entries == [f"{ENGINE_DISTRIBUTION}=={engine_version()}"]


def test_the_installed_engine_is_the_expected_release() -> None:
    assert engine_version() == EXPECTED_ENGINE_VERSION
