"""The chart demo in the admin (#805): DEBUG only, made-up data only.

It opens under the same rules as every other admin page.
"""

import re
from collections import Counter
from typing import TYPE_CHECKING, Any

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.charts.demo import demo
from apps.charts.tests.test_tags import elements

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db


@pytest.fixture
def page(settings: Any) -> str:
    settings.DEBUG = True
    return reverse("admin:charts_demo")


@pytest.fixture
def staff_client(client: Client) -> Client:
    account: _User = UserFactory.create(is_staff=True)
    client.force_login(account)
    return client


def test_the_page_shows_every_component(page: str, staff_client: Client) -> None:
    response = staff_client.get(page)
    assert response.status_code == 200
    names = {template.name for template in response.templates}
    assert names >= {
        "charts/head.html",
        "charts/plotted.html",
        "charts/number_tile.html",
        "charts/status_tile.html",
        "charts/meter.html",
        "charts/heatmap.html",
        "charts/category_heatmap.html",
        "charts/timeline.html",
    }
    html = response.content.decode()
    kinds = set(re.findall(r'"kind": "([a-z]+)"', html))
    assert kinds == {"line", "area", "bars", "ranking", "sparkline"}
    assert ">No data yet<" in html
    assert ">unavailable<" in html
    assert "no-store" in response["Cache-Control"]


def test_the_page_has_no_inline_code(page: str, staff_client: Client) -> None:
    for name, attrs in elements(staff_client.get(page).content.decode()):
        assert name != "style"
        if name == "script" and attrs.get("type") != "application/json":
            assert attrs["src"].startswith("/static/")  # type: ignore[union-attr]
        assert "style" not in attrs
        assert not [attr for attr in attrs if attr.startswith("on")]


def test_every_id_on_the_page_is_unique(page: str, staff_client: Client) -> None:
    html = staff_client.get(page).content.decode()
    ids = Counter(attrs["id"] for _, attrs in elements(html) if "id" in attrs)
    assert [name for name, count in ids.items() if count > 1] == []


def test_a_step_moves_the_data_the_same_way_each_time() -> None:
    assert demo(1) == demo(1)
    assert demo(1) != demo(2)


@pytest.mark.parametrize("step", ["x", "-1", "99999999999999999999", "\u00b2", ""])
def test_a_bad_step_shows_the_first_page(
    page: str, staff_client: Client, step: str
) -> None:
    response = staff_client.get(page, {"step": step})
    assert response.status_code == 200
    assert response.context["step"] == 0


def test_the_page_is_not_there_with_debug_off(
    page: str, staff_client: Client, settings: Any
) -> None:
    settings.DEBUG = False
    assert staff_client.get(page).status_code == 404


def test_the_page_takes_get_and_head_only(page: str, staff_client: Client) -> None:
    assert staff_client.head(page).status_code == 200
    assert staff_client.post(page).status_code == 405


def test_the_page_opens_to_staff_only(page: str, client: Client) -> None:
    assert client.get(page).status_code == 302
    account: _User = UserFactory.create(is_staff=False)
    client.force_login(account)
    assert client.get(page).status_code == 404


def test_other_admin_pages_do_not_load_the_library(staff_client: Client) -> None:
    assert "chartjs" not in staff_client.get(reverse("admin:index")).content.decode()
