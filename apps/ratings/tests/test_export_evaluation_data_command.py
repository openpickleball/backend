"""The ``export_evaluation_data`` command (#789). Made-up data only.

Who may run it, what it refuses, its Audit Event, and the files it writes.
``test_evaluation_export`` covers the rows, ``test_evaluation_chains`` the
counts, and ``test_evaluation_export_snapshot`` the one snapshot, which a
test inside a transaction cannot take.
"""

import hashlib
import json
import logging
import os
import re
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from django.conf import settings as django_settings
from django.core.management import CommandError, call_command
from django.db import OperationalError, connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.accounts.agreements import record_acceptance
from apps.accounts.deletion import delete_account
from apps.accounts.models import Agreement, AgreementAcceptance
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat, MatchStatus, Team
from apps.matches.tests.repeat_builders import S1, S2, confirm_report, report
from apps.matches.workflow import dispute_match
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.players.underage import remove_underage_player
from apps.ratings import evaluation_export
from apps.ratings.evaluation_export import _delete_by
from apps.ratings.tests.builders import saved_match

if TYPE_CHECKING:
    from django.contrib.auth.models import _User
    from pytest_django.fixtures import Settings

pytestmark = pytest.mark.django_db

POLICY = 40
KEY = "ab" * 32
NOW = datetime(2026, 12, 21, 12, 0, 30, tzinfo=UTC)
RUN = "2026-12-21T03:30:00+00:00"
SCORE = (
    "--window-start",
    "2026-02-01",
    "--stopping-date",
    "2026-12-20",
    "--expiry-run",
    RUN,
)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    """Sets the database's time, and lets the export run in the test's own
    transaction, where Postgres refuses a new isolation level."""

    def set_to(now: datetime) -> None:
        monkeypatch.setattr(evaluation_export, "_database_time", lambda: now)

    monkeypatch.setattr(evaluation_export, "_read_one_snapshot", lambda: None)
    set_to(NOW)
    return set_to


@pytest.fixture
def players(
    clock: Callable[[datetime], None],
    monkeypatch: pytest.MonkeyPatch,
    settings: "Settings",
) -> list[Player]:
    """Two counted matches of four players who accepted the made-up policy
    version."""
    monkeypatch.setattr(evaluation_export, "MIN_PRIVACY_VERSION", POLICY)
    settings.PRIVACY_POLICY_VERSION = POLICY
    made: list[Player] = [PlayerFactory.create() for _ in range(4)]
    event = EventFactory.create()
    for a, b in (made[:2], made[2:]):
        saved_match(
            match_format=MatchFormat.SINGLES,
            players={Team.A: [a], Team.B: [b]},
            event=event,
            submitted_by_user=a.account,
        )
    return made


@pytest.fixture
def runner() -> "_User":
    account: _User = UserFactory.create(is_staff=True, is_superuser=True)
    return account


class _Terminal(StringIO):
    """Standard input that is a terminal, with a line waiting in it."""

    def isatty(self) -> bool:
        return True


def _run(
    runner: object,
    output: Path,
    *options: str,
    purpose: str = "count",
    key: str = KEY,
    stdin: type[StringIO] = StringIO,
) -> str:
    out = StringIO()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("sys.stdin", stdin(f"{key}\n"))
        call_command(
            "export_evaluation_data",
            "--run-by",
            str(getattr(runner, "pk", runner)),
            "--purpose",
            purpose,
            "--output-dir",
            str(output),
            *options,
            stdout=out,
        )
    return out.getvalue()


def _events() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=AuditAction.EVALUATION_EXPORT))


def _assert_refused(
    runner: object, output: Path, words: str, *options: str, **kwargs: Any
) -> None:
    before = set(output.parent.iterdir()) if output.parent.is_dir() else set()
    with pytest.raises(CommandError, match=words) as caught:
        _run(runner, output, *options, **kwargs)
    # Fixed text: never a path, a date, or a code.
    assert not re.search(r"\d{4}-|/tmp|P-[0-9A-Z]{4}", str(caught.value))
    if output.parent.is_dir():
        assert set(output.parent.iterdir()) == before
    assert _events() == []


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# The files, the output, and the Audit Event


