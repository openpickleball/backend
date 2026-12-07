"""The sandbox runs from the production image, which holds no development
package (#74, ADR 0114): nothing under ``apps/sandbox`` outside its tests
may import factory_boy or Faker, or the test factories that use them."""

import ast
import subprocess
import sys
from pathlib import Path

from config.tests.test_settings import BASE_DIR, LOCAL_DEBUG, _env

SANDBOX_DIR = BASE_DIR / "apps" / "sandbox"
DEV_PACKAGES = ("factory", "faker")
MODULES = (
    "apps.sandbox.seed",
    "apps.sandbox.checks",
    "apps.sandbox.activity",
    "apps.sandbox.middleware",
    "apps.sandbox.management.commands.sandbox_setup",
    "apps.sandbox.management.commands.sandbox_check",
)

IMPORT_WITHOUT_DEV_PACKAGES = f"""
import importlib
import importlib.abc
import sys

class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in {DEV_PACKAGES!r}:
            raise ModuleNotFoundError(f"blocked {{name}}", name=name)
        return None

sys.meta_path.insert(0, Block())
import django
django.setup()
for module in {MODULES!r}:
    importlib.import_module(module)
print("imported")
"""


def _sources() -> list[Path]:
    return [
        path
        for path in SANDBOX_DIR.rglob("*.py")
        if "tests" not in path.relative_to(SANDBOX_DIR).parts
    ]


def _imported(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_no_source_imports_a_development_package_or_a_test_module() -> None:
    sources = _sources()
    assert sources
    for path in sources:
        for name in _imported(path):
            assert name.split(".")[0] not in DEV_PACKAGES, (path, name)
            assert ".tests" not in name, (path, name)


def test_the_modules_import_with_the_development_packages_missing() -> None:
    result = subprocess.run(
        [sys.executable, "-c", IMPORT_WITHOUT_DEV_PACKAGES],
        cwd=BASE_DIR,
        env=_env({**LOCAL_DEBUG, "OPEN_SANDBOX": "true"}),
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "imported"
