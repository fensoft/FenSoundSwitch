"""Read-only sampled audio peaks; no recording, control writes or Tk calls."""
from __future__ import annotations

from collections import deque
import logging
import math
import threading
import time
from typing import Callable

LOGGER = logging.getLogger(__name__)


def validate_source(value: object) -> str | dict[str, str]:
    if isinstance(value, str) and value in ('auto', 'off'):
        return value
    if (isinstance(value, dict) and set(value) == {'endpoint_id', 'display_name'}
            and all(isinstance(item, str) and item.strip() and len(item) <= 1024 for item in value.values())):
        return {key: item.strip() for key, item in value.items()}
    raise ValueError('Select an audio level source: automatic, off, or a Windows endpoint.')


def make_peak_reader(source: object, provider: object) -> Callable[[], float] | None:
    source = validate_source(source)
    if source == 'off':
        return None
    if source == 'auto':
        read = getattr(provider, 'read_audio_peak', None)
        return read if callable(read) else None
    endpoint_id = source['endpoint_id']
    def read_endpoint() -> float:
        import core_audio
        return core_audio.read_endpoint_peak(endpoint_id)
    return read_endpoint


class RollingPeak:
    def __init__(self) -> None:
        self.samples: deque[tuple[float, float]] = deque()

    def sample(self, now: float, value: float) -> int:
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError('Audio peak must be finite and between zero and one.')
        while self.samples and self.samples[0][0] <= now - 10:
            self.samples.popleft()
        while self.samples and self.samples[-1][1] <= value:
            self.samples.pop()
        self.samples.append((now, value))
        return int(self.samples[0][1] * 100 + .5)


class AudioLevelSampler:
    def __init__(self, read: Callable[[], float], publish: Callable[[float | None], None]) -> None:
        self.read = read
        self.publish = publish
        self.peak = RollingPeak()
        self.stopped = threading.Event()
        self.thread: threading.Thread | None = None
        self.next_publish = 0.0
        self.available: bool | None = None
        self.last_published: int | None = None

    def tick(self, now: float) -> None:
        if self.stopped.is_set():
            return
        try:
            value = self.peak.sample(now, self.read())
            available = True
        except Exception as exc:
            self.peak.samples.clear()
            value, available = None, False
            if self.available is not False:
                LOGGER.warning('Audio level unavailable (%s).', type(exc).__name__)
        changed = available != self.available
        if changed and available:
            LOGGER.info('Audio level measurement available.')
        self.available = available
        if self.stopped.is_set():
            return
        # Publish rises at sampling speed; small falls hold the last accepted
        # integer. Heartbeats repeat that value to preserve UI/HA freshness.
        significant = value is not None and (self.last_published is None
            or value > self.last_published
            or value < self.last_published and value * 100 <= self.last_published * 95)
        outgoing = value if value is None or significant or changed else self.last_published
        if now >= self.next_publish or changed or significant:
            self.next_publish = now + 1
            try:
                self.publish(outgoing)
                self.last_published = outgoing
            except Exception as exc:
                LOGGER.warning('Audio level publication failed (%s).', type(exc).__name__)

    def start(self) -> None:
        if self.thread is not None or self.stopped.is_set():
            return
        def run() -> None:
            while not self.stopped.is_set():
                self.tick(time.monotonic())
                self.stopped.wait(.05)
        self.thread = threading.Thread(target=run, name='route-audio-level', daemon=True)
        self.thread.start()

    def stop(self, timeout: float = 0.0) -> bool:
        self.stopped.set()
        if self.thread is not None:
            self.thread.join(max(0.0, timeout))
            return not self.thread.is_alive()
        return True
