import inspect
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import AsyncIterator


@asynccontextmanager
async def defer(fn: Callable[[], None | Awaitable[None]]) -> AsyncIterator[None]:
    try:
        yield
    finally:
        result = fn()
        if inspect.isawaitable(result):
            await result
