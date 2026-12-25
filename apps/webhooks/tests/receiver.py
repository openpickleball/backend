"""A stand-in for partners' webhook receivers (#86).

The root ``conftest.py`` puts a ``FakeReceiver`` in place of
``delivery._post`` for every test, so no test sends a request. It records
each request and answers 200 unless a test queues other answers: a status,
a status with headers, an error to raise, or a function to call first.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from apps.outbound_http.client import OutboundResponse, ResponseHeaders

type Answer = int | tuple[int, dict[str, str]] | BaseException | Callable[[], Answer]


@dataclass(frozen=True)
class SentRequest:
    """One request, as the receiver would get it."""

    url: str
    headers: dict[str, str]
    body: bytes


@dataclass
class FakeReceiver:
    """Made-up receivers, answering what a test sets, in order."""

    answers: list[Answer] = field(default_factory=list)
    # What every request gets once ``answers`` is empty.
    otherwise: Answer = 200
    requests: list[SentRequest] = field(default_factory=list)

    def post(
        self, url: str, headers: Mapping[str, str], body: bytes
    ) -> OutboundResponse:
        self.requests.append(SentRequest(url, dict(headers), body))
        answer = self.answers.pop(0) if self.answers else self.otherwise
        while callable(answer):
            answer = answer()
        if isinstance(answer, BaseException):
            raise answer
        status, given = answer if isinstance(answer, tuple) else (answer, {})
        return OutboundResponse(status=status, headers=ResponseHeaders(given), body=b"")
