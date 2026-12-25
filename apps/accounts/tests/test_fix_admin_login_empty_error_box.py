"""The admin's login page shows no empty error box (issue #466).

The box for errors starts ``hidden``, but Django's admin stylesheet gives
its class ``display: block``, which beats the attribute, so the page showed
an empty red box before any error. A stylesheet the page links must hide it
while it has the attribute. No inline style: the CSP refuses it. Made-up
data only.
"""

import re
from pathlib import Path

import pytest
from django.contrib.staticfiles import finders
from django.templatetags.static import static
from django.test import Client
from django.urls import reverse

pytestmark = pytest.mark.django_db

HIDES_THE_BOX = re.compile(
    r"#open-admin-error\[hidden\]\s*\{[^}]*display:\s*none\s*;?[^}]*\}"
)


def test_a_linked_stylesheet_hides_the_box_until_there_is_an_error() -> None:
    page = Client().get(reverse("admin:login")).content.decode()
    box = re.search(r'<p [^>]*id="open-admin-error"[^>]*>', page)
    assert box is not None
    assert " hidden" in box.group(0)
    # Read out when an error appears.
    assert 'role="alert"' in box.group(0)
    assert " style=" not in page

    sheets = ""
    for href in re.findall(r'<link rel="stylesheet" href="([^"]+)"', page):
        found = finders.find(href.removeprefix(static("")))
        assert isinstance(found, str), href
        sheets += Path(found).read_text()

    assert HIDES_THE_BOX.search(sheets)
