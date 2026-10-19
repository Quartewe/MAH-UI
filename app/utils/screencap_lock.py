"""Serialize Python screenshot access to process-shared native capture buffers."""

from contextlib import contextmanager
import threading
from typing import Iterator

import numpy as np
from PIL import Image


_SCREENCAP_LOCK = threading.RLock()


@contextmanager
def screencap_guard() -> Iterator[None]:
    """Keep capture, cached-image reads and their copies in one critical section."""
    with _SCREENCAP_LOCK:
        yield


def _copy_frame(frame):
    if isinstance(frame, np.ndarray):
        if frame.ndim < 2 or not frame.shape[0] or not frame.shape[1]:
            return None
        return np.array(frame, copy=True, order="C")
    if isinstance(frame, Image.Image):
        # All callers consume BGR, including controllers exposing a PIL cache.
        return np.array(np.asarray(frame.convert("RGB"))[..., ::-1], copy=True, order="C")
    return None


def snapshot_cached_image(controller):
    """Return an owned BGR snapshot; an unavailable cache returns None."""
    if controller is None:
        return None
    with screencap_guard():
        try:
            frame = getattr(controller, "cached_image", None)
            return _copy_frame(frame() if callable(frame) else frame)
        except Exception:
            return None


def capture_image(controller):
    """Capture and copy a frame before another Python capture can replace it."""
    if controller is None:
        raise RuntimeError("Controller not initialized")
    with screencap_guard():
        return _copy_frame(controller.post_screencap().wait().get())
