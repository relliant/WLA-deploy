"""Background Revo2 drive loop used by the glove visualization.

This module owns the asyncio/threading bridge for real-hand teleop. It imports
``Revo2Hand`` lazily inside the default factory so importing GUI modules remains
side-effect free and does not open serial hardware.
"""
from __future__ import annotations

import asyncio
import threading

from .safety import clamp_positions


class TeleopDriver:
    """Drive the real Revo2 hand from a GUI thread asynchronously.

    The driver runs a private asyncio loop on a background daemon thread. GUI
    code submits a 6-channel target vector; the driver coalesces to the newest
    target and sends only safety-clamped commands to the hand.
    """

    def __init__(self, hand_factory=None, move_ms=100, poll_hz=30.0):
        self._hand_factory = hand_factory
        self._move_ms = int(move_ms)
        self._poll_dt = 1.0 / float(poll_hz)
        self._target = None
        self._target_lock = threading.Lock()
        self._observation = None
        self._observation_lock = threading.Lock()
        self._stop = threading.Event()
        self._loop = None
        self._thread = None
        self.connected = False
        self.error = None

    async def _default_factory(self):
        from revo2_control import Revo2Hand  # lazy: no top-level hardware import
        return await Revo2Hand.connect()

    def submit(self, positions):
        """Thread-safe: set the latest target 6-vector after safety clamp."""
        with self._target_lock:
            self._target = clamp_positions(positions)

    def _take_target(self):
        with self._target_lock:
            t = self._target
            self._target = None
            return t

    def _set_observation(self, obs):
        with self._observation_lock:
            self._observation = obs

    def latest_observation(self):
        """Most recent motor-current + touch snapshot, or None if unavailable."""
        with self._observation_lock:
            return self._observation

    async def _read_observation(self, hand):
        read_obs = getattr(hand, "read_observation", None)
        if read_obs is not None:
            return await read_obs()
        read_state = getattr(hand, "read_state", None)
        if read_state is None:
            return None
        state = await read_state()
        touch = None
        touch_error = None
        read_touch = getattr(hand, "read_touch", None)
        if read_touch is not None:
            try:
                touch = await read_touch()
            except Exception as e:
                touch_error = str(e)
        from .hand import HandObservation
        return HandObservation(state=state, touch=touch, touch_error=touch_error)

    async def _arun(self):
        try:
            if self._hand_factory is not None:
                hand = self._hand_factory()
                if asyncio.iscoroutine(hand):
                    hand = await hand
            else:
                hand = await self._default_factory()
            await hand.set_unit_mode_normalized()
            enable_touch = getattr(hand, "enable_touch_sensors", None)
            if enable_touch is not None:
                try:
                    await enable_touch(bits=0x1F)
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
                    obs = await self._read_observation(hand)
                    if obs is not None:
                        self._set_observation(obs)
                except Exception:
                    pass
                tgt = self._take_target()
                if tgt is not None:
                    await hand.move(tgt, [self._move_ms] * 6,
                                    min_ms=self._move_ms,
                                    max_ms=self._move_ms)
                await asyncio.sleep(self._poll_dt)
        finally:
            try:
                await hand.open_hand()
            except Exception:
                pass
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

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def join(self, timeout=None):
        if self._thread is not None:
            self._thread.join(timeout)
