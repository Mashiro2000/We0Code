"""File locking utilities using readers-writer lock pattern"""
import asyncio
from typing import Dict, List, Callable

from pydantic import BaseModel, Field


class LockState(BaseModel):
    """State for a single lock"""
    readers: int = 0
    writer: bool = False
    waiting_readers: List[Callable[[], None]] = Field(default_factory=list)
    waiting_writers: List[Callable[[], None]] = Field(default_factory=list)


class LockManager:
    """Global lock manager maintaining all locks"""

    def __init__(self):
        self.locks: Dict[str, LockState] = {}

    def get(self, key: str) -> LockState:
        """Get or create lock state for a key"""
        if key not in self.locks:
            self.locks[key] = LockState()
        return self.locks[key]

    def process(self, key: str):
        """Process waiting readers/writers after lock release"""
        if key not in self.locks:
            return

        lock = self.locks[key]

        # Don't process if there's an active writer or readers
        if lock.writer or lock.readers > 0:
            return

        # Prioritize writers to prevent starvation
        if lock.waiting_writers:
            next_writer = lock.waiting_writers.pop(0)
            next_writer()
            return

        # Wake up all waiting readers
        while lock.waiting_readers:
            next_reader = lock.waiting_readers.pop(0)
            next_reader()

        # Clean up empty locks
        if (lock.readers == 0 and
                not lock.writer and
                not lock.waiting_readers and
                not lock.waiting_writers):
            del self.locks[key]


# Global lock manager instance
_lock_manager = LockManager()


class ReadLock:
    """Read lock context manager (allows multiple concurrent readers)"""

    def __init__(self, key: str, lock_state: LockState, manager: LockManager):
        self.key = key
        self.lock_state = lock_state
        self.manager = manager

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        self.lock_state.readers -= 1
        self.manager.process(self.key)


class WriteLock:
    """Write lock context manager (exclusive access)"""

    def __init__(self, key: str, lock_state: LockState, manager: LockManager):
        self.key = key
        self.lock_state = lock_state
        self.manager = manager

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        self.lock_state.writer = False
        self.manager.process(self.key)


class Lock:
    """
    File locking namespace providing read/write lock methods

    - Multiple readers can hold lock simultaneously
    - Only one writer can hold lock (exclusive)
    - Writers are prioritized to prevent starvation
    """

    @staticmethod
    async def read(key: str) -> ReadLock:
        """
        Acquire a read (shared) lock

        Args:
            key: File path or unique identifier

        Returns:
            ReadLock context manager
        """
        lock_state = _lock_manager.get(key)

        # Create a future to wait for lock acquisition
        future: asyncio.Future[ReadLock] = asyncio.Future()

        def acquire_read_lock():
            lock_state.readers += 1
            if not future.done():
                future.set_result(ReadLock(key, lock_state, _lock_manager))

        # If no writer and no waiting writers, acquire immediately
        if not lock_state.writer and not lock_state.waiting_writers:
            acquire_read_lock()
        else:
            # Otherwise, queue this reader
            lock_state.waiting_readers.append(acquire_read_lock)

        return await future

    @staticmethod
    async def write(key: str) -> WriteLock:
        """
        Acquire a write (exclusive) lock

        Args:
            key: File path or unique identifier

        Returns:
            WriteLock context manager
        """
        lock_state = _lock_manager.get(key)

        # Create a future to wait for lock acquisition
        future: asyncio.Future[WriteLock] = asyncio.Future()

        def acquire_write_lock():
            lock_state.writer = True
            if not future.done():
                future.set_result(WriteLock(key, lock_state, _lock_manager))

        # If no writer and no readers, acquire immediately
        if not lock_state.writer and lock_state.readers == 0:
            acquire_write_lock()
        else:
            # Otherwise, queue this writer
            lock_state.waiting_writers.append(acquire_write_lock)

        return await future
