"""`app.made.Made`: what is costly to make is made once per version, however many ask for it at once."""

import asyncio

import pytest

from app.made import Made


async def test_asked_together_it_is_made_once():
    made: Made[int] = Made()
    calls = 0
    gate = asyncio.Event()

    async def make() -> int:
        nonlocal calls
        calls += 1
        await gate.wait()
        return 42

    waiting = [asyncio.create_task(made.get(1, "v1", make)) for _ in range(5)]
    await asyncio.sleep(0)
    gate.set()
    assert await asyncio.gather(*waiting) == [42] * 5
    assert calls == 1
    assert await made.get(1, "v1", make) == 42 and calls == 1  # kept
    assert await made.get(1, "v2", make) == 42 and calls == 2  # another version: made anew


async def test_a_failure_is_told_to_all_who_waited_and_not_kept():
    made: Made[int] = Made()
    gate = asyncio.Event()

    async def broken() -> int:
        await gate.wait()
        raise RuntimeError("no")

    waiting = [asyncio.create_task(made.get(1, "v", broken)) for _ in range(3)]
    await asyncio.sleep(0)
    gate.set()
    for result in await asyncio.gather(*waiting, return_exceptions=True):
        assert isinstance(result, RuntimeError)

    async def fine() -> int:
        return 7

    assert await made.get(1, "v", fine) == 7


async def test_the_maker_cancelled_the_others_are_not_left_waiting():
    made: Made[int] = Made()

    async def slow() -> int:
        await asyncio.sleep(10)
        return 1

    first = asyncio.create_task(made.get(1, "v", slow))
    await asyncio.sleep(0)
    second = asyncio.create_task(made.get(1, "v", slow))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(second, 1)


async def test_refresh_releases_old_value_before_making_new_one():
    """Dropping the stale cached object before awaiting `make()` prevents a 2x RAM peak during refresh."""
    import gc
    import weakref

    class Payload:
        pass

    made: Made[Payload] = Made()
    ref_box: list[weakref.ref[Payload]] = []

    async def make_first() -> Payload:
        obj = Payload()
        ref_box.append(weakref.ref(obj))
        return obj

    await made.get(1, "v1", make_first)
    gc.collect()
    assert ref_box[0]() is not None  # held by cache

    alive_during_make: list[bool] = []

    async def make_second() -> Payload:
        gc.collect()
        alive_during_make.append(ref_box[0]() is not None)
        return Payload()

    await made.get(1, "v2", make_second)
    assert alive_during_make == [False]
