# subako-function-sdk

Write Subako function packages in Python. Each tool becomes a function an agent can call, and each event something a session can subscribe to.

```python
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import quote

from subako_function_sdk import Param, http, serve, tool


@dataclass
class Stars:
    stars: int


@tool
def repo(owner: Annotated[str, Param("GitHub owner")], name: str) -> Stars:
    """A GitHub repository's stars."""
    # The model chooses owner and name, so quote them: ".." would otherwise reach another path.
    url = f"https://api.github.com/repos/{quote(owner, safe='')}/{quote(name, safe='')}"
    found = http.get(url, headers={"user-agent": "my-function"})
    return Stars(stars=found.json()["stargazers_count"])


serve([repo])
```

- The function's name is the tool's name and its docstring is the description the model reads.
- Type hints become the JSON Schema of the arguments, and arguments are checked against them: `str`, `int`, `float`, `bool`, `list[T]`, `Literal[...]`, `StrEnum`, `X | None`, dataclasses, and `Annotated[T, Param("...")]` for descriptions. A dataclass return, or an `Answer` of one, also becomes the output schema.
- A raised exception becomes a result the model reads with `isError` set. `async def` tools work too.
- `http` is the only way out to the network. The worker sends each request for the function: only https, only to hosts the agent's function grant allows, and with any stored credential the grant names for that origin attached on the way out. A module has no sockets, so database drivers, WebSockets and any other protocol cannot connect. `save_to=` and `VolumeFile` move large or binary bodies through `/volume`.
- `answer(value).with_image_file(path)` shows the model an image from `/volume`. Files are plain `open()` / `pathlib`.
- `print()` goes to the logs; stdout carries only the protocol.

## Events

A package can also tell a session when something happens, with nobody calling a tool: it offers events in MCP's [Events extension](https://modelcontextprotocol.io/extensions/events/overview), and an agent that is allowed to subscribes its session to one. An event is a class with a static `start` and `poll`; its docstring is the description the model reads, and `start`'s parameters are the arguments that narrow a subscription.

```python
from datetime import timedelta

from subako_function_sdk import Backoff, Occurred, Param, Polled, event, serve


@event(name="issue.opened", backoff=Backoff.doubling(timedelta(minutes=2), timedelta(hours=1)))
class IssueOpened:
    """A new issue is opened in the repository."""

    @staticmethod
    def start(repo: Annotated[str, Param("owner/name")]) -> str:
        # Where a subscription starts: the newest issue there is now.
        return str(latest_issue(repo))

    @staticmethod
    def poll(repo: str, cursor: str) -> Polled[Issue]:
        # The issues opened since the one `cursor` names.
        found = issues_after(repo, int(cursor))
        events = [Occurred(f"issue-{issue.number}", issue) for issue in found]
        return Polled(events, str(found[-1].number if found else cursor))


serve([repo], events=[IssueOpened])
```

- Subako runs `start` once when a session subscribes and keeps the cursor it answers, so a subscription never replays what happened before it. From then on it runs `poll` with the cursor the run before answered, a minute after it unless the package asks for longer: `Polled(..., poll_again_in=timedelta(...))` for one poll, or `backoff` for the event, which doubles the wait after each poll that finds nothing.
- The cursor is all a poll keeps: no volume is mounted. An occurrence's id must be the same every time it is reported, since a poll whose answer was lost is asked again from the same cursor. `Occurred(..., at="2026-01-01T00:00:00Z")` says when it happened; left out, it is when the poll ran.
- Either function runs for 20 seconds at most, and a poll reports at most 20 occurrences; with more waiting, report 20 and the cursor after them with `more=True`.
- An exception from `poll` fails that poll, which is asked again later with the same cursor. From `start`, or arguments that do not match its parameters, it refuses the subscription, and the agent reads its message.
- Every poll is charged, and a subscription goes on until it is ended, so an event that can wait longer between polls should say so.

## Building and uploading

Put a `subako-package.json` (`{"abi": 1, "name": ..., "description": ...}`) beside `main.py`, then:

```sh
uvx subako-function-sdk build   # writes dist/
uvx subako-function-sdk pack    # packs dist/ into <name>.tar.gz
subako function create <name>.tar.gz   # or: subako function push <function-id> <name>.tar.gz
```

Dependencies in `uv.lock` ship with the package; they must be pure Python. Code runs on CPython 3.15 compiled to WebAssembly, so these are unavailable: compiled packages (numpy, pydantic, cryptography), requests/httpx (use `http`), and from the standard library `ssl`, `socket`, `http.client`, `urllib.request`, `zlib`/`gzip`, `sqlite3`, `ctypes`, threads, `subprocess` and `multiprocessing`. Add `tzdata` for `zoneinfo` time zones.

See [examples/github](examples/github).

## Development

```sh
runtime/build.sh       # builds the shared module.wasm and lib.zip (see runtime/README.md)
uv run pytest          # unit, server, packaging and e2e tests; tests/e2e/test_subako_cli.py also needs `subako` on PATH
uv run ruff format --check && uv run ruff check && uv run pyright
```

## License

Licensed under either of [Apache License, Version 2.0](LICENSE-APACHE) or [MIT license](LICENSE-MIT) at your option.

The runtime the wheel ships, and every package it builds, also holds CPython and the libraries it is built with, under their own licenses: see [the third-party licenses](src/subako_function_sdk_build/_licenses/README.md). `build` copies those notices into each package.
