"""Unicode normalization has one entry point with a length limit (#401)."""

import ast
import random
import subprocess
import unicodedata
from pathlib import Path

import pytest

from apps.accounts.validators import normalize_email_address
from apps.matches.results_files import _name_key
from config.unicode_text import NFKC_MAX_LENGTH, nfkc

BASE_DIR = Path(__file__).resolve().parent.parent.parent
FULLWIDTH_A = "\uff21"


def test_text_at_the_limit_is_normalized() -> None:
    assert nfkc(FULLWIDTH_A * 1024) == "A" * 1024


def test_text_over_the_limit_is_returned_unchanged() -> None:
    text = FULLWIDTH_A * 1025

    assert nfkc(text) == text


def test_the_limit_leaves_room_for_every_way_to_write_an_address() -> None:
    # At most four characters compose into one, so a shorter limit could
    # leave a decomposed form of a 254 character value unnormalized.
    longest = max(
        len(unicodedata.normalize("NFD", chr(point)))
        for point in range(0x110000)
        if unicodedata.is_normalized("NFKC", chr(point))
    )

    assert longest * 254 <= NFKC_MAX_LENGTH


def _random_text(rng: random.Random) -> str:
    """Up to 1,000 characters, most of them ones NFKC or strip() changes."""
    pools: list[tuple[int, int]] = [
        (0x09, 0x20),
        (0x20, 0x7E),
        (0xA0, 0x24F),
        (0x300, 0x36F),
        (0x1100, 0x11FF),
        (0x2000, 0x206F),
        (0x3000, 0x30FF),
        (0xFB00, 0xFB4F),
        (0xFF00, 0xFFEF),
        (0x0, 0x10FFFF),
    ]
    text = "".join(
        chr(rng.randint(*rng.choice(pools))) for _ in range(rng.choice([4, 30, 1000]))
    )
    return " " * rng.randint(0, 3) + text + "\u3000" * rng.randint(0, 3)


@pytest.mark.parametrize("seed", range(5))
def test_stripping_before_normalizing_changes_no_result(seed: int) -> None:
    # The rule each caller had before the limit, written out.
    rng = random.Random(seed)  # noqa: S311 - repeatable test input, not a secret
    for _ in range(300):
        text = _random_text(rng)
        whole = unicodedata.normalize("NFKC", text)
        assert normalize_email_address(text) == "".join(
            char.lower() for char in whole.strip()
        )
        assert _name_key(text) == " ".join(whole.split()).casefold()


def _names_normalize(source: str) -> bool:
    """Whether ``source`` uses ``unicodedata.normalize``, under any name."""
    nodes = list(ast.walk(ast.parse(source)))
    modules = {
        alias.asname or alias.name
        for node in nodes
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == "unicodedata"
    }
    return any(
        (
            isinstance(node, ast.Attribute)
            and node.attr == "normalize"
            and isinstance(node.value, ast.Name)
            and node.value.id in modules
        )
        or (
            isinstance(node, ast.ImportFrom)
            and node.module == "unicodedata"
            and any(alias.name in {"normalize", "*"} for alias in node.names)
        )
        for node in nodes
    )


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("import unicodedata\nunicodedata.normalize('NFKC', x)", True),
        ("import unicodedata as u\nu.normalize('NFKC', x)", True),
        ("from unicodedata import normalize as n\nn('NFKC', x)", True),
        ("import unicodedata\nunicodedata.category(x)", False),
        ("from apps.public_ids.codes import normalize\nnormalize(x, y)", False),
    ],
)
def test_the_search_finds_every_way_to_name_it(source: str, found: bool) -> None:
    assert _names_normalize(source) is found


def test_only_this_module_calls_unicodedata_normalize() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "*.py"],
        cwd=BASE_DIR,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    callers = [
        name
        for name in tracked
        if not {"tests", "migrations"} & set(Path(name).parts)
        and (BASE_DIR / name).exists()
        and _names_normalize((BASE_DIR / name).read_text(encoding="utf-8"))
    ]

    assert callers == ["config/unicode_text.py"]
