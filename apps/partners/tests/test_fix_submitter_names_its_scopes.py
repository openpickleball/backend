"""A scope added to ``Scope`` reaches no approved application by itself
(#678).

The submitter Scope Set was built from the whole ``Scope`` enum, so a new
scope joined every approved submitter application without a review. This
runs the scopes module's own source with one more scope and checks that no
Scope Set holds it.
"""

from pathlib import Path
from types import ModuleType

from apps.partners import scopes

_LAST_SCOPE = '    WEBHOOKS_MANAGE = "webhooks:manage"\n'
_NEW_SCOPE = '    MADE_UP = "made_up:read"\n'


def _with_a_new_scope() -> ModuleType:
    """The scopes module, as if ``Scope`` had one more member."""
    assert scopes.__file__ is not None
    source = Path(scopes.__file__).read_text(encoding="utf-8")
    assert source.count(_LAST_SCOPE) == 1
    module = ModuleType("scopes_with_a_new_scope")
    exec(source.replace(_LAST_SCOPE, _LAST_SCOPE + _NEW_SCOPE), module.__dict__)  # noqa: S102 - runs this repository's own module
    return module


def test_a_new_scope_joins_no_scope_set() -> None:
    module = _with_a_new_scope()
    new_scope = module.Scope("made_up:read")

    holders = [name for name, held in module.SCOPE_SETS.items() if new_scope in held]

    assert holders == []
