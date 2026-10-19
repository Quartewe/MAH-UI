import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
from PIL import Image

from app.utils.screencap_lock import capture_image, snapshot_cached_image


def test_captures_from_two_controllers_share_one_lock_and_own_their_pixels():
    buffer = np.zeros((2, 3, 3), dtype=np.uint8)
    entered = threading.Event()
    release = threading.Event()
    second_entered = threading.Event()

    def first_capture():
        buffer.fill(11)
        entered.set()
        assert release.wait(2)
        return SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: buffer))

    def second_capture():
        second_entered.set()
        buffer.fill(22)
        return SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: buffer))

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(capture_image, SimpleNamespace(post_screencap=first_capture))
        assert entered.wait(1)
        second = pool.submit(capture_image, SimpleNamespace(post_screencap=second_capture))
        assert not second_entered.wait(0.05)
        release.set()
        a, b = first.result(2), second.result(2)
    assert np.all(a == 11)
    assert np.all(b == 22)
    assert a.flags.c_contiguous and b.flags.c_contiguous
    assert not np.shares_memory(a, buffer)


def test_cached_snapshot_waits_for_active_capture():
    entered, release, cache_read = (threading.Event() for _ in range(3))
    buffer = np.zeros((2, 3, 3), dtype=np.uint8)

    def post_screencap():
        entered.set()
        assert release.wait(2)
        buffer.fill(37)
        return SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: buffer))

    class Controller:
        @property
        def cached_image(self):
            cache_read.set()
            return buffer

    with ThreadPoolExecutor(2) as pool:
        capture = pool.submit(capture_image, SimpleNamespace(post_screencap=post_screencap))
        assert entered.wait(1)
        cache = pool.submit(snapshot_cached_image, Controller())
        assert not cache_read.wait(0.05)
        release.set()
        capture.result(2)
        snapshot = cache.result(2)
    buffer.fill(0)
    assert np.all(snapshot == 37)


def test_callable_strided_cache_and_pil_cache_return_owned_bgr():
    buffer = np.arange(18, dtype=np.uint8).reshape(2, 3, 3)
    snapshot = snapshot_cached_image(SimpleNamespace(cached_image=lambda: buffer[:, ::-1]))
    expected = buffer[:, ::-1].copy()
    buffer.fill(0)
    np.testing.assert_array_equal(snapshot, expected)
    assert snapshot.flags.c_contiguous
    pil = Image.new("RGB", (2, 1), (10, 20, 30))
    snapshot = snapshot_cached_image(SimpleNamespace(cached_image=pil))
    pil.paste((0, 0, 0), (0, 0, 2, 1))
    np.testing.assert_array_equal(snapshot, [[[30, 20, 10], [30, 20, 10]]])


def test_empty_or_unavailable_cache_returns_none():
    assert snapshot_cached_image(None) is None
    assert snapshot_cached_image(SimpleNamespace(cached_image=np.zeros((0, 2, 3)))) is None

    class Unavailable:
        @property
        def cached_image(self):
            raise RuntimeError("no cached image")

    assert snapshot_cached_image(Unavailable()) is None
