import asyncio
import inspect
import selectors
from asyncio.selector_events import BaseSelectorEventLoop


class WasiLoop(BaseSelectorEventLoop):
    """An event loop without the self-pipe, which needs `socketpair` and so cannot start on WASI."""

    def __init__(self) -> None:
        super().__init__(selectors.PollSelector())

    def _make_self_pipe(self) -> None:
        pass

    def _close_self_pipe(self) -> None:
        pass

    def _write_to_self(self) -> None:
        pass


def settle(returned: object) -> object:
    """Return `returned`, first running it to the end on a `WasiLoop` when it is a coroutine."""
    if inspect.iscoroutine(returned):
        return asyncio.run(returned, loop_factory=WasiLoop)
    return returned
