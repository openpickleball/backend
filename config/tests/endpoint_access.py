"""Read ``docs/security/endpoint-access.md`` and list the live routes (#978).

The document has one row for each operation of the API and each other route
OPEN serves. ``test_endpoint_access.py`` compares the two. A route's name in
the document is one of:

- ``operation_id``: an operation of the NinjaAPI, hidden ones included,
- ``METHOD /path``: any other route outside the admin. ``{client}`` stands
  for both of allauth's headless clients, and ``ANY`` for every method,
- ``admin:app.Model``: every page Django makes for a registered model,
- ``admin:name``: another admin URL, by its URL name.
"""

import ast
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from allauth.headless.constants import Client
from django.conf import settings
from django.contrib import admin
from django.urls import URLPattern, URLResolver, get_resolver
from django.views.generic import RedirectView
from ninja.operation import Operation

from apps.accounts.social_views import not_served
from config.api import api
from config.test_runner import DUMMY_PROVIDER_APP

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DOCUMENT = BASE_DIR / "docs" / "security" / "endpoint-access.md"
COLUMNS = (
    "Operation",
    "Who may call it",
    "Record",
    "What ties it to the caller",
    "Tests",
)

API_ROOT = "/api/v1/"
ANY = "ANY"
CLIENTS = tuple(client.value for client in Client)
# WhiteNoise serves the static files from middleware, so no URL pattern is one.
STATIC_FILES = "GET /static/*"
WHITENOISE = "whitenoise.middleware.WhiteNoiseMiddleware"
# The pages ModelAdmin.get_urls() makes for every model.
MODEL_PAGES = ("changelist", "add", "history", "delete", "change")
# Only the tests install allauth's dummy provider (config/test_runner.py).
DUMMY_PROVIDER = f"/_allauth/accounts/{DUMMY_PROVIDER_APP.rpartition('.')[2]}/"


@dataclass(frozen=True)
class Row:
    """One row of the document."""

    name: str
    who: str
    record: str
    tie: str
    tests: tuple[str, ...]


def read_rows(text: str) -> list[Row]:
    """Every table row of the document, header rows left out."""
    rows = []
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if tuple(cells) == COLUMNS or set("".join(cells)) == {"-"}:
            continue
        if len(cells) != len(COLUMNS):
            raise ValueError(f"Not {len(COLUMNS)} cells: {line}")
        name, who, record, tie, tests = cells
        rows.append(
            Row(
                name=name.strip("`"),
                who=who,
                record=record,
                tie=tie,
                tests=tuple(re.findall(r"`([^`]+)`", tests)),
            )
        )
    return rows


def expand(name: str) -> tuple[str, ...]:
    """The routes a row's name stands for: one for each headless client."""
    if "{client}" not in name:
        return (name,)
    return tuple(name.replace("{client}", client) for client in CLIENTS)


def unlisted(names: Iterable[str], live: Iterable[str]) -> list[str]:
    """The live routes that no name covers."""
    covered = {route for name in names for route in expand(name)}
    paths = {route.partition(" ")[2] for route in covered if " " in route}
    return sorted(
        route
        for route in live
        if route not in covered
        and not (route.startswith(f"{ANY} ") and route.partition(" ")[2] in paths)
    )


def not_live(names: Iterable[str], live: Iterable[str]) -> list[str]:
    """The names that cover a route which is not live."""
    routes = set(live)
    any_method = {r.partition(" ")[2] for r in routes if r.startswith(f"{ANY} ")}
    return sorted(
        name
        for name in names
        if any(
            route not in routes and route.partition(" ")[2] not in any_method
            for route in expand(name)
        )
    )


def _test_names(body: list[ast.stmt]) -> set[str]:
    return {
        node.name
        for node in body
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    }


@cache
def _tests_in(path: Path) -> frozenset[str]:
    """The names of the test functions in a module, by ``Class::name`` in a class."""
    if not path.is_file():
        return frozenset()
    tree = ast.parse(path.read_text())
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            names |= {f"{node.name}::{name}" for name in _test_names(node.body)}
    return frozenset(names | _test_names(tree.body))


def is_a_test(test: str) -> bool:
    """Whether ``path/to/test_module.py::test_name`` names a test."""
    path, _, name = test.partition("::")
    return name in _tests_in(BASE_DIR / path)


# The live routes.


@dataclass(frozen=True)
class ApiOperation:
    """One operation of the API and its address, as ``/api/v1/clubs/{code}``."""

    operation: Operation
    path: str


def api_operations() -> dict[str, ApiOperation]:
    """Every operation of the API by its ID, the ones hidden from its document
    included."""
    return {
        str(operation.operation_id): ApiOperation(
            operation, _joined(API_ROOT, bound_router.prefix, path)
        )
        for bound_router in api._get_bound_routers()
        for path, path_view in bound_router.path_operations.items()
        for operation in path_view.operations
    }


def _joined(*parts: str) -> str:
    """A route from its parts, joined as ninja joins a router's prefix and path."""
    return re.sub(r"/+", "/", "/".join(part for part in parts if part))


def _patterns(
    patterns: Iterable[URLPattern | URLResolver], prefix: str = "/"
) -> Iterator[tuple[str, URLPattern]]:
    for pattern in patterns:
        route = f"{prefix}{pattern.pattern}"
        if isinstance(pattern, URLPattern):
            yield re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", route), pattern
        elif pattern.namespace not in {admin.site.name, api.urls_namespace}:
            yield from _patterns(pattern.url_patterns, route)


def http_routes() -> set[str]:
    """Every route outside the admin and the API, as ``METHOD /path``.

    A view that is not a class does not say which methods it answers, so its
    route is ``ANY``. The first pattern at a path is the one Django serves.
    """
    routes: set[str] = set()
    seen: set[str] = set()
    for path, pattern in _patterns(get_resolver().url_patterns):
        if path in seen or path.startswith(DUMMY_PROVIDER):
            continue
        seen.add(path)
        view = getattr(pattern.callback, "view_class", None)
        if view is None:
            routes.add(f"{ANY} {path}")
            continue
        routes |= {
            f"{method.upper()} {path}"
            for method in view.http_method_names
            if method not in {"head", "options"} and hasattr(view, method)
        }
    if WHITENOISE in settings.MIDDLEWARE:
        routes.add(STATIC_FILES)
    return routes


def not_served_paths() -> set[str]:
    """The paths whose view is ``not_served``, a 404 whatever the method."""
    first: dict[str, URLPattern] = {}
    for path, pattern in _patterns(get_resolver().url_patterns):
        first.setdefault(path, pattern)
    return {path for path, pattern in first.items() if pattern.callback is not_served}


def admin_routes() -> set[str]:
    """Every registered model, and every other URL of the admin by its name."""
    models = {model._meta for model in admin.site._registry}
    pages = {
        f"{meta.app_label}_{meta.model_name}_{page}"
        for meta in models
        for page in MODEL_PAGES
    }
    routes = {f"admin:{meta.label}" for meta in models}
    for path, pattern in _patterns(admin.site.get_urls()):
        if pattern.name in pages:
            continue
        if pattern.name is None:
            # Django's redirect from a model's old change address, and the
            # catch-all that answers 404, show nothing of their own.
            view = getattr(pattern.callback, "view_class", pattern.callback)
            if view is RedirectView or view.__name__ == "catch_all_view":
                continue
            routes.add(f"admin:{path}")
            continue
        routes.add(f"admin:{pattern.name}")
    return routes


def live_routes() -> set[str]:
    """Every route the document must have a row for."""
    return set(api_operations()) | http_routes() | admin_routes()
