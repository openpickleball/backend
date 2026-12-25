"""Fixtures for every test under config/tests."""

import pytest

from config.tests.git_env import clear_git_repository_variables


@pytest.fixture(autouse=True)
def _no_git_repository_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    # Tests here run git in throwaway repositories, which must never reach
    # the repository a hook's or rebase -x's GIT_DIR names (#709).
    clear_git_repository_variables(monkeypatch)
