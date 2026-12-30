"""DatabasePool.acquire contract: async-with and await both work."""

import pytest
from db import DatabasePool


class _Ctx:
    async def __aenter__(self):
        return "conn"

    async def __aexit__(self, *exc):
        return False

    def __await__(self):
        async def _get():
            return "conn"

        return _get().__await__()


class _FakePool:
    def acquire(self):
        return _Ctx()


@pytest.mark.asyncio
async def test_acquire_async_with_and_await():
    pool = DatabasePool()
    pool._pool = _FakePool()
    async with pool.acquire() as conn:
        assert conn == "conn"
    assert await pool.acquire() == "conn"


def test_acquire_before_init_raises():
    with pytest.raises(RuntimeError):
        DatabasePool().acquire()
