"""An address or a token that holds the admin's path stays filtered whole, and
the trace header holds only what Sentry needs (#956, ADR 0045).

Made-up paths, hosts, and tokens only.
"""

import io
import json
import logging
import random
import time
from typing import Any

import pytest
import sentry_sdk
from django.core.handlers.wsgi import WSGIHandler
from django.test import override_settings
from sentry_sdk.envelope import Envelope

from config import sentry as open_sentry
from config.logging import safe_message
from config.sentry import scrub_text
from config.tests.sentry_client import Captured, everything_sent, items

PRIVATE = "staff-x7k2"
STEMS = (
    PRIVATE,
    "staff_panel",
    "team/staff-x7k2",
    "admin",
    "a",
    "1",
    "key",
    "token",
    "detail",
    "access-token",
    "input_value",
)
F = "[Filtered]"
MAX_TEXT = 16384


def _message(text: str) -> str:
    record = logging.LogRecord("made.up", logging.WARNING, "", 1, text, (), None)
    return safe_message(record)


@pytest.mark.parametrize(
    ("stem", "text", "expected"),
    [
        (PRIVATE, "mail robin.staff-x7k2@example.org", f"mail {F}"),
        (PRIVATE, "robin+staff-x7k2@example.org", F),
        (PRIVATE, "staff-x7k2@example.org", F),
        (PRIVATE, "robin@staff-x7k2.example.org", F),
        (PRIVATE, "robin@staff-x7k2.org", F),
        (PRIVATE, "Bearer abc.staff-x7k2.defsecret", f"Bearer {F}"),
        (PRIVATE, "Bearer abc/staff-x7k2/secrettail", f"Bearer {F}"),
        (PRIVATE, "token.staff-x7k2=secretvalue", f"token./[admin]={F}"),
        ("admin", "robin.quill/admin@example.org", F),
        ("admin", "Bearer admin/SECRETREST", f"Bearer {F}"),
        ("admin", "Bearer abcd/admin/SECRETREST", f"Bearer {F}"),
        ("a", "Basic dXNlcjpw/a+SECRETTAIL==", f"Basic {F}"),
        ("a", "mail x/a@example.org", f"mail {F}"),
        ("1", "host /1.2.3.4 x", f"host /{F} x"),
        ("1", "see 10.9.8.7/1.2.3.4", f"see {F}/{F}"),
        ("access-token", "access-token=secretvalue", f"/[admin]={F}"),
        ("token", "at /token secretvalue", f"at /[admin] {F}"),
        ("input_value", "input_value='secretvalue'", f"/[admin]={F}"),
    ],
)
def test_a_secret_that_holds_the_admin_path_goes_whole(
    stem: str, text: str, expected: str
) -> None:
    with override_settings(ADMIN_URL=f"{stem}/"):
        assert scrub_text(text) == expected
        assert _message(text) == expected


@override_settings(ADMIN_URL=f"{PRIVATE}/")
def test_a_rule_that_takes_part_of_the_admin_path_leaves_no_rest() -> None:
    # An address's first part is at most 64 characters, so the rule can start
    # in the middle of the path.
    for length in range(40, 75):
        sent = scrub_text(f"at /{PRIVATE}/{'b' * length}@example.org")

        assert "staff" not in sent
        assert "x7k2" not in sent
        assert "example.org" not in sent