@pytest.mark.parametrize("purpose", ["count", "lock"])
def test_a_count_or_a_lock_writes_only_the_matches(
    purpose: str,
    players: list[Player],
    runner: "_User",
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    output = tmp_path / "export"

    with caplog.at_level(logging.DEBUG):
        printed = _run(runner, output, purpose=purpose)

    assert [path.name for path in output.iterdir()] == ["matches.csv"]
    matches = output / "matches.csv"
    assert len(matches.read_text().splitlines()) == 3
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert stat.S_IMODE(matches.stat().st_mode) == 0o600
    assert printed.splitlines() == [
        "Matches exported: 2",
        "Different players in them: 4",
        "Counted matches left out: 0",
    ]
    [event] = _events()
    assert event.actor_user_id == runner.pk
    assert event.target == runner
    assert (event.before, event.reason) == (None, "")
    assert event.after is not None
    export = event.after.pop("export")
    assert re.fullmatch("[0-9a-f]{32}", export)
    assert event.after == {
        "purpose": purpose,
        "matches": 2,
        "matches_sha256": _sha256(matches),
        "delete_by": "2028-06-21",
    }
    assert [r for r in caplog.records if r.name.startswith("apps.ratings")] == []
    assert KEY not in printed + caplog.text


@pytest.mark.parametrize("purpose", ["count", "lock"])
def test_a_count_or_a_lock_never_reads_an_estimate(
    purpose: str, players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    with CaptureQueriesContext(connection) as captured:
        _run(runner, tmp_path / "export", purpose=purpose)

    assert captured.captured_queries
    assert not [
        query
        for query in captured.captured_queries
        if "estimated_rating" in query["sql"]
    ]


def test_a_scoring_export_also_writes_the_chain_counts_and_the_estimates(
    players: list[Player],
    runner: "_User",
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    estimated: Player = PlayerFactory.create(estimated_rating=Decimal("4.5"))
    saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [estimated], Team.B: [players[0]]},
        event=EventFactory.create(),
        submitted_by_user=players[0].account,
    )
    dispute_match(
        confirm_report(report(players, S1), players), actor=players[0].account
    )
    output = tmp_path / "export"

    with caplog.at_level(logging.DEBUG):
        printed = _run(runner, output, *SCORE, purpose="score")

    assert {path.name for path in output.iterdir()} == {
        "matches.csv",
        "window_counts.json",
        "estimates.csv",
    }
    assert {stat.S_IMODE(path.stat().st_mode) for path in output.iterdir()} == {0o600}
    assert (output / "estimates.csv").read_bytes() == (
        f"player,estimated_rating\n{estimated.public_code},4.50\n".encode()
    )
    counts = json.loads((output / "window_counts.json").read_text())
    assert counts["matches_sha256"] == _sha256(output / "matches.csv")
    assert counts["withheld_sha256"] is None
    assert counts["exported_at"] == "2026-12-21T12:00:30+00:00"
    assert (counts["window_start"], counts["stopping_date"]) == (
        "2026-02-01",
        "2026-12-20",
    )
    assert counts["expiry_runs"] == [RUN]
    assert counts["withheld_window_chains"] == [{"state": "disputed", "chains": 1}]
    [event] = _events()
    assert event.after is not None
    assert set(event.after) == {
        "export",
        "purpose",
        "matches",
        "matches_sha256",
        "window_counts_sha256",
        "estimates_sha256",
        "delete_by",
    }
    assert event.after["estimates_sha256"] == _sha256(output / "estimates.csv")
    assert event.after["window_counts_sha256"] == _sha256(output / "window_counts.json")
    assert printed.splitlines() == [
        "Matches exported: 3",
        "Different players in them: 5",
        "Counted matches left out: 0",
        "Estimated ratings exported: 1",
        "Chains withheld: 1",
        "Chains never confirmed: 0",
        "Chains corrected and counted: 0",
        "Chains disputed and not counted: 1",
        "Matches overdue for the daily expiry: 0",
    ]
    assert [r for r in caplog.records if r.name.startswith("apps.ratings")] == []
    assert str(estimated.public_code) not in printed


def test_a_scoring_export_with_no_estimate_writes_only_the_header(
    players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    printed = _run(runner, tmp_path / "export", *SCORE, purpose="score")

    text = (tmp_path / "export" / "estimates.csv").read_text()
    assert text == "player,estimated_rating\n"
    assert "Estimated ratings exported: 0" in printed.splitlines()


def test_a_player_removed_for_being_under_13_is_in_no_file(
    players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    child = players[0]
    confirm_report(report(players, S1), players)
    dispute_match(
        confirm_report(report(players, S2), players), actor=players[2].account
    )
    sent = saved_match(event=EventFactory.create(), submitted_by_user=child.account)[0]
    remove_underage_player(child, moderator=runner)
    output = tmp_path / "export"

    printed = _run(runner, output, *SCORE, purpose="score")

    text = (output / "matches.csv").read_text()
    assert str(child.public_code) not in text
    [row] = [line for line in text.splitlines() if str(sent.public_code) in line]
    assert re.search(r"\bS-[0-9a-f]{32}\b", row)
    counts = json.loads((output / "window_counts.json").read_text())
    assert counts["withheld_window_chains"] == []
    assert "Counted matches left out: 1" in printed


def test_two_exports_of_one_ledger_have_the_same_matches(
    players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    _run(runner, tmp_path / "one")
    _run(runner, tmp_path / "two", key=KEY.upper())

    one, two = (tmp_path / name / "matches.csv" for name in ("one", "two"))
    assert one.read_bytes() == two.read_bytes()
    first, second = _events()
    assert first.after is not None
    assert second.after is not None
    assert first.after["export"] != second.after["export"]


def test_a_scoring_export_reads_no_private_column(
    players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    confirm_report(report(players, S1), players)
    dispute_match(
        confirm_report(report(players, S2), players), actor=players[0].account
    )

    with CaptureQueriesContext(connection) as captured:
        _run(runner, tmp_path / "export", *SCORE, purpose="score")

    assert captured.captured_queries
    for query in captured.captured_queries:
        assert not re.search(
            r"first_name|last_name|birth|gender_division|display_name", query["sql"]
        )
        assert KEY not in query["sql"]


@pytest.mark.parametrize(
    ("exported_at", "last_day"),
    [
        (datetime(2026, 12, 21, 12, tzinfo=UTC), date(2028, 6, 21)),
        (datetime(2026, 8, 31, 12, tzinfo=UTC), date(2028, 2, 29)),
        (datetime(2025, 8, 30, 12, tzinfo=UTC), date(2027, 2, 28)),
        (datetime(2026, 6, 15, 12, tzinfo=UTC), date(2027, 12, 15)),
        (datetime(2026, 7, 1, 12, tzinfo=UTC), date(2028, 1, 1)),
        # Its UTC date, not its local one.
        (
            datetime(2026, 1, 1, 1, tzinfo=timezone(timedelta(hours=5))),
            date(2027, 6, 30),
        ),
    ],
)
def test_the_last_day_is_18_calendar_months_later(
    exported_at: datetime, last_day: date
) -> None:
    assert _delete_by(exported_at) == last_day


# Refusals


def test_it_refuses_while_open_does_not_ask_for_that_version(
    players: list[Player], runner: "_User", tmp_path: Path, settings: "Settings"
) -> None:
    settings.PRIVACY_POLICY_VERSION = POLICY - 1

    _assert_refused(runner, tmp_path / "export", "does not ask")


def _accept_only(account: "_User", *versions: int) -> None:
    AgreementAcceptance.objects.filter(account=account).delete()
    for version in versions:
        record_acceptance(account, {Agreement.PRIVACY_POLICY.value: version}, NOW)


def test_the_shipped_command_needs_an_acceptance_of_version_29(
    clock: Callable[[datetime], None],
    runner: "_User",
    tmp_path: Path,
    settings: "Settings",
) -> None:
    """``MIN_PRIVACY_VERSION`` is unpatched on purpose: 29 is the first
    published version that describes the export, and 28 does not."""
    settings.PRIVACY_POLICY_VERSION = 29
    player: Player = PlayerFactory.create()
    saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [PlayerFactory.create()]},
        event=EventFactory.create(),
        submitted_by_user=player.account,
    )
    _accept_only(player.account, 28)
    _assert_refused(runner, tmp_path / "export", "has not accepted")

    _accept_only(player.account, 29)
    _run(runner, tmp_path / "export")

    assert len(_events()) == 1


@pytest.mark.parametrize("plays", [True, False])
def test_the_shipped_scoring_export_needs_an_acceptance_of_version_32(
    plays: bool,
    clock: Callable[[datetime], None],
    runner: "_User",
    tmp_path: Path,
    settings: "Settings",
) -> None:
    """``MIN_SCORE_PRIVACY_VERSION`` is unpatched on purpose: 32 is the first
    version that says the files hold estimated ratings. A count and a lock
    still need 29 only."""
    settings.PRIVACY_POLICY_VERSION = 32
    a, b, sender = (PlayerFactory.create() for _ in range(3))
    saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [a], Team.B: [b]},
        event=EventFactory.create(),
        submitted_by_user=sender.account,
    )
    account = a.account if plays else sender.account
    _accept_only(account, 31)
    _assert_refused(
        runner, tmp_path / "export", "has not accepted", *SCORE, purpose="score"
    )

    _accept_only(account, 32)
    _run(runner, tmp_path / "export", *SCORE, purpose="score")
    _accept_only(account, 29)
    _run(runner, tmp_path / "count")
    _run(runner, tmp_path / "lock", purpose="lock")

    assert len(_events()) == 3


def test_the_shipped_scoring_export_is_refused_while_open_asks_for_version_31(
    clock: Callable[[datetime], None],
    runner: "_User",
    tmp_path: Path,
    settings: "Settings",
) -> None:
    settings.PRIVACY_POLICY_VERSION = 31

    _assert_refused(
        runner, tmp_path / "export", "does not ask", *SCORE, purpose="score"
    )
    _run(runner, tmp_path / "count")
    _run(runner, tmp_path / "lock", purpose="lock")

    assert len(_events()) == 2


def test_it_refuses_when_a_player_has_not_accepted_that_version(
    players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    account = players[1].account
    _accept_only(account, POLICY - 1)
    AgreementAcceptance.objects.create(
        account=account,
        agreement=Agreement.TERMS_OF_SERVICE,
        version=POLICY + 1,
        accepted_at=NOW,
    )
    _assert_refused(runner, tmp_path / "export", "has not accepted")

    _accept_only(account, POLICY + 1)
    _run(runner, tmp_path / "export")

    assert len(_events()) == 1


def test_it_refuses_when_a_submitter_who_did_not_play_has_not_accepted(
    players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    sender: _User = UserFactory.create()
    saved_match(event=EventFactory.create(), submitted_by_user=sender)
    _accept_only(sender)

    _assert_refused(runner, tmp_path / "export", "has not accepted")


def test_a_match_not_in_the_export_needs_no_acceptance(
    players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    pending, by_team = saved_match(
        event=EventFactory.create(), status=MatchStatus.PENDING
    )
    _accept_only(by_team[Team.A][0].account)

    _run(runner, tmp_path / "export")

    text = (tmp_path / "export" / "matches.csv").read_text()
    assert str(pending.public_code) not in text


def test_a_deleted_player_needs_no_acceptance(
    players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    delete_account(players[0].account, actor=players[0].account)

    _run(runner, tmp_path / "export")

    text = (tmp_path / "export" / "matches.csv").read_text()
    assert str(players[0].public_code) in text


@pytest.mark.parametrize("field", ["is_superuser", "is_active"])
def test_it_refuses_a_runner_who_is_not_an_active_superuser(
    field: str, players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    setattr(runner, field, False)
    runner.save()

    _assert_refused(runner, tmp_path / "export", "superuser")
    _assert_refused(0, tmp_path / "export", "superuser")


@pytest.mark.parametrize("key", ["", "12", "g" * 64, KEY + "0", KEY[:-1], KEY + " 1"])
def test_it_refuses_a_key_of_another_form(
    key: str, players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    _assert_refused(runner, tmp_path / "export", "64 hexadecimal digits", key=key)


def test_it_asks_for_the_key_with_a_hidden_prompt_on_a_terminal(
    players: list[Player],
    runner: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def answer(prompt: str) -> str:
        asked.append(prompt)
        return KEY

    monkeypatch.setattr("getpass.getpass", answer)

    # What stands in standard input is not read.
    _run(runner, tmp_path / "export", key="not a key", stdin=_Terminal)

    assert asked == ["Key for the S- codes: "]
    assert len(_events()) == 1


def test_it_does_not_ask_for_the_key_before_the_other_refusals(
    runner: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: "Settings",
) -> None:
    settings.PRIVACY_POLICY_VERSION = 28
    asked: list[str] = []
    monkeypatch.setattr("getpass.getpass", asked.append)

    with pytest.raises(CommandError, match="does not ask"):
        _run(runner, tmp_path / "export", stdin=_Terminal)

    assert asked == []


def test_it_refuses_an_output_path_that_exists(
    players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    (tmp_path / "directory").mkdir()
    (tmp_path / "file").write_text("keep me")
    (tmp_path / "link").symlink_to(tmp_path / "nowhere")

    for name in ("directory", "file", "link", "."):
        _assert_refused(runner, tmp_path / name, "already exists")

    assert (tmp_path / "file").read_text() == "keep me"


def test_it_refuses_a_parent_that_does_not_exist(
    players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    (tmp_path / "file").write_text("")

    for name in ("missing", "file"):
        _assert_refused(runner, tmp_path / name / "export", "parent does not exist")


def test_it_refuses_a_path_inside_a_repository(
    players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    root = Path(django_settings.BASE_DIR)
    link = tmp_path / "link"
    link.symlink_to(root / "apps", target_is_directory=True)
    other, worktree = tmp_path / "other", tmp_path / "worktree"
    (other / ".git").mkdir(parents=True)
    (other / "a" / "b").mkdir(parents=True)
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: elsewhere")

    for output in (
        root / "export-789",
        link / "export-789",
        Path(os.path.relpath(root / "export-789")),
        other / "export",
        other / "a" / "b" / "export",
        worktree / "export",
    ):
        _assert_refused(runner, output, "outside every repository")


@pytest.mark.parametrize("purpose", ["count", "lock"])
@pytest.mark.parametrize(
    "options",
    [
        ("--window-start", "2026-02-01"),
        ("--stopping-date", "2026-12-20"),
        ("--expiry-run", RUN),
        ("--no-expiry-runs",),
    ],
)
def test_only_a_scoring_export_takes_its_options(
    purpose: str,
    options: tuple[str, ...],
    players: list[Player],
    runner: "_User",
    tmp_path: Path,
) -> None:
    _assert_refused(
        runner, tmp_path / "export", "score only", *options, purpose=purpose
    )


START = ("--window-start", "2026-02-01")
STOP = ("--stopping-date", "2026-12-20")
NO_RUNS = ("--no-expiry-runs",)


@pytest.mark.parametrize(
    ("options", "words"),
    [
        (NO_RUNS, "needs --window-start"),
        ((*START, *NO_RUNS), "needs --window-start"),
        ((*STOP, *NO_RUNS), "needs --window-start"),
        (("--window-start", "2026-12-21", *STOP, *NO_RUNS), "must not be after"),
        ((*START, "--stopping-date", "2026-12-21", *NO_RUNS), "before today"),
        ((*START, *STOP), "either each"),
        ((*START, *STOP, "--expiry-run", RUN, *NO_RUNS), "either each"),
        ((*START, *STOP, "--expiry-run", "2026-12-21T03:30:00"), "UTC offset"),
        (
            (
                *START,
                *STOP,
                "--expiry-run",
                RUN,
                "--expiry-run",
                "2026-12-21T04:30+01:00",
            ),
            "twice",
        ),
        ((*START, *STOP, "--expiry-run", "2026-12-21T12:00:31Z"), "48 hours"),
        ((*START, *STOP, "--expiry-run", "2026-12-19T12:00:29Z"), "48 hours"),
        (("--window-start", "yesterday", *STOP, *NO_RUNS), "must be a date"),
        ((*START, *STOP, "--expiry-run", "03:30"), "date and time"),
    ],
)
def test_it_refuses_a_scoring_export_with_wrong_options(
    options: tuple[str, ...],
    words: str,
    players: list[Player],
    runner: "_User",
    tmp_path: Path,
) -> None:
    _assert_refused(runner, tmp_path / "export", words, *options, purpose="score")


def test_it_accepts_the_edges_of_the_48_hours_and_of_the_window(
    players: list[Player], runner: "_User", tmp_path: Path
) -> None:
    _run(
        runner,
        tmp_path / "export",
        *("--window-start", "2026-12-20", "--stopping-date", "2026-12-20"),
        *("--expiry-run", "2026-12-21T12:00:30Z"),
        *("--expiry-run", "2026-12-19T12:00:30Z"),
        purpose="score",
    )

    counts = json.loads((tmp_path / "export" / "window_counts.json").read_text())
    assert counts["expiry_runs"] == [
        "2026-12-19T12:00:30+00:00",
        "2026-12-21T12:00:30+00:00",
    ]


def test_a_scoring_export_runs_from_noon_utc_on(
    players: list[Player],
    runner: "_User",
    tmp_path: Path,
    clock: Callable[[datetime], None],
) -> None:
    options = (*START, *STOP, *NO_RUNS)
    clock(datetime(2026, 12, 21, 11, 59, 59, tzinfo=UTC))
    _assert_refused(
        runner, tmp_path / "export", "from 12:00 UTC", *options, purpose="score"
    )
    # Only a scoring export waits for noon.
    _run(runner, tmp_path / "count")

    clock(datetime(2026, 12, 21, 12, tzinfo=UTC))
    _run(runner, tmp_path / "export", *options, purpose="score")

    assert len(_events()) == 2


# Failures


def _looked_at(at_commit: list[object], look: Callable[[], object]) -> Any:
    atomic = transaction.atomic

    @contextmanager
    def looked_at(**kwargs: Any) -> Iterator[None]:
        with atomic():
            yield
            at_commit.append(look())

    return looked_at


def test_no_data_is_written_until_the_event_is_committed(
    players: list[Player],
    runner: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "export"
    at_commit: list[object] = []

    with monkeypatch.context() as patch:
        patch.setattr(
            transaction,
            "atomic",
            _looked_at(
                at_commit,
                lambda: (
                    [path.stat().st_size for path in output.iterdir()],
                    len(_events()),
                ),
            ),
        )
        _run(runner, output, *SCORE, purpose="score")

    assert at_commit[-1] == ([0, 0, 0], 1)
    assert all(path.stat().st_size > 0 for path in output.iterdir())


@pytest.mark.parametrize("failing_write", [1, 2, 3])
def test_a_failed_write_keeps_the_event_and_no_file(
    failing_write: int,
    players: list[Player],
    runner: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writes: list[int] = []

    def sync(descriptor: int) -> None:
        writes.append(descriptor)
        if len(writes) == failing_write:
            raise OSError("made-up-detail")

    monkeypatch.setattr("os.fsync", sync)

    with pytest.raises(CommandError) as caught:
        _run(runner, tmp_path / "export", *SCORE, purpose="score")

    assert str(caught.value) == (
        "The export was recorded, but its files could not be written (OSError). "
        "They were removed. Run it again for new ones."
    )
    assert list(tmp_path.iterdir()) == []
    assert len(_events()) == 1


def test_a_failed_write_says_when_something_is_left(
    players: list[Player],
    runner: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "export"

    def sync(descriptor: int) -> None:
        (output / "another").write_text("keep me")
        raise OSError("made-up-detail")

    monkeypatch.setattr("os.fsync", sync)

    with pytest.raises(CommandError, match="Some may be left"):
        _run(runner, output)

    # Only what this run made is removed.
    assert [path.name for path in output.iterdir()] == ["another"]


def _assert_fails_unprinted(
    runner: "_User", tmp_path: Path, name: str, *options: str, **kwargs: Any
) -> None:
    with pytest.raises(CommandError) as caught:
        _run(runner, tmp_path / "export", *options, **kwargs)
    assert str(caught.value) == (
        f"The export failed ({name}). "
        "Check that no directory is left at the output path."
    )
    assert list(tmp_path.iterdir()) == []


def test_a_failed_event_leaves_nothing(
    players: list[Player],
    runner: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(**kwargs: object) -> None:
        raise RuntimeError("made-up-detail")

    monkeypatch.setattr(evaluation_export, "record_event", fail)

    _assert_fails_unprinted(runner, tmp_path, "RuntimeError")


def test_a_failed_commit_leaves_nothing(
    players: list[Player],
    runner: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    atomic = transaction.atomic

    @contextmanager
    def commit_fails(**kwargs: Any) -> Iterator[None]:
        with atomic():
            yield
            raise OperationalError("made-up-detail")

    with monkeypatch.context() as patch:
        patch.setattr(transaction, "atomic", commit_fails)
        _assert_fails_unprinted(runner, tmp_path, "OperationalError")

    assert _events() == []


def test_a_directory_that_appears_during_the_export_is_kept(
    players: list[Player],
    runner: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "export"
    read = evaluation_export.read_matches

    def read_while_another_writes(key: bytes, **kwargs: Any) -> Any:
        output.mkdir()
        (output / "matches.csv").write_text("keep me")
        return read(key, **kwargs)

    monkeypatch.setattr(evaluation_export, "read_matches", read_while_another_writes)

    with pytest.raises(CommandError, match="already exists"):
        _run(runner, output)

    assert (output / "matches.csv").read_text() == "keep me"
    assert _events() == []
