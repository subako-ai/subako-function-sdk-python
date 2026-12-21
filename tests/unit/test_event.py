"""The cases the Rust function SDK's `event.rs` tests, so the two answer alike."""

from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, cast

import pytest

from subako_function_sdk import Backoff, Event, Occurred, Param, Polled, event
from subako_function_sdk._event import Held, PollError, PollErrorKind, rfc3339


@dataclass
class Issue:
    number: int


def issues(backoff: Backoff | None = None) -> Event:
    """Issues numbered past the cursor, up to 12, two a poll."""

    @event(name="issue.opened", backoff=backoff)
    class IssueOpened:
        """A new issue is opened."""

        @staticmethod
        def start(repo: Annotated[str, Param("owner/name")]) -> str:
            if repo == "acme/gone":
                raise LookupError("no such repository")
            return "10"

        @staticmethod
        def poll(repo: str, cursor: str) -> Polled[Issue]:
            if not cursor.isdigit():
                raise ValueError("no such cursor")
            since = int(cursor)
            found = [Occurred(f"issue-{number}", Issue(number)) for number in range(since + 1, 13)][:2]
            last = found[-1].data.number if found else since
            if last < 12:
                return Polled(found, str(last), more=True)
            return Polled(found, str(last), poll_again_in=timedelta(minutes=5))

    return IssueOpened


@event(name="tick")
class Echo:
    """Answers the cursor it is handed and reports nothing."""

    @staticmethod
    def start(repo: str) -> str:
        return ""

    @staticmethod
    def poll(repo: str, cursor: str) -> Polled[int]:
        return Polled([], cursor)


SITE = {"repo": "acme/site"}


def test_an_event_is_listed_with_its_arguments_schema_and_polling() -> None:
    listed = issues().listing()
    assert listed["name"] == "issue.opened"
    assert listed["description"] == "A new issue is opened."
    assert listed["delivery"] == ["poll"]
    assert listed["inputSchema"] == {
        "type": "object",
        "properties": {"repo": {"type": "string", "description": "owner/name"}},
        "required": ["repo"],
    }


def test_a_poll_with_no_cursor_starts_from_now_and_reports_nothing() -> None:
    assert issues().answer(SITE, None, now=0) == {
        "events": [],
        "cursor": "subako.cursor.v1;quiet=0:10",
        "hasMore": False,
        "truncated": False,
    }


def test_a_poll_with_a_cursor_reports_what_happened_since() -> None:
    polled = issues().answer(SITE, "10", now=86_400)
    assert polled["events"] == [
        {"eventId": "issue-11", "name": "issue.opened", "timestamp": "1970-01-02T00:00:00Z", "data": {"number": 11}},
        {"eventId": "issue-12", "name": "issue.opened", "timestamp": "1970-01-02T00:00:00Z", "data": {"number": 12}},
    ]
    assert polled["cursor"] == "subako.cursor.v1;quiet=0:12"
    assert polled["nextPollMs"] == 300_000
    assert polled["hasMore"] is False

    earlier = issues().answer(SITE, "subako.cursor.v1;quiet=4:8", now=0)
    assert earlier["cursor"] == "subako.cursor.v1;quiet=0:10"
    assert earlier["hasMore"] is True
    assert "nextPollMs" not in earlier

    # An event that does not back off still counts its quiet polls.
    quiet = Echo.answer(SITE, "subako.cursor.v1;quiet=2:0", now=0)
    assert quiet["cursor"] == "subako.cursor.v1;quiet=3:0"
    assert "nextPollMs" not in quiet


def test_an_event_that_backs_off_waits_longer_after_each_quiet_poll() -> None:
    quiet_issues = issues(Backoff.doubling(timedelta(seconds=120), timedelta(seconds=3_600)))
    started = quiet_issues.answer(SITE, None, now=0)
    assert started["cursor"] == "subako.cursor.v1;quiet=0:10"
    assert "nextPollMs" not in started
    found = quiet_issues.answer(SITE, str(started["cursor"]), now=0)
    assert len(found["events"]) == 2  # pyright: ignore[reportArgumentType]
    assert found["cursor"] == "subako.cursor.v1;quiet=0:12"
    # The poll itself asks for five minutes, which outranks the backoff while the count goes on.
    quiet = quiet_issues.answer(SITE, str(found["cursor"]), now=0)
    assert quiet["cursor"] == "subako.cursor.v1;quiet=1:12"
    assert quiet["nextPollMs"] == 300_000


