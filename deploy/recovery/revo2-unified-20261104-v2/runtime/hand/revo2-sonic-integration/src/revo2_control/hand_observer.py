"""Read-only Revo2 hand observation loop for visualization.

This module owns the no-motion path: connect to the hand, enable touch sensors
if the SDK supports them, poll motor current + touch state, and publish the
latest snapshot for a GUI/HUD. It deliberately never calls move/open_hand.
"""
from __future__ import annotations

import asyncio
import threading
from typing import Optional

from .hand import HandObservation


class HandObserver:
    """Background read-only observation loop around ``Revo2Hand``."""

    def __init__(self, hand_factory=None, poll_hz: float = 10.0,
                 enable_touch: bool = True):
        self._hand_factory = hand_factory
        self._poll_dt = 1.0 / float(poll_hz)
        self._enable_touch = bool(enable_touch)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._loop = None
        self._observation: Optional[HandObservation] = None
        self._observation_lock = threading.Lock()
        self.connected = False
        self.error = None

    async def _default_factory(self):
        from .hand import Revo2Hand  # lazy: no SDK import until started
        return await Revo2Hand.connect()

    def _set_observation(self, obs: HandObservation) -> None:
        with self._observation_lock:
            self._observation = obs

    def latest_observation(self) -> Optional[HandObservation]:
        with self._observation_lock:
            return self._observation

    async def _connect_hand(self):
        if self._hand_factory is not None:
            hand = self._hand_factory()
            if asyncio.iscoroutine(hand):
                hand = await hand
            return hand
        return await self._default_factory()

    async def _arun(self):
        try:
            hand = await self._connect_hand()
            if self._enable_touch:
                enable = getattr(hand, "enable_touch_sensors", None)
                if enable is not None:
                    try:
                        await enable(bits=0x1F)
                    except Exception:
                        pass
            self.connected = True
        except Exception as e:
            self.error = e
            self.connected = False
            return

        try:
            while not self._stop.is_set():
                try:
                    obs = await hand.read_observation()
                    self._set_observation(obs)
                except Exception as e:
                    self.error = e
                await asyncio.sleep(self._poll_dt)
        finally:
            try:
                await hand.close()
            except Exception:
                pass
            self.connected = False

    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._arun())
        self._loop.close()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def join(self, timeout=None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)