@pytest.mark.parametrize("stem", STEMS)
def test_what_goes_without_an_admin_path_goes_with_one(stem: str) -> None:
    """The same made-up secrets, with the path placed in them, scrubbed with
    the setting at another path and at this one."""
    rng = random.Random(stem)  # noqa: S311 - made-up test data
    seps = ["", "/", ".", "-", "+", "_", "%2F", " ", "=", ":"]

    def word() -> str:
        return "zq" + "".join(rng.choices("bcdfghjkmnpqrstvwxyz2345", k=8))

    shapes = [
        "{0}{s}@{1}.example",
        "{0}@{s}.{1}.example",
        "{0}@{1}.{s}",
        "Bearer {0}{s}{1}",
        "basic {s}{0}",
        "{s} {0}",
        "api_key{s}={0}",
        "{s}={0}&next={1}",
        "password{s}: {0}",
        "{s}: {0}",
        "DETAIL: {0} {s} {1}",
        "/{s}: {0}",
        "input_value={0}{s}{1}",
        "Key ({s})=({0})",
        "{s}203.0.113.77{s}",
        "/me/link-requests/{0}{s}{1}",
        "/embed/v2/cards/{s}{0}",
        "x{s}2001:db8::1{s}",
    ]
    for _ in range(1500):
        words = [word(), word()]
        placed = rng.choice(seps) + stem + rng.choice(seps)
        text = " ".join(
            shape.format(*words, s=placed) for shape in rng.sample(shapes, k=2)
        )
        with override_settings(ADMIN_URL="elsewhere-q9/"):
            before = scrub_text(text)
        with override_settings(ADMIN_URL=f"{stem}/"):
            after = scrub_text(text)
        for secret in (*words, "203.0.113.77", "2001:db8"):
            if secret not in before:
                assert secret not in after, text


@override_settings(ADMIN_URL="example/")
def test_a_path_after_an_address_with_the_same_word_is_written_too() -> None:
    # The same word twice in a row reads as the path and a page's name. Here
    # the first one is part of an address.
    assert scrub_text("robin@quill.example/example/x") == f"{F}/[admin]/x"


@override_settings(ADMIN_URL="staff_panel/")
@pytest.mark.parametrize(
    "text", ["{'path': 'staff_panel'}", "at staff_panel", "'staff_panel/login/'"]
)
def test_a_path_with_an_underscore_counts_alone(text: str) -> None:
    sent = scrub_text(text)

    assert "staff_panel" not in sent
    assert "/[admin]" in sent