@event(name="tick", backoff=Backoff.doubling(timedelta(seconds=120), timedelta(seconds=600)))
class Ticks:
    """Finds nothing unless its cursor says `new`."""

    @staticmethod
    def start(repo: str) -> str:
        return "idle"

    @staticmethod
    def poll(repo: str, cursor: str) -> Polled[int]:
        return Polled([Occurred("t-1", 1)] if cursor == "new" else [], "idle")


def test_a_backoff_doubles_from_its_first_wait_to_its_longest_and_starts_over() -> None:
    cursor = "subako.cursor.v1;quiet=0:idle"
    waits: list[object] = []
    for _ in range(5):
        polled = Ticks.answer(SITE, cursor, now=0)
        waits.append(polled.get("nextPollMs"))
        cursor = str(polled["cursor"])
    assert waits == [120_000, 240_000, 480_000, 600_000, 600_000]
    assert cursor == "subako.cursor.v1;quiet=5:idle"

    found = Ticks.answer(SITE, "subako.cursor.v1;quiet=5:new", now=0)
    assert len(found["events"]) == 1  # pyright: ignore[reportArgumentType]
    assert "nextPollMs" not in found
    assert found["cursor"] == "subako.cursor.v1;quiet=0:idle"
    # A count too long to double is the longest wait, not an overflow.
    longest = Ticks.answer(SITE, f"subako.cursor.v1;quiet={2**32 - 1}:idle", now=0)
    assert longest["nextPollMs"] == 600_000
    assert longest["cursor"] == f"subako.cursor.v1;quiet={2**32 - 1}:idle"


@pytest.mark.parametrize(
    "cursor",
    ["12", "page:2:after", "subako.cursor.v1;quiet=7:inner", "subako.cursor.v1:", ";quiet=9:", ":", "", "行:1"],
)
def test_a_package_s_cursor_is_read_back_as_it_was_written_whatever_it_holds(cursor: str) -> None:
    written = Held.bare(cursor).with_quiet(3)
    assert Held.read(str(written)) == written
    assert Echo.answer(SITE, str(written), now=0)["cursor"] == f"subako.cursor.v1;quiet=4:{cursor}"


@pytest.mark.parametrize(
    "cursor",
    [
        "10",
        "subako.cursor.v1",
        "subako.cursor.v10:x",
        "subako.cursor.v1;quiet:10",
        "subako.cursor.v1;quiet=1%zz:10",
        "subako.cursor.v1;qu%zzet=1:10",
        "subako.cursor.v1;quiet=1%2:10",
        "subako.cursor.v1quiet=1:10",
    ],
)
def test_a_cursor_this_sdk_did_not_write_is_the_package_s_own(cursor: str) -> None:
    assert Held.read(cursor) == Held.bare(cursor)


def test_a_count_that_is_no_count_is_none_and_a_short_longest_wait_is_the_first() -> None:
    assert Held.read("subako.cursor.v1;quiet=soon:10").quiet() == 0
    assert Held.read("subako.cursor.v1:10").quiet() == 0
    short = Backoff.doubling(timedelta(seconds=120), timedelta(seconds=1))
    assert short.wait(4) == timedelta(seconds=120)
    assert short.wait(0) is None


def test_what_is_kept_beside_a_cursor_is_kept_by_name_and_outlives_what_does_not_know_it() -> None:
    kept = {"quiet": "2", "a;b": "x=y:z", "pct": "100%", "empty": ""}
    held = Held(kept=kept, cursor="page:2")
    assert str(held) == "subako.cursor.v1;a%3Bb=x%3Dy%3Az;empty=;pct=100%25;quiet=2:page:2"
    assert Held.read(str(held)) == held

    with pytest.raises(PollError) as refused:
        issues().answer(SITE, str(held), now=0)
    assert (refused.value.kind, refused.value.message) == (PollErrorKind.FAILED, "ValueError: no such cursor")
    read = Held.read(str(Echo.answer(SITE, str(held), now=0)["cursor"]))
    assert read.cursor == "page:2"
    assert read.quiet() == 3
    assert read.kept["a;b"] == "x=y:z"
    assert len(read.kept) == len(kept)


