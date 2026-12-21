"""Events a package offers, in MCP's Events extension, answered as the Rust function SDK's `event.rs` does.

Subako asks for an event's occurrences by polling. A subscription starts with one call of the event's `start`,
which answers where "now" is, and every poll after it hands back the cursor the call before answered.
"""

import dataclasses
import inspect
import re
import sys
import time
import traceback
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import TYPE_CHECKING, cast

from subako_function_sdk import _wire
from subako_function_sdk._schema import Description, InvalidValueError, describe
from subako_function_sdk._tool import settle

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

DESCRIPTION_MAX_CHARS = 1024
U32_MAX = 2**32 - 1


@dataclass(frozen=True)
class Occurred[T]:
    """One occurrence: what happened, under an id that is the same each time it is reported.

    `at` is when it happened, as an RFC 3339 timestamp; left out, it is when the poll that found it ran.
    """

    id: str
    data: T
    at: str | None = None


@dataclass(frozen=True)
class Polled[T]:
    """What a poll found: the occurrences since its cursor, and the cursor the next poll starts from.

    `poll_again_in` asks the next poll to wait that long; Subako polls no sooner than its own floor, and it
    outranks the event's `Backoff` for this one poll. `more` says more occurrences are waiting past the cursor.
    """

    events: Sequence[Occurred[T]]
    cursor: str
    poll_again_in: timedelta | None = None
    more: bool = False


