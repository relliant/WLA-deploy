"""Best-effort SDK call evidence, independent of control and tactile storage.

Producers only enqueue bounded records without waiting. One owned spawn process
per agent writes a new diagnostic file; failure or saturation loses diagnostics,
never a motor command. These are Python SDK boundaries, not serial TX/RX or
device acquisition timestamps. Importing this module starts nothing.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
import multiprocessing
import os
from pathlib import Path
import queue
import time
from typing import Any, Awaitable, Callable, Iterator
import uuid

SCHEMA = "revo2.sdk_diagnostic.v1"
QUEUE_RECORDS = 2048
MAX_RECORD_BYTES = 4096
MAX_FILE_BYTES = 128 * 1024 * 1024
_trace: ContextVar[SDKTrace | None] = ContextVar("revo2_sdk_trace", default=None)
_call: ContextVar[int | None] = ContextVar("revo2_sdk_call", default=None)


class SDKTrace:
    def __init__(self, target_queue: Any, *, side: str, port: str, slave_id: int):
        self.queue = target_queue
        self.side, self.port, self.slave_id = side, port, slave_id
        self.pid = os.getpid()
        self.worker_boot_id = str(uuid.uuid4())
        self.connection_attempt = 0
        self.record_sequence = 0
        self.call_sequence = 0
        self.dropped_records = 0
        self.context: Callable[[], dict[str, Any]] = dict

    def emit(self, event: str, **fields: Any) -> None:
        """No file/stdout writes, sleeps, waits or control-queue access here."""
        try:
            self.record_sequence += 1
            packet = dict(
                schema=SCHEMA, event=event, side=self.side, port=self.port,
                slave_id=self.slave_id, pid=self.pid, worker_boot_id=self.worker_boot_id,
                connection_attempt=self.connection_attempt,
                record_sequence=self.record_sequence, dropped_records=self.dropped_records,
                monotonic_ns=time.monotonic_ns(), wall_time_ns=time.time_ns(),
                **fields,
            )
            self.queue.put_nowait(packet)
        except Exception:
            self.dropped_records += 1

    def new_connection(self) -> None:
        self.connection_attempt += 1
        self.emit("connection_attempt")


def current_trace() -> SDKTrace | None:
    return _trace.get()


@contextmanager
def trace_scope(trace: SDKTrace | None) -> Iterator[None]:
    token = _trace.set(trace)
    try:
        yield
    finally:
        _trace.reset(token)


def _result_snapshot(value: Any) -> Any:
    # Never repr() an opaque SDK client or copy unbounded tactile payloads.
    if type(value) in (tuple, list) and len(value) <= 32:
        if all(type(v) in (int, float, bool, str) for v in value):
            return list(value)
    if all(hasattr(value, name) for name in ("positions", "speeds", "currents", "states")):
        return {
            name: [int(v) for v in getattr(value, name)[:6]]
            for name in ("positions", "speeds", "currents", "states")
        }
    if hasattr(value, "valid") and hasattr(value, "error"):
        return dict(valid=bool(value.valid), error=str(value.error)[:512])
    return None


async def traced_call(
    operation: str, awaitable: Awaitable[Any], *, timeout_seconds: float | None = None,
    arguments: dict[str, Any] | None = None,
) -> Any:
    """Observe exactly the supplied awaitable; never retry or change its timeout."""
    trace = current_trace()
    if trace is None:
        return await awaitable
    try:
        trace.call_sequence += 1
        call_id = trace.call_sequence
        context = dict(trace.context())
        connection_attempt = trace.connection_attempt
        fields = dict(
            operation=operation, call_id=call_id, parent_call_id=_call.get(),
            context=context, timeout_seconds=timeout_seconds,
            arguments=arguments or {},
        )
        started_ns = time.monotonic_ns()
        trace.emit("call_start", **fields)
    except Exception:
        return await awaitable
    token = _call.set(call_id)
    try:
        value = await awaitable
    except BaseException as exc:
        try:
            outcome = (
                "cancelled" if isinstance(exc, asyncio.CancelledError) else
                "timeout" if isinstance(exc, asyncio.TimeoutError)
                or type(exc).__name__ == "SDKOperationTimeout" else "error"
            )
            trace.emit(
                "call_end", **fields, outcome=outcome,
                started_connection_attempt=connection_attempt,
                duration_ns=time.monotonic_ns() - started_ns,
                error_type=type(exc).__name__, error=str(exc)[:512],
            )
        except Exception:
            pass
        raise
    else:
        try:
            trace.emit(
                "call_end", **fields, outcome="ok",
                started_connection_attempt=connection_attempt,
                duration_ns=time.monotonic_ns() - started_ns,
                result=_result_snapshot(value), result_scope="python_sdk_return",
            )
        except Exception:
            pass
        return value
    finally:
        _call.reset(token)


def _writer_main(
    path: str, records: Any, status: Any, stopped: Any,
    expected_sides: tuple[str, ...], expected_workers: Any,
) -> None:
    descriptor = None
    written = 0
    rejected = 0
    starts: set[str] = set()
    ends: set[str] = set()
    capped = False
    sides: set[str] = set()
    sequence: dict[str, int] = {}
    unmatched_calls = 0

    def write(packet: dict[str, Any]) -> None:
        nonlocal written
        data = (json.dumps(packet, separators=(",", ":")) + "\n").encode()
        if len(data) > MAX_RECORD_BYTES:
            raise ValueError("oversized diagnostic record")
        view = memoryview(data)
        while view:
            count = os.write(descriptor, view)
            if count <= 0:
                raise OSError("diagnostic write made no progress")
            view = view[count:]
        written += len(data)

    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        write(dict(schema=SCHEMA, event="writer_start", pid=os.getpid(),
                   wall_time_ns=time.time_ns(), monotonic_ns=time.monotonic_ns(),
                   max_file_bytes=MAX_FILE_BYTES, queue_records=QUEUE_RECORDS,
                   observation_scope="python_sdk_boundary_not_serial_tx_rx"))
        status.put_nowait(dict(state="ready", path=path))
        while True:
            try:
                packet = records.get(timeout=.1)
            except queue.Empty:
                if stopped.is_set():
                    break
                continue
            if written >= MAX_FILE_BYTES - MAX_RECORD_BYTES:
                capped = True
                rejected += 1
                continue
            encoded = json.dumps(packet, separators=(",", ":")).encode()
            if len(encoded) + 1 > MAX_RECORD_BYTES:
                rejected += 1
                continue
            worker_id = packet.get("worker_boot_id", "")
            starts.add(worker_id)
            sides.add(packet.get("side", ""))
            if packet.get("record_sequence") != sequence.get(worker_id, 0) + 1:
                capped = True
            sequence[worker_id] = packet.get("record_sequence", 0)
            if packet.get("event") == "worker_end":
                ends.add(worker_id)
            elif packet.get("event") == "call_start":
                unmatched_calls += 1
            elif packet.get("event") == "call_end":
                unmatched_calls -= 1
            if packet.get("dropped_records", 0):
                capped = True
            write(packet)
        complete = (not capped and not rejected and not unmatched_calls
                    and starts <= ends and set(expected_sides) <= sides
                    and len(starts) == expected_workers.value)
        footer = dict(schema=SCHEMA, event="writer_end", state="closed", complete=complete,
                      rejected_records=rejected, file_limit_reached=written >= MAX_FILE_BYTES - MAX_RECORD_BYTES,
                      workers_started=len(starts), workers_ended=len(ends),
                      expected_workers=expected_workers.value,
                      expected_sides=expected_sides, observed_sides=sorted(sides),
                      unmatched_calls=unmatched_calls,
                      monotonic_ns=time.monotonic_ns(), wall_time_ns=time.time_ns())
        write(footer)
        os.fsync(descriptor)
        status.put_nowait(dict(footer, path=path, bytes_written=written))
    except Exception as exc:
        try:
            status.put_nowait(dict(state="unavailable", complete=False, path=path,
                                   error=f"{type(exc).__name__}:{exc}"[:512]))
        except Exception:
            pass
    finally:
        if descriptor is not None:
            os.close(descriptor)


@dataclass
class DiagnosticWriter:
    queue: Any
    process: Any
    status: Any
    stopped: Any
    path: str
    expected_workers: Any

    def expect_worker(self) -> None:
        # Only the parent factory increments this; no writer/worker lock and
        # no diagnostic queue slot is required to account for a new owner.
        self.expected_workers.value += 1

    def close(self) -> dict[str, Any]:
        # Call only after hand workers have stopped. An unavailable diagnostic
        # disk never extends the hand/controller stop path.
        self.stopped.set()
        self.process.join(.5)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(.1)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(.1)
        receipt: dict[str, Any] = dict(state="incomplete", complete=False, path=self.path)
        while True:
            try:
                receipt = self.status.get_nowait()
            except queue.Empty:
                break
        if receipt["state"] != "closed":
            receipt["complete"] = False
        self.queue.cancel_join_thread()
        self.queue.close()
        self.status.close()
        return receipt


def start_diagnostic_writer(
    path: Path, *, context: Any = None, expected_sides: tuple[str, ...] = (),
) -> DiagnosticWriter:
    ctx = context or multiprocessing.get_context("spawn")
    if ctx.get_start_method() != "spawn":
        raise ValueError("SDK diagnostics require spawn")
    records, status, stopped = ctx.Queue(maxsize=QUEUE_RECORDS), ctx.Queue(maxsize=2), ctx.Event()
    expected_workers = ctx.RawValue("q", 0)
    process = ctx.Process(target=_writer_main, args=(str(path), records, status, stopped, expected_sides, expected_workers),
                          name="revo2-sdk-diagnostics", daemon=True)
    try:
        process.start()
    except BaseException:
        records.close()
        status.close()
        raise
    return DiagnosticWriter(records, process, status, stopped, str(path), expected_workers)
