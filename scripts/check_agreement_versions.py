"""Check the agreement versions in settings against openpb.org.

Signup records the version of the Terms of Service and the Privacy Policy
in settings as the one the player accepted (ADR 0026), so the defaults
must be the versions openpb.org shows. CI runs this daily, on every push
to main, and on pull requests that change the settings or this check
(`.github/workflows/agreement-versions.yml`). Run it locally with:

    python3 scripts/check_agreement_versions.py

It uses the standard library only and needs no settings variables: it
reads the defaults from the text of `config/settings.py`, never by
importing it. It ignores the environment on purpose, so a value set there
cannot hide a difference. It refuses a default that the file also assigns
in another plain form (annotated, augmented, unpacked, a walrus, a loop,
or `del`). It cannot see a value set at run time any other way, such as
by an import, a definition, or `globals()`. It exits with:

- 0 when both defaults are the published versions,
- 1 when a default is higher or lower than the published version,
- 2 when no version is out of step but one could not be read, such as
  when the site is down or its layout changed.
"""

from __future__ import annotations

import ast
import http.client
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
SETTINGS_FILE = BASE_DIR / "config" / "settings.py"

SITE = "openpb.org"
USER_AGENT = "open-agreement-check"
TIMEOUT_SECONDS = 10
TRIES = 3
WAIT_SECONDS = 3
MAX_BYTES = 2_000_000

# The line under each page's title, such as
# "Version 3 · Effective January 5, 2026". The agreements use the word
# "version" in their text too, so the whole form has to match.
VERSION_LINE = re.compile(r"\bVersion ([1-9][0-9]{0,6}) · Effective\b")


class UnreadableError(Exception):
    """A version could not be read, from the settings file or from a page."""


@dataclass(frozen=True)
class Agreement:
    """A legal agreement: its setting and the page that publishes it."""

    setting: str
    url: str


AGREEMENTS = (
    Agreement("TERMS_OF_SERVICE_VERSION", f"https://{SITE}/terms/"),
    Agreement("PRIVACY_POLICY_VERSION", f"https://{SITE}/privacy/"),
)


class _TextParser(HTMLParser):
    """Collects the text of a page, without scripts and styles."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._hidden = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._hidden = tag in ("script", "style")

    def handle_endtag(self, tag: str) -> None:
        self._hidden = False

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def _default(tree: ast.Module, name: str) -> int:
    """The default in the one line ``NAME = _version("NAME", <number>)``.

    Read from the source text, so the environment is ignored. Any other
    plain assignment to the name that the parser shows as a store or a
    delete (annotated, augmented, unpacked, a walrus, a loop, ``del``)
    makes the default unreadable. A value set any other way at run time,
    such as by an import, a definition, or ``globals()``, is not seen.
    """
    bindings = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Name)
        and node.id == name
        and isinstance(node.ctx, ast.Store | ast.Del)
    ]
    assignments = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and node.targets[0] in bindings
    ]
    match bindings, assignments:
        case (
            [_],
            [
                ast.Assign(
                    targets=[ast.Name()],
                    value=ast.Call(
                        func=ast.Name(id="_version"),
                        args=[
                            ast.Constant(value=str(setting)),
                            ast.Constant(value=default),
                        ],
                        keywords=[],
                    ),
                )
            ],
        ) if setting == name and type(default) is int:
            return default
    raise UnreadableError(
        f'config/settings.py does not set {name} once, as _version("{name}", <number>)'
    )


def default_versions(source: str) -> dict[str, int]:
    """Each agreement's default version, by setting, from the settings' source."""
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        raise UnreadableError(f"config/settings.py does not parse: {error}") from None
    return {
        agreement.setting: _default(tree, agreement.setting) for agreement in AGREEMENTS
    }


def published_version(page: str) -> int:
    """The version a published page shows under its title."""
    parser = _TextParser()
    parser.feed(page)
    parser.close()
    # split() also splits on the no-break space.
    text = " ".join(" ".join(parser.parts).split())
    versions = VERSION_LINE.findall(text)
    if len(versions) != 1:
        raise UnreadableError(
            f'the page shows {len(versions)} lines like "Version 3 · Effective '
            '...", not exactly one, so its layout may have changed'
        )
    return int(versions[0])


def _open(url: str) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310 - url is one of the fixed https addresses in AGREEMENTS
    return urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS)  # noqa: S310 - the same fixed https address


def _read(url: str) -> bytes:
    """The page's body, with a few tries when the site does not answer."""
    for attempt in range(1, TRIES + 1):
        try:
            with _open(url) as response:
                final = urllib.parse.urlsplit(response.geturl())
                if (final.scheme, final.hostname) != ("https", SITE):
                    raise UnreadableError(f"a redirect led away from https://{SITE}")
                body: bytes = response.read(MAX_BYTES + 1)
                return body
        except (OSError, http.client.HTTPException) as error:
            if attempt == TRIES:
                if isinstance(error, urllib.error.HTTPError):
                    message = (
                        f"the site answered HTTP {error.code} on each of {TRIES} tries"
                    )
                else:
                    message = f"no answer after {TRIES} tries: {error}"
                raise UnreadableError(message) from None
            time.sleep(WAIT_SECONDS)
    raise AssertionError("unreachable")


def fetch(url: str) -> str:
    """The HTML of a published page."""
    body = _read(url)
    if len(body) > MAX_BYTES:
        raise UnreadableError(f"the page is larger than {MAX_BYTES} bytes")
    return body.decode("utf-8", errors="replace")


def _out_of_step(agreement: Agreement, default: int, published: int) -> str:
    message = (
        f"Out of step: {agreement.setting} is {default} in config/settings.py, "
        f"but {agreement.url} shows version {published}."
    )
    if default < published:
        return (
            f"{message} Raise the default, and the numbers in "
            "docs/environment-variables.md, "
            "ADR 0026, and the tests."
        )
    return (
        f"{message} Publish version {default}, or lower the default. A page "
        "published in the last day may still be cached."
    )


def main() -> int:
    """Compare both agreements, report each, and return the exit code."""
    try:
        defaults = default_versions(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, UnreadableError) as error:
        print(f"Could not read the default versions: {error}", file=sys.stderr)
        return 2

    out_of_step = unreadable = False
    for agreement in AGREEMENTS:
        default = defaults[agreement.setting]
        try:
            published = published_version(fetch(agreement.url))
        except UnreadableError as error:
            unreadable = True
            print(
                f"Could not read the version at {agreement.url}: {error}.",
                file=sys.stderr,
            )
            continue
        if default == published:
            print(f"{agreement.setting} is {default}, as {agreement.url} shows.")
        else:
            out_of_step = True
            print(_out_of_step(agreement, default, published), file=sys.stderr)
    if out_of_step:
        return 1
    return 2 if unreadable else 0


if __name__ == "__main__":
    sys.exit(main())