@dataclass(frozen=True)
class Backoff:
    """How much longer a subscription waits between polls the longer nothing happens on it."""

    first: timedelta
    longest: timedelta

    @staticmethod
    def doubling(first: timedelta, longest: timedelta) -> Backoff:
        """Wait `first` after a poll that found nothing, twice as long after each one more, never past `longest`.

        A poll that finds something starts it over.
        """
        return Backoff(first=first, longest=max(longest, first))

    def wait(self, quiet: int) -> timedelta | None:
        """Return the wait after `quiet` polls in a row found nothing; `None` after one that found something."""
        if quiet == 0:
            return None
        # Doubled as an int, which a timedelta past its own bounds is not; past 64 doublings any first wait is
        # already the longest.
        unit = timedelta(microseconds=1)
        return timedelta(microseconds=min(self.first // unit * 2 ** min(quiet - 1, 64), self.longest // unit))


class PollErrorKind(Enum):
    INVALID_ARGUMENTS = "invalid-arguments"
    FAILED = "failed"


class PollError(Exception):
    """Why a poll has no answer: the subscription's arguments, or the event's own failure."""

    def __init__(self, kind: PollErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


@dataclass(frozen=True)
class Event:
    """An event as `events/list` names it and `events/poll` runs it."""

    name: str
    description: str
    start: Callable[..., object]
    poll: Callable[..., object]
    described: Description
    backoff: Backoff | None = None

    def listing(self) -> dict[str, object]:
        """Return the entry `events/list` carries."""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.described.input_schema,
            "delivery": ["poll"],
        }

    def answer(self, arguments: object, cursor: str | None, now: float | None = None) -> dict[str, object]:
        """Return the `events/poll` result: by `start` with no cursor, by `poll` with one; raise `PollError`."""
        try:
            kwargs = self.described.parse_arguments({} if arguments is None else arguments)
        except InvalidValueError as error:
            raise PollError(PollErrorKind.INVALID_ARGUMENTS, f"Invalid arguments: {error}") from None
        if cursor is None:
            started = _run(lambda: self.start(**kwargs))
            if not isinstance(started, str):
                raise PollError(PollErrorKind.FAILED, "start must answer a str cursor")
            # Nothing has been polled for yet, so nothing is counted.
            return _result([], Held.bare(started).with_quiet(0), None, more=False)
        held = Held.read(cursor)
        polled = _run(lambda: self.poll(**kwargs, cursor=held.cursor))
        if not isinstance(polled, Polled):
            raise PollError(PollErrorKind.FAILED, "poll must answer a Polled")
        answered = cast("Polled[object]", polled)
        if not isinstance(cast("object", answered.cursor), str):
            raise PollError(PollErrorKind.FAILED, "poll must answer a str cursor")
        return self._pace(_erase(self.name, answered, time.time() if now is None else now), answered, held)

    def _pace(self, events: list[dict[str, object]], polled: Polled[object], held: Held) -> dict[str, object]:
        """Return the answer with what `held` kept beside its cursor, the quiet count brought up to this poll."""
        quiet = min(held.quiet() + 1, U32_MAX) if not events and not polled.more else 0
        wait = polled.poll_again_in
        if wait is None and self.backoff is not None:
            wait = self.backoff.wait(quiet)
        kept = Held(kept=held.kept, cursor=polled.cursor).with_quiet(quiet)
        return _result(events, kept, wait, more=polled.more)


def event(*, name: str, backoff: Backoff | None = None) -> Callable[[type], Event]:
    """Make a class an event: its docstring is the description, and its static `start` and `poll` answer polls.

    `start`'s parameters are the arguments that narrow a subscription; `poll` takes the same and `cursor`.
    """

    def define(cls: type) -> Event:
        description = inspect.getdoc(cls)
        if not description:
            raise ValueError(f"event {name!r}: its docstring is the description the model reads, so it needs one")
        if len(description) > DESCRIPTION_MAX_CHARS:
            raise ValueError(f"event {name!r}: its description is over {DESCRIPTION_MAX_CHARS} characters")
        start, poll = _static(cls, name, "start"), _static(cls, name, "poll")
        described = describe(start)
        taken = set(inspect.signature(start).parameters)
        if set(inspect.signature(poll).parameters) != {*taken, "cursor"}:
            raise TypeError(f"event {name!r}: poll takes start's arguments and cursor")
        return Event(name=name, description=description, start=start, poll=poll, described=described, backoff=backoff)

    return define


def _static(cls: type, name: str, method: str) -> Callable[..., object]:
    found = inspect.getattr_static(cls, method, None)
    if not isinstance(found, staticmethod):
        raise TypeError(f"event {name!r}: {method} must be a @staticmethod")
    return found.__func__


def _run(work: Callable[[], object]) -> object:
    try:
        return settle(work())
    except PollError:
        raise
    except (Exception, SystemExit) as error:
        traceback.print_exception(error, file=sys.stderr)
        raise PollError(PollErrorKind.FAILED, f"{type(error).__name__}: {error}") from None


def _erase(name: str, polled: Polled[object], now: float) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for occurred in polled.events:
        data = occurred.data
        if dataclasses.is_dataclass(data) and not isinstance(data, type):
            data = dataclasses.asdict(data)
        try:
            _wire.encode(data)
        except (TypeError, ValueError) as error:
            raise PollError(PollErrorKind.FAILED, f"an event's data is not JSON: {error}") from None
        events.append(
            {"eventId": str(occurred.id), "name": name, "timestamp": occurred.at or rfc3339(now), "data": data}
        )
    return events


def _result(events: list[dict[str, object]], held: Held, wait: timedelta | None, *, more: bool) -> dict[str, object]:
    result: dict[str, object] = {"events": events, "cursor": str(held), "hasMore": more, "truncated": False}
    if wait is not None:
        result["nextPollMs"] = max(0, wait // timedelta(milliseconds=1))
    return result


@dataclass(frozen=True)
class Held:
    """An event's cursor as Subako holds it: the package's own, and what this SDK keeps beside it, by name.

    It is spelled as the mark, then `;name=value` for each thing kept, then a colon and the package's cursor as it
    stands. A name or a value spells `%`, `;`, `:` and `=` as `%25`, `%3B`, `%3A` and `%3D`, so the first colon past
    the mark ends what is kept, and whatever follows it is the package's.
    """

    MARK = "subako.cursor.v1"
    QUIET = "quiet"

    kept: Mapping[str, str] = field(default_factory=dict[str, str])
    cursor: str = ""

    @staticmethod
    def bare(cursor: str) -> Held:
        return Held(kept={}, cursor=cursor)

    @staticmethod
    def read(cursor: str) -> Held:
        """Read a cursor Subako handed back; one this SDK did not write is the package's own, with nothing kept."""
        if cursor.startswith(Held.MARK):
            spelled, colon, rest = cursor.removeprefix(Held.MARK).partition(":")
            if colon and (kept := _kept(spelled)) is not None:
                return Held(kept=kept, cursor=rest)
        return Held.bare(cursor)

    def quiet(self) -> int:
        """Return how many polls in a row found nothing; none where no count is kept, or what is kept is none."""
        quiet = self.kept.get(Held.QUIET, "")
        if not re.fullmatch(r"\+?[0-9]+", quiet, flags=re.ASCII):
            return 0
        count = int(quiet)
        return count if count <= U32_MAX else 0

    def with_quiet(self, quiet: int) -> Held:
        return Held(kept={**self.kept, Held.QUIET: str(quiet)}, cursor=self.cursor)

    def __str__(self) -> str:
        names = sorted(self.kept, key=lambda name: name.encode())
        kept = "".join(f";{_escaped(name)}={_escaped(self.kept[name])}" for name in names)
        return f"{Held.MARK}{kept}:{self.cursor}"


def _kept(spelled: str) -> dict[str, str] | None:
    """Return what `;name=value;name=value` keeps; `None` where it is not spelled so."""
    if not spelled.startswith(";"):
        return {} if spelled == "" else None
    kept: dict[str, str] = {}
    for pair in spelled[1:].split(";"):
        name, equals, value = pair.partition("=")
        plain_name, plain_value = _unescaped(name), _unescaped(value)
        if not equals or plain_name is None or plain_value is None:
            return None
        kept[plain_name] = plain_value
    return kept


def _escaped(text: str) -> str:
    return text.replace("%", "%25").replace(";", "%3B").replace(":", "%3A").replace("=", "%3D")


_UNESCAPED = {"25": "%", "3B": ";", "3A": ":", "3D": "="}


def _unescaped(text: str) -> str | None:
    first, *parts = text.split("%")
    plain = first
    for part in parts:
        char = _UNESCAPED.get(part[:2]) if len(part) >= 2 else None  # noqa: PLR2004
        if char is None:
            return None
        plain += char + part[2:]
    return plain


def rfc3339(seconds: float) -> str:
    """Return `seconds` since the epoch as an RFC 3339 timestamp in UTC, to the second; before 1970 reads as 1970."""
    return datetime.fromtimestamp(max(0, int(seconds)), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
