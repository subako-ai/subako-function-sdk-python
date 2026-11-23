import asyncio
import selectors
from asyncio.selector_events import BaseSelectorEventLoop
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Coroutine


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


def run(coroutine: Coroutine[object, object, object]) -> object:
    """Run `coroutine` to its end on a `WasiLoop`."""
    return asyncio.run(coroutine, loop_factory=WasiLoop)
