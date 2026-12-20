"""Keep git's repository variables out of the tests' git commands (#709).

git sets GIT_DIR and similar variables for hooks and for `rebase -x` in a
linked worktree. A test that runs git in a throwaway repository would
then write to the developer's real repository instead.
"""

import os
import subprocess

import pytest

# git's own list (git rev-parse --local-env-vars, git 2.43), used when git
# cannot print it.
FALLBACK_LOCAL_ENV_VARS = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
    "GIT_OBJECT_DIRECTORY",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_GRAFT_FILE",
    "GIT_INDEX_FILE",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE",
    "GIT_PREFIX",
    "GIT_SHALLOW_FILE",
    "GIT_COMMON_DIR",
)


def _local_env_vars() -> tuple[str, ...]:
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--local-env-vars"],
            capture_output=True,
            text=True,
            check=True,
            env=env,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return FALLBACK_LOCAL_ENV_VARS
    names = tuple(result.stdout.split())
    return names or FALLBACK_LOCAL_ENV_VARS


# Computed once, when the tests start.
LOCAL_ENV_VARS = _local_env_vars()


def clear_git_repository_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every git repository variable from the environment."""
    for name in LOCAL_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
