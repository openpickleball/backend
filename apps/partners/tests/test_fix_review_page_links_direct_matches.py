"""An app review's page leads to the matches it is about (#560).

The match admin has no submitter filter, so a moderator could not find the
application's direct matches. The page links the match list, filtered to
them, for a viewer who may view matches. Made-up data only.
"""

import html
import re

import pytest
from django.contrib.auth.models import Group, Permission
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match
from apps.matches.permissions import MODERATOR_GROUP
from apps.matches.tests.factories import MatchFactory, direct_application
from apps.partners.models import ApplicationReview, PartnerApplication

pytestmark = pytest.mark.django_db


def _direct(application: PartnerApplication) -> Match:
    match: Match = MatchFactory.create(
        direct=True, submitted_by_application=application
    )
    return match


def _field(viewer: User, review: ApplicationReview) -> tuple[Client, str]:
    """The viewer's client and the "Direct matches" field of the page."""
    client = Client()
    client.force_login(viewer)
    response = client.get(
        reverse("admin:partners_applicationreview_change", args=[review.pk])
    )
    assert response.status_code == 200
    found = re.search(
        r'field-direct_matches.*?<div class="readonly">(.*?)</div>',
        response.content.decode(),
        re.DOTALL,
    )
    assert found, "the page has no Direct matches field"
    return client, found.group(1).strip()


def test_a_moderator_follows_the_link_to_the_direct_matches_only() -> None:
    application = direct_application()
    direct = _direct(application)
    of_an_event = MatchFactory.create(
        by_application=True,
        submitted_by_application=application,
        event=EventFactory.create(organizer=verified_organizer()),
    )
    of_another = _direct(direct_application())
    review = ApplicationReview.objects.create(application=application, flag_count=3)
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))

    client, field = _field(moderator, review)
    link = re.search(r'<a href="([^"]+)"', field)
    assert link
    response = client.get(html.unescape(link.group(1)))

    assert response.status_code == 200
    listing = response.content.decode()
    assert direct.public_code in listing
    assert of_an_event.public_code not in listing
    assert of_another.public_code not in listing


def test_a_viewer_who_may_not_view_matches_gets_no_link() -> None:
    review = ApplicationReview.objects.create(
        application=direct_application(), flag_count=3
    )
    viewer: User = UserFactory.create(is_staff=True)
    viewer.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="partners", codename="view_applicationreview"
        )
    )

    _client, field = _field(viewer, review)

    assert field == "-"
