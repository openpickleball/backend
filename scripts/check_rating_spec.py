"""Check the recorded rating specs against the tags in rating-spec.

Every stored rating names the spec it follows, for good (ADR 0181).
`PUBLISHED_SPECS` records each spec that `OPEN_RATING_SPEC_VERSION` may
name, and two checks keep it true:

- A required test ties the setting, the installed engine, and its
  parameter set to this record (`apps/ratings/tests/test_services.py`).
  It needs no network.
- This script ties the record to the real tags. CI runs it daily, on
  every push to main, and on pull requests that change it
  (`.github/workflows/rating-spec.yml`). It does not read the settings.

Run it locally with:

    python3 scripts/check_rating_spec.py

It uses the standard library and git only. It exits with:

- 0 when every spec's tag names the recorded commit,
- 1 when a tag is missing or names another commit,
- 2 when no tag is known to be wrong but one could not be read.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass

REPOSITORY = "https://github.com/openpickleball/rating-spec"
TIMEOUT_SECONDS = 20
TRIES = 3
WAIT_SECONDS = 3


@dataclass(frozen=True)
class PublishedSpec:
    """What a published spec names, copied from its file at its tag."""

    commit: str
    engine_version: str
    parameter_set: str
    parameter_fingerprint: str


# By tag name. A published spec never changes, so add entries and leave the
# old ones (docs/engine.md, "The rating spec version").
PUBLISHED_SPECS: dict[str, PublishedSpec] = {
    "pilot-1": PublishedSpec(
        commit="c9e4927b46c05e8134c862d8b42a0fc4f6e0a065",
        engine_version="1.2.0",
        parameter_set="v2",
        parameter_fingerprint="90cd033631e6dc04",
    ),
}


class UnreadableError(Exception):
    """The tags could not be read."""


def _ls_remote(*refs: str) -> str:
    """What git prints for these refs, with a few tries."""
    for attempt in range(1, TRIES + 1):
        try:
            return subprocess.run(  # noqa: S603 - a fixed command, no shell
                ["git", "ls-remote", REPOSITORY, *refs],  # noqa: S607 - the runner's own git
                check=True,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_SECONDS,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            ).stdout
        except (OSError, subprocess.SubprocessError) as error:
            if attempt == TRIES:
                reason = getattr(error, "stderr", None) or error
                raise UnreadableError(
                    f"no answer after {TRIES} tries: {str(reason).strip()}"
                ) from None
            time.sleep(WAIT_SECONDS)
    raise AssertionError("unreachable")


def tag_commit(tag: str) -> str | None:
    """The commit a tag names, or None when there is no such tag."""
    ref = f"refs/tags/{tag}"
    peeled = f"{ref}^{{}}"
    found: dict[str, str] = {}
    for line in _ls_remote(ref, peeled).splitlines():
        commit, _, name = line.partition("\t")
        found[name] = commit
    # Only an annotated tag has a peeled ref. Its plain ref names the tag
    # object, not the commit.
    return found.get(peeled) or found.get(ref)


def main() -> int:
    """Check every recorded spec, report each, and return the exit code."""
    wrong = unreadable = False
    for tag, spec in PUBLISHED_SPECS.items():
        try:
            commit = tag_commit(tag)
        except UnreadableError as error:
            unreadable = True
            print(f"Could not read the tag {tag}: {error}", file=sys.stderr)
            continue
        if commit == spec.commit:
            print(f"{tag} is published at {commit}.")
            continue
        wrong = True
        if commit is None:
            print(f"Wrong: {REPOSITORY} has no tag {tag}.", file=sys.stderr)
        else:
            print(
                f"Wrong: the tag {tag} names {commit}, not {spec.commit}.",
                file=sys.stderr,
            )
    if wrong:
        return 1
    return 2 if unreadable else 0


if __name__ == "__main__":
    sys.exit(main())
