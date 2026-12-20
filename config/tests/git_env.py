"""Keep git's repository variables out of the tests' git commands (#709).

git sets GIT_DIR and similar variables for hooks and for `rebase -x` in a
linked worktree. A test that runs git in a throwaway repository would
then write to the developer's real repository instead.
"""

import pytest


def clear_git_repository_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every git repository variable from the environment."""