def test_an_occurrence_keeps_the_time_it_names() -> None:
    @event(name="tick")
    class Named:
        """A tick."""

        @staticmethod
        def start() -> str:
            return "0"

        @staticmethod
        def poll(cursor: str) -> Polled[int]:
            return Polled([Occurred("t-1", 1, at="2026-01-01T00:00:00Z")], "1")

    assert Named.answer({}, "0", now=0)["events"] == [
        {"eventId": "t-1", "name": "tick", "timestamp": "2026-01-01T00:00:00Z", "data": 1}
    ]


@pytest.mark.parametrize(
    ("arguments", "cursor", "kind", "message"),
    [
        ({}, None, PollErrorKind.INVALID_ARGUMENTS, "repo"),
        ({"repo": 7}, "10", PollErrorKind.INVALID_ARGUMENTS, "repo"),
        ({"repo": "acme/gone"}, None, PollErrorKind.FAILED, "LookupError: no such repository"),
        (SITE, "soon", PollErrorKind.FAILED, "ValueError: no such cursor"),
    ],
)
def test_arguments_the_event_does_not_take_are_told_apart_from_its_own_failures(
    arguments: object, cursor: str | None, kind: PollErrorKind, message: str
) -> None:
    with pytest.raises(PollError) as refused:
        issues().answer(arguments, cursor, now=0)
    assert refused.value.kind == kind
    assert message in refused.value.message


@pytest.mark.parametrize(
    ("answered", "message"),
    [
        (Polled([Occurred("t-1", {1, 2})], "1"), "an event's data is not JSON"),
        (Polled[int]([], cast("str", 1)), "poll must answer a str cursor"),
        ({"events": [], "cursor": "1"}, "poll must answer a Polled"),
    ],
)
def test_a_poll_that_answers_what_is_not_json_fails(answered: object, message: str) -> None:
    @event(name="tick")
    class Broken:
        """A tick."""

        @staticmethod
        def start() -> str:
            return 0  # pyright: ignore[reportReturnType]

        @staticmethod
        def poll(cursor: str) -> object:
            return answered

    with pytest.raises(PollError, match=message):
        Broken.answer({}, "0", now=0)
    with pytest.raises(PollError, match="start must answer a str cursor"):
        Broken.answer({}, None, now=0)


async def _later(value: str) -> str:
    return value


def test_start_and_poll_may_be_async() -> None:
    @event(name="tick")
    class Async:
        """A tick."""

        @staticmethod
        async def start() -> str:
            return await _later("0")

        @staticmethod
        async def poll(cursor: str) -> Polled[int]:
            return Polled([], await _later(cursor))

    assert Async.answer({}, None, now=0)["cursor"] == "subako.cursor.v1;quiet=0:0"
    assert Async.answer({}, "subako.cursor.v1;quiet=0:0", now=0)["cursor"] == "subako.cursor.v1;quiet=1:0"


def test_an_event_needs_a_description_and_static_start_and_poll_taking_the_same_arguments() -> None:
    with pytest.raises(ValueError, match="docstring"):

        @event(name="x")
        class Undescribed:
            @staticmethod
            def start() -> str:
                return ""

            @staticmethod
            def poll(cursor: str) -> Polled[int]:
                return Polled([], cursor)

    with pytest.raises(TypeError, match="poll takes start's arguments and cursor"):

        @event(name="x")
        class Mismatched:
            """X."""

            @staticmethod
            def start(repo: str) -> str:
                return ""

            @staticmethod
            def poll(cursor: str) -> Polled[int]:
                return Polled([], cursor)

    with pytest.raises(TypeError, match="start must be a @staticmethod"):

        @event(name="x")
        class Unstatic:
            """X."""

            def start(self) -> str:
                return ""


@pytest.mark.parametrize(
    ("seconds", "timestamp"),
    [
        (0, "1970-01-01T00:00:00Z"),
        (951_782_400, "2000-02-29T00:00:00Z"),
        (951_868_799, "2000-02-29T23:59:59Z"),
        (1_767_225_600, "2026-01-01T00:00:00Z"),
        (1_798_761_599, "2026-12-31T23:59:59Z"),
        (4_107_542_400, "2100-03-01T00:00:00Z"),
        (1.5, "1970-01-01T00:00:01Z"),
        (-1, "1970-01-01T00:00:00Z"),
    ],
)
def test_a_clock_reads_as_a_utc_timestamp(seconds: float, timestamp: str) -> None:
    assert rfc3339(seconds) == timestamp
