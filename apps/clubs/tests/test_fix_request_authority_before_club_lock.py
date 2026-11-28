"""``request_verification`` checks the actor's admin authority before it
holds any Club row (#372 review): a non-admin gets ``NotFound``, never
``UnknownClub``, and locks no Club. Made-up data only."""

import pytest
from allauth.account.models import EmailAddress

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs import self_service
from apps.clubs.self_service import NotFound, request_verification
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
    request_form,
)
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType

pytestmark = pytest.mark.django_db


def _account() -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    enroll_totp(account)
    PlayerFactory.create(account=account)
    return account


def test_a_non_admin_with_an_unknown_club_gets_not_found() -> None:
    organizer = OrganizerFactory.create()
    manager = _account()
    OrganizerMemberFactory.create(organizer=organizer, account=manager)
    unknown = PublicCodePath(CodeType.CLUB).example

    with pytest.raises(NotFound):
        request_verification(
            organizer.pk, actor=manager, form=request_form(club_codes=(unknown,))
        )


def test_a_stranger_locks_no_club(monkeypatch: pytest.MonkeyPatch) -> None:
    organizer = OrganizerFactory.create()
    club = ClubFactory.create()
    held: list[object] = []
    real = self_service._hold_clubs

    def spy(codes: tuple[str, ...]) -> list[int]:
        held.append(codes)
        return real(codes)

    monkeypatch.setattr(self_service, "_hold_clubs", spy)

    with pytest.raises(NotFound):
        request_verification(
            organizer.pk,
            actor=_account(),
            form=request_form(club_codes=(club.public_code,)),
        )

    assert held == []
