import asyncio
import inspect
from collections.abc import Awaitable, Callable
from typing import Any, cast, Dict

from loguru import logger
from pydantic import BaseModel

type Dispose[T] = Callable[[T], Awaitable[None] | None]


class Entry[T](BaseModel):
    state: T
    dispose: Dispose[T] | None = None


class State:
    _records_by_key: Dict[str, Dict[Any, Entry[Any]]] = {}

    @classmethod
    def create[T](
            cls,
            root: Callable[[], str],
            init: Callable[[], T],
            dispose: Dispose[T] | None = None,
    ) -> Callable[[], T]:
        def getter() -> T:
            key = root()
            entries = cls._records_by_key.get(key)
            if entries is None:
                entries = {}
                cls._records_by_key[key] = entries

            exists = entries.get(init)
            if exists is not None:
                return cast(T, exists.state)

            state = init()
            entries[init] = Entry(state=state, dispose=cast(Dispose[Any] | None, dispose))
            return state

        return getter

    @classmethod
    async def dispose(cls, key: str) -> None:
        entries = cls._records_by_key.get(key)
        if entries is None:
            return

        async def _run(e: Entry[Any]) -> None:
            if e.dispose is None:
                return
            try:
                if inspect.iscoroutinefunction(e.dispose):
                    await e.dispose(e.state)
                else:
                    await asyncio.to_thread(e.dispose, e.state)
            except Exception as ex:
                logger.error(f"error while disposing state, key={key}, error={ex}")

        logger.info(f"waiting for state disposal to complete, key={key}")

        disposal_finished = False

        async def _warn_if_slow() -> None:
            await asyncio.sleep(10)
            if not disposal_finished:
                logger.warning(f"state disposal is taking an unusually long time, key={key}")

        warn_task = asyncio.create_task(_warn_if_slow())
        await asyncio.gather(*[_run(entry) for entry in entries.values()])
        warn_task.cancel()
        disposal_finished = True

        entries.clear()
        del cls._records_by_key[key]

        logger.info(f"state disposal completed, key={key}")
