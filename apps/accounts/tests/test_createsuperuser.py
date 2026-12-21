from collections.abc import Iterable
from io import StringIO
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command

pytestmark = pytest.mark.django_db

PASSWORD = "correct-horse-battery-staple-42"
COMMAND = "django.contrib.auth.management.commands.createsuperuser"


class FakeTTY(StringIO):
    def isatty(self) -> bool:
        return True


def run_interactive(answers: Iterable[str]) -> tuple[list[str], str]:
    """Run createsuperuser interactively, answering prompts in order.

    Return the list of prompts shown and the captured stderr.
    """
    prompts: list[str] = []
    remaining = iter(answers)

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(remaining)

    def fake_getpass(prompt: str = "Password: ", stream: object = None) -> str:
        prompts.append(prompt)
        return PASSWORD

    stdout, stderr = StringIO(), StringIO()
    with (
        mock.patch(f"{COMMAND}.input", fake_input, create=True),
        mock.patch(f"{COMMAND}.getpass.getpass", fake_getpass),
    ):
        call_command(
            "createsuperuser",
            interactive=True,
            stdin=FakeTTY(),
            stdout=stdout,
            stderr=stderr,
        )
    return prompts, stderr.getvalue()


def test_prompts_for_email_and_never_username() -> None:
    prompts, _ = run_interactive(["Admin@Example.org"])
    assert prompts[0].startswith("Email address"), prompts
    for prompt in prompts:
        assert "username" not in prompt.lower()
    user = get_user_model().objects.get()
    assert user.email == "admin@example.org"
    assert user.is_superuser
    assert user.check_password(PASSWORD)


def test_duplicate_case_variant_is_rejected_then_reprompted() -> None:
    User = get_user_model()
    User.objects.create_superuser("admin@example.org", password=PASSWORD)
    prompts, stderr = run_interactive(["ADMIN@example.org", "second.admin@example.org"])
    assert "already taken" in stderr
    assert [p for p in prompts if p.startswith("Email address")] == [
        "Email address: ",
        "Email address: ",
    ]
    assert sorted(User.objects.values_list("email", flat=True)) == [
        "admin@example.org",
        "second.admin@example.org",
    ]
