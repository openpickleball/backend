"""The app review list links each review's own page (#560).

Django links the first column to the row's page. That column was itself a
link to the application, and a link inside a link is not HTML: a browser
closes the outer one at once, so nothing on the list led to the review.
Made-up data only.
"""

from html.parser import HTMLParser

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.matches.permissions import MODERATOR_GROUP
from apps.matches.tests.factories import direct_application
from apps.partners.models import ApplicationReview

pytestmark = pytest.mark.django_db


class _Links(HTMLParser):
    """Each link's address and the text a browser makes clickable: a link
    that starts inside another one ends it."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[str, str]] = []
        self._open = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self.found.append((dict(attrs).get("href") or "", ""))
            self._open = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._open = False

    def handle_data(self, data: str) -> None:
        if self._open:
            href, text = self.found[-1]
            self.found[-1] = (href, text + data.strip())


def test_the_list_links_the_review_and_apart_from_it_the_application() -> None:
    application = direct_application()
    review = ApplicationReview.objects.create(application=application, flag_count=3)
    moderator = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    client = Client()
    client.force_login(moderator)

    response = client.get(reverse("admin:partners_applicationreview_changelist"))

    links = _Links()
    links.feed(response.content.decode())
    review_url = reverse("admin:partners_applicationreview_change", args=[review.pk])
    application_url = reverse(
        "admin:partners_partnerapplication_change", args=[application.pk]
    )
    texts = dict(links.found)
    assert texts[review_url] not in ("", application.client_id)
    assert texts[application_url] == application.client_id
    assert client.get(review_url).status_code == 200