@pytest.mark.parametrize("stem", [PRIVATE, "a", "team/staff-x7k2"])
@pytest.mark.parametrize(
    "unit",
    [
        "/{0}",
        "{0}/",
        "{0}@",
        "b@{0}.",
        "Bearer {0}/",
        "/{0} ",
        "token={0}&",
        "%2F{0}%2F",
        "/{0}.1.2.3.4",
    ],
)
def test_long_text_full_of_the_admin_path_is_scrubbed_quickly(
    stem: str, unit: str
) -> None:
    unit = unit.format(stem)
    text = unit * (1_000_000 // len(unit))
    with override_settings(ADMIN_URL=f"{stem}/"):
        started = time.monotonic()
        scrub_text(text)
        assert time.monotonic() - started < 10


@override_settings(ADMIN_URL=f"{PRIVATE}/")
def test_a_request_url_keeps_no_part_of_an_address() -> None:
    event: Any = {"request": {"url": f"https://h.example/x/{PRIVATE}@robin.example"}}
    sent: Any = open_sentry.before_send(event, {})

    assert "robin" not in json.dumps(sent)
    assert PRIVATE not in json.dumps(sent)


SIGNATURE = "k" * 43
SIGNED = f"abcdefgh12:1tABcd:{SIGNATURE}"


@pytest.mark.parametrize(
    ("stem", "text", "expected"),
    [
        (
            PRIVATE,
            f"zqword123:1abcDE:{SIGNATURE}{PRIVATE}/login/",
            f"{F}/[admin]/login/",
        ),
        (
            PRIVATE,
            f"robin@example.{'e' * 63}{PRIVATE}/login/",
            f"{F}/[admin]/login/",
        ),
        (
            "x-1",
            "y " * (MAX_TEXT // 2 - 2) + "/x-1_",
            "y " * (MAX_TEXT // 2 - 2) + "/[admin] [truncated]",
        ),
    ],
    ids=["a signed value", "an address", "the cut"],
)
def test_a_path_that_a_rule_or_the_cut_lays_bare_is_written_too(
    stem: str, text: str, expected: str
) -> None:
    with override_settings(ADMIN_URL=f"{stem}/"):
        assert scrub_text(text) == expected
        assert _message(text) == expected


@pytest.mark.parametrize("count", [1, 2, 3, 10])
def test_signed_values_with_nothing_between_them_all_go(count: int) -> None:
    text = f"at {SIGNED * count}- done"

    assert scrub_text(text) == f"at {F}- done"
    assert _message(text) == f"at {F}- done"


@pytest.mark.parametrize(
    "unit", [SIGNED, SIGNED[:-1], "abcdefgh12:1tABcd:", "abcdefgh", f"{SIGNED}:"]
)
def test_a_long_run_of_signed_values_is_scrubbed_quickly(unit: str) -> None:
    text = unit * (1_000_000 // len(unit))
    started = time.monotonic()

    scrub_text(text)

    assert time.monotonic() - started < 10


@override_settings(ADMIN_URL="input_value/")
def test_a_name_that_a_rule_keeps_is_one_path() -> None:
    sent = scrub_text(".example%252Finput_value=//zq")

    assert sent == f".example/[admin]={F}"


@override_settings(ADMIN_URL=f"{PRIVATE}/")
def test_long_text_that_holds_a_path_is_cut() -> None:
    sent = scrub_text(f"at /{PRIVATE}/ " + "y " * MAX_TEXT)

    assert sent.startswith("at /[admin]/ y ")
    assert sent.endswith(" [truncated]")
    assert len(sent) < MAX_TEXT + 20


@override_settings(ADMIN_URL="team/staff-x7k2/")
def test_an_address_of_a_request_keeps_no_part_of_a_longer_path() -> None:
    path = f"/team/{PRIVATE}:1abcDE:{SIGNATURE}"
    url = f"https://h.example{path}"
    attributes = {"url.path": path, "url.full": f"{url}?q=1"}
    span: Any = open_sentry.before_send_span(
        {"name": "x", "attributes": attributes},  # type: ignore[typeddict-item]
        {},
    )
    event: Any = open_sentry.before_send({"request": {"url": url}}, {})

    assert span["attributes"] == {
        "url.path": f"/[admin]{F}",
        "url.full": f"https://h.example/[admin]{F}",
    }
    assert event["request"]["url"] == f"https://h.example/[admin]{F}"


# The trace header


def _trace_sent(trace: dict[str, object]) -> Any:
    transport = sentry_sdk.get_client().transport
    assert transport is not None
    transport.capture_envelope(Envelope(headers={"trace": trace}))
    return Captured.envelopes[-1].headers["trace"]


SDK_VALUES = {
    "trace_id": "0123456789abcdef" * 2,
    "public_key": "publickey7q",
    "sample_rate": "5e-05",
    "sample_rand": "0.123456",
    "sampled": "true",
    "release": "open-app@1.2.3",
    "environment": "production",
    "org_id": "42",
    "replay_id": "fedcba9876543210" * 2,
}


@override_settings(ADMIN_URL=f"{PRIVATE}/")
def test_the_trace_header_keeps_what_sentry_needs(sentry_on: None) -> None:
    assert _trace_sent({**SDK_VALUES}) == SDK_VALUES


@override_settings(ADMIN_URL=f"{PRIVATE}/")
@pytest.mark.parametrize("name", [*SDK_VALUES, "transaction"])
@pytest.mark.parametrize(
    "value",
    [
        "robin@example.org",
        "203.0.113.77",
        f"/{PRIVATE}/login/",
        PRIVATE,
        f"{PRIVATE}@1.2.3",
        "robin@203.0.113.77",
    ],
)
def test_no_value_of_the_trace_header_can_hold_private_text(
    sentry_on: None, name: str, value: str
) -> None:
    text = json.dumps(_trace_sent({name: value}))

    for private in ("robin", "203.0.113.77", PRIVATE):
        assert private not in text


@pytest.mark.parametrize(
    "release",
    [
        "jane.doe@123-reg.co.uk",
        "jane.doe@1-800-flowers.example",
        "jane@1.2.3-mail.example.org",
        "jane@4+x.example.org",
        "a@b@1.2.3",
    ],
)
def test_an_address_is_no_release(sentry_on: None, release: str) -> None:
    assert _trace_sent({"release": release}) == {"release": F}


@pytest.mark.parametrize(
    "release", ["open-app@1.2.3", "0123456789abcdef" * 2 + "01234567", "v1.2.3"]
)
def test_a_release_stays(sentry_on: None, release: str) -> None:
    assert _trace_sent({"release": release}) == {"release": release}


def test_a_release_named_by_its_date_stays(sentry_on: None) -> None:
    assert _trace_sent({"release": "2027.1.1"}) == {"release": "2027.1.1"}


@override_settings(ADMIN_URL=f"{PRIVATE}/")
@pytest.mark.parametrize(
    "trace", [f"at /{PRIVATE}/", "robin@example.org", ["robin"], 7, None]
)
def test_a_trace_header_of_another_kind_brings_no_private_text(
    sentry_on: None, trace: object
) -> None:
    transport = sentry_sdk.get_client().transport
    assert transport is not None
    before = len(Captured.envelopes)
    transport.capture_envelope(Envelope(headers={"event_id": "e1", "trace": trace}))

    assert len(Captured.envelopes) == before + 1
    sent = json.dumps(Captured.envelopes[-1].headers)
    assert "e1" in sent
    for private in ("robin", PRIVATE, "7"):
        assert private not in sent


def test_a_value_that_cannot_be_scrubbed_goes_alone(
    sentry_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(text: str) -> str:
        raise LookupError("made-up")

    monkeypatch.setattr(open_sentry, "scrub_text", fails)
    kept = _trace_sent({**SDK_VALUES, "transaction": "/x/", "sampled": True})

    assert kept["trace_id"] == SDK_VALUES["trace_id"]
    assert "transaction" not in kept
    assert "sampled" not in kept


@pytest.mark.django_db
@override_settings(ADMIN_URL=f"{PRIVATE}/")
def test_a_baggage_header_brings_no_private_text_into_a_trace(sentry_on: None) -> None:
    trace_id = "0123456789abcdef" * 2
    environ = {
        "REQUEST_METHOD": "GET",
        "PATH_INFO": "/api/v1/health/live",
        "QUERY_STRING": "",
        "SERVER_NAME": "testserver",
        "SERVER_PORT": "80",
        "HTTP_HOST": "testserver",
        "HTTP_SENTRY_TRACE": f"{trace_id}-0123456789abcdef-1",
        "HTTP_BAGGAGE": ",".join(
            [
                f"sentry-trace_id={trace_id}",
                "sentry-public_key=publickey7q",
                "sentry-sample_rate=1.0",
                "sentry-sampled=true",
                "sentry-release=open-app%401.2.3",
                f"sentry-environment={PRIVATE}",
                f"sentry-transaction=%2F{PRIVATE}%2Flogin%2F",
                "sentry-user_id=robin%40example.org",
                "sentry-player=Robin%20Quillfeather",
                f"sentry-%2F{PRIVATE}%2F=1",
                "sentry-robin%40example.org=1",
            ]
        ),
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(b""),
        "wsgi.errors": io.StringIO(),
    }

    def start_response(status: str, headers: list[tuple[str, str]], *_: Any) -> Any:
        return lambda data: None

    b"".join(WSGIHandler()(environ, start_response))
    sentry_sdk.get_client().flush()

    assert items("span")
    traces = [
        envelope.headers["trace"]
        for envelope in Captured.envelopes
        if envelope.headers.get("trace")
    ]
    assert traces
    for trace in traces:
        assert trace["trace_id"] == trace_id
        assert trace["public_key"] == "publickey7q"
        assert trace["release"] == "open-app@1.2.3"
        assert trace["transaction"] == "/[admin]/login/"
    sent = everything_sent().lower()
    for private in (PRIVATE, "robin", "quillfeather"):
        assert private not in sent


def test_the_real_client_uses_the_transport_that_cleans_headers() -> None:
    open_sentry.init_sentry(
        dsn="http://publickey7q@127.0.0.1:9/42",
        environment="test",
        release=None,
        traces_sample_rate=0.0,
        enable_logs=False,
    )
    try:
        transport = sentry_sdk.get_client().transport
        assert type(transport) is open_sentry.OpenTransport
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.get_global_scope().set_client(None)
