"""Linux foreground workers, with fail-closed ownership and per-attempt evidence.

The caller validates assets and supplies a whitelisted argv and the *complete*
clean environment. This module never resolves models, imports a runtime, changes
argv/env, contacts a robot, or signals a process by a bare PID. A successful
receipt alone remains ``starting``. A supplied smoke callback must complete
successfully before ``ready`` is recorded (returning False is a failure).

Callbacks receive copies of the snapshot. They run in daemon threads so the
foreground monitor can enforce its deadline and respond to stop/signals. A
callback must bound its own I/O; Python cannot forcibly cancel callback threads.
Only the direct foreground worker is owned, not arbitrary child processes.
"""
import copy
import ctypes
import errno
import http.client
import json
import math
import os
from pathlib import Path
import queue
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid

from .errors import Code, DeployError, require
from .io import atomic_json, digest, locked, now, read_json

_ACTIVE = {"starting", "ready"}
_MAX_RECEIPT = 1024 * 1024
# Linux sets PF_EXITING before dropping the task's mm/cmdline, and before
# publishing exit to waitpid/pidfds. Z/X alone miss that teardown interval.
_PF_EXITING = 0x00000004


def _pidfd_open(pid):
    """Use libc on Python builds that omit os.pidfd_open, never os.kill."""
    require(sys.platform == "linux", "Worker ownership requires Linux", Code.UNSUPPORTED)
    require(hasattr(signal, "pidfd_send_signal"), "pidfd signaling is unavailable", Code.UNSUPPORTED)
    if hasattr(os, "pidfd_open"):
        return os.pidfd_open(pid, 0)
    libc = ctypes.CDLL(None, use_errno=True)
    fn = getattr(libc, "pidfd_open", None)
    if fn is not None:
        fn.argtypes = [ctypes.c_int, ctypes.c_uint]
        fn.restype = ctypes.c_int
        fd = fn(pid, 0)
    else:
        # Older glibc and some Python distributions omit the wrapper even when
        # the Linux kernel supports pidfds. These ABIs use syscall number 434.
        require(os.uname().machine in {"x86_64", "aarch64", "i386", "i686", "armv7l", "riscv64"},
                "pidfd_open wrapper is unavailable on this architecture", Code.UNSUPPORTED)
        libc.syscall.restype = ctypes.c_long
        fd = libc.syscall(ctypes.c_long(434), ctypes.c_int(pid), ctypes.c_uint(0))
    if fd < 0:
        error = ctypes.get_errno()
        if error == errno.ENOSYS:
            raise DeployError("Kernel does not support pidfds", Code.UNSUPPORTED)
        raise OSError(error, os.strerror(error))
    return fd


def _exit_started(pid):
    """Read teardown evidence only; this never authorizes a signal."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return fields[0] in {"Z", "X"} or bool(int(fields[6]) & _PF_EXITING)
    except (FileNotFoundError, ProcessLookupError):
        return True
    except (OSError, ValueError, IndexError):
        # An unreadable/invalid stat is not evidence of exit. Keep ownership
        # failures fail-closed unless the pinned pidfd/waitpid proves exit.
        return False


def _identity(pid):
    root = Path(f"/proc/{pid}")
    try:
        # comm can contain spaces and ')'; fields after its final ')' start at 3.
        stat = root / "stat"
        fields = stat.read_text().rsplit(")", 1)[1].split()
        if fields[0] in {"Z", "X"} or int(fields[6]) & _PF_EXITING:
            return None
        argv = (root / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
        identity = {"pid": pid, "start_ticks": int(fields[19]),
                    "uid": root.stat().st_uid,
                    "argv": [os.fsdecode(arg) for arg in argv],
                    "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip()}
        # stat and cmdline are separate reads: exit can start after the first
        # stat, clear cmdline, and still be invisible to poll()/waitpid/pidfd.
        # Re-read the kernel exit flag, rather than treating empty argv as exit
        # (a live process can deliberately clear/change its command line).
        final = stat.read_text().rsplit(")", 1)[1].split()
        if final[0] in {"Z", "X"} or int(final[6]) & _PF_EXITING:
            return None
        require(final[19] == fields[19], "Process changed during identity inspection", Code.OWNERSHIP)
        return identity
    except (FileNotFoundError, ProcessLookupError):
        return None
    except (OSError, ValueError, IndexError) as exc:
        raise DeployError(f"Cannot inspect process {pid}: {exc}", Code.OWNERSHIP) from exc


def _alive(identity):
    return identity is not None and _identity(identity["pid"]) == identity


def _open_owned(identity):
    """Open first, then compare /proc identity; signals use that pinned pidfd."""
    require(isinstance(identity, dict) and type(identity.get("pid")) is int
            and identity["pid"] > 1, "Invalid worker identity", Code.OWNERSHIP)
    try:
        fd = _pidfd_open(identity["pid"])
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return None
        raise DeployError(f"Cannot pin worker: {exc}", Code.OWNERSHIP) from exc
    try:
        actual = _identity(identity["pid"])
        if actual is None:
            os.close(fd)
            return None
        require(actual == identity and actual["uid"] == os.getuid(),
                "Worker ownership does not match /proc; refusing to signal", Code.OWNERSHIP)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _exited(fd, timeout=0):
    poll = select.poll()
    poll.register(fd, select.POLLIN)
    return bool(poll.poll(max(0, math.ceil(timeout * 1000))))


def _signal(fd, sig):
    try:
        signal.pidfd_send_signal(fd, sig)
    except ProcessLookupError:
        pass


def _terminate(fd, timeout):
    if fd is None or _exited(fd):
        return
    _signal(fd, signal.SIGTERM)
    if not _exited(fd, timeout):
        _signal(fd, signal.SIGKILL)
        require(_exited(fd, 5), "Owned worker did not exit after SIGKILL", Code.NOT_READY)


def _timeout(value):
    require(isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0, "Timeout must be finite and positive")
    return float(value)


def _validate_snapshot(snapshot):
    require(isinstance(snapshot, dict), "Snapshot must be an object")
    require(snapshot.get("mode") == "recorded_shadow", "Only recorded_shadow is supported", Code.UNSUPPORTED)
    auth = snapshot.get("authorization", {})
    require(isinstance(auth, dict) and auth.get("no_robot") is True
            and auth.get("actuation") is False, "Explicit no-robot, no-actuation authorization required")
    require(snapshot.get("host") == "127.0.0.1", "Only IPv4 loopback is permitted")
    require(type(snapshot.get("port")) is int and 1 <= snapshot["port"] <= 65535, "Invalid port")
    require(isinstance(snapshot.get("run_id"), str) and snapshot["run_id"], "Missing run_id")
    argv, env = snapshot.get("argv"), snapshot.get("env")
    require(isinstance(argv, list) and argv and all(isinstance(x, str) and x and "\0" not in x for x in argv),
            "argv must be a nonempty string array")
    require(isinstance(env, dict) and all(isinstance(k, str) and k and "=" not in k and "\0" not in k
            and isinstance(v, str) and "\0" not in v for k, v in env.items()),
            "env must be a complete string environment")
    paths = snapshot.get("paths", {})
    require(isinstance(paths, dict) and all(isinstance(paths.get(k), str)
            and Path(paths[k]).is_absolute() for k in ("python", "model_path", "bundle")),
            "python/model_path/bundle must be absolute paths")
    require(argv[0] == paths["python"], "argv executable must match snapshot Python")
    checkpoint = snapshot.get("checkpoint", {})
    require(isinstance(checkpoint, dict) and checkpoint.get("bundle_id")
            and checkpoint.get("training_source"), "Missing checkpoint identity")
    # Ensure evidence is JSON serializable before spawning anything.
    digest(snapshot)


def _load(run_dir):
    pointer = read_json(run_dir / "latest_attempt.json")
    attempt_id = pointer.get("attempt_id")
    try:
        require(str(uuid.UUID(attempt_id)) == attempt_id, "Invalid attempt pointer", Code.OWNERSHIP)
    except (ValueError, TypeError, AttributeError) as exc:
        raise DeployError("Invalid attempt pointer", Code.OWNERSHIP) from exc
    attempt = run_dir / "attempts" / attempt_id
    require(not attempt.is_symlink(), "Attempt directory must not be a symlink", Code.OWNERSHIP)
    owner = read_json(attempt / "owner.json")
    state = read_json(attempt / "state.json")
    snapshot = read_json(attempt / "snapshot.json")
    for document in (owner, state):
        require(document.get("attempt_id") == attempt_id
                and document.get("attempt_token") == pointer.get("attempt_token")
                and document.get("run_id") == pointer.get("run_id"),
                "Attempt identity mismatch", Code.OWNERSHIP)
    require(owner.get("run_dir") == str(run_dir) and snapshot.get("run_id") == owner["run_id"]
            and owner.get("snapshot_digest") == digest(snapshot),
            "Launch snapshot ownership mismatch", Code.OWNERSHIP)
    worker = owner.get("worker")
    if worker is not None:
        require(worker.get("argv") == snapshot.get("argv") and worker.get("uid") == os.getuid(),
                "Worker argv/UID is not owned by this run", Code.OWNERSHIP)
    return attempt, owner, state, snapshot


def _write_state(attempt, current, **updates):
    state = dict(current, **updates, updated_at=now())
    state["ready"] = bool(state["state"] == "ready" and state.get("receipt_validated")
                          and state.get("smoke_passed") and not state.get("stop_requested"))
    state["runtime_ready"] = state["ready"]
    atomic_json(attempt / "state.json", state)
    return state


def _free_port(snapshot):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((snapshot["host"], snapshot["port"]))
        except OSError as exc:
            raise DeployError(f"Port {snapshot['port']} is unavailable; no process was stopped: {exc}",
                              Code.OWNERSHIP) from exc


def _owns_listener(pid, port):
    """Protect the bind-to-launch race: /receipt must belong to our worker."""
    inodes = set()
    try:
        for fd in Path(f"/proc/{pid}/fd").iterdir():
            try:
                target = os.readlink(fd)
            except FileNotFoundError:
                continue
            if target.startswith("socket:["):
                inodes.add(target[8:-1])
        listeners = []
        for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
            fields = line.split()
            address, local_port = fields[1].split(":")
            if int(local_port, 16) == port and fields[3] == "0A" and address in {"0100007F", "00000000"}:
                listeners.append((address, fields[9]))
        if not listeners:
            return False
        require(all(address == "0100007F" and inode in inodes for address, inode in listeners),
                "Loopback listener is not owned by this worker", Code.OWNERSHIP)
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise DeployError(f"Cannot verify listener ownership: {exc}", Code.OWNERSHIP) from exc


def _receipt(snapshot, timeout):
    connection = http.client.HTTPConnection(snapshot["host"], snapshot["port"], timeout=timeout)
    try:
        connection.request("GET", "/receipt")
        response = connection.getresponse()
        if response.status != 200:
            return None
        body = response.read(_MAX_RECEIPT + 1)
        require(len(body) <= _MAX_RECEIPT, "Receipt exceeds size limit", Code.INTEGRITY)
        try:
            def unique(pairs):
                result = {}
                for key, value in pairs:
                    require(key not in result, "Duplicate receipt key", Code.INTEGRITY)
                    result[key] = value
                return result
            value = json.loads(body, object_pairs_hook=unique,
                               parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
        except (ValueError, UnicodeError) as exc:
            raise DeployError(f"Invalid worker receipt: {exc}", Code.INTEGRITY) from exc
        require(isinstance(value, dict), "Worker receipt must be an object", Code.INTEGRITY)
        return value
    except (OSError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def _validate_receipt(receipt, snapshot):
    for key in ("bundle_id", "training_source"):
        require(receipt.get(key) == snapshot["checkpoint"][key],
                f"Worker receipt {key} mismatch", Code.INTEGRITY)


def status(run_dir):
    """Return durable state plus current owned-worker liveness, without inference."""
    run_dir = Path(run_dir).resolve()
    with locked(run_dir / ".process.lock"):
        if not (run_dir / "latest_attempt.json").exists():
            return {"state": "stopped", "ready": False, "runtime_ready": False,
                    "process_alive": False, "reason": "No worker attempt"}
        attempt, owner, state, owner_snapshot = _load(run_dir)
        worker = owner.get("worker")
        live = _alive(worker)
        if state["state"] in _ACTIVE:
            if worker is not None and not live:
                state = _write_state(attempt, state,
                                     state="stopped" if state.get("stop_requested") else "failed",
                                     phase="exit", reason="Owned worker is no longer running")
            elif worker is None and not _alive(owner.get("supervisor")):
                state = _write_state(attempt, state, state="failed", phase="exit",
                                     reason="Supervisor exited before worker launch")
        listener_owned = False
        if live and state.get("ready"):
            listener_owned = _owns_listener(worker["pid"], owner_snapshot["port"])
        result = dict(state, process_alive=live, pid=worker["pid"] if worker else None,
                      attempt_dir=str(attempt), listener_owned=listener_owned)
        result["ready"] = result["runtime_ready"] = bool(live and listener_owned and state.get("ready"))
        return result


def stop(run_dir, *, timeout=10):
    """Request a coordinated stop and signal only an identity-verified pidfd."""
    timeout = _timeout(timeout)
    run_dir = Path(run_dir).resolve()
    fd = None
    with locked(run_dir / ".process.lock"):
        if not (run_dir / "latest_attempt.json").exists():
            return {"state": "stopped", "ready": False, "runtime_ready": False,
                    "process_alive": False, "reason": "No worker attempt"}
        attempt, owner, state, _ = _load(run_dir)
        worker = owner.get("worker")
        if worker is not None:
            fd = _open_owned(worker)  # A reused/mismatched PID fails before any state mutation.
        if fd is None and state["state"] not in _ACTIVE:
            return dict(state, process_alive=False, attempt_dir=str(attempt))
        if fd is None and worker is not None:
            state = _write_state(attempt, state, state="failed", phase="exit",
                                 reason="Worker exited before stop request")
            return dict(state, process_alive=False, attempt_dir=str(attempt))
        try:
            state = _write_state(attempt, state, stop_requested=True,
                                 state="starting", phase="stopping", reason="External stop requested")
        except BaseException:
            if fd is not None:
                os.close(fd)
            raise
    try:
        _terminate(fd, timeout)
    finally:
        if fd is not None:
            os.close(fd)
    with locked(run_dir / ".process.lock"):
        # Finalize this attempt only; never redirect a stop to a new latest attempt.
        state = read_json(attempt / "state.json")
        state = _write_state(attempt, state, state="stopped", phase="exit", reason="External stop completed")
    return dict(state, process_alive=False, pid=worker["pid"] if worker else None, attempt_dir=str(attempt))


def serve(run_dir, snapshot, *, timeout=120, validate_receipt=None, smoke=None):
    """Spawn and monitor in the foreground until stopped; failures raise DeployError.

    The returned terminal record is ``stopped`` on coordinated stop/SIGINT/SIGTERM.
    Any unrequested exit (including exit code zero) is ``failed``. Each actual
    launch attempt gets immutable snapshot/owner evidence and independent logs.
    Assets must be fully verified by the caller before entering this API.
    """
    timeout = _timeout(timeout)
    snapshot = copy.deepcopy(snapshot)
    _validate_snapshot(snapshot)
    require(validate_receipt is None or callable(validate_receipt), "Invalid receipt callback")
    require(smoke is None or callable(smoke), "Invalid smoke callback")
    run_dir = Path(run_dir).resolve()
    requested = threading.Event()
    saved_handlers = {}
    worker = None
    fd = None
    attempt = None
    failure = None
    signal_number = None

    def handle_signal(signum, frame):
        nonlocal signal_number
        signal_number = signum
        requested.set()

    def check_worker_exit(message):
        require(worker.poll() is None and not _exited(fd) and not _exit_started(worker.pid),
                message, Code.INFERENCE)

    def inspect_worker(function, *args):
        try:
            return function(*args)
        except DeployError as exc:
            if exc.code == Code.OWNERSHIP:
                # Teardown can clear cmdline or deny /proc/fd access before
                # waitpid/pidfd become ready. Live inspection errors retain
                # OWNERSHIP; only kernel evidence of this child's exit wins.
                check_worker_exit("Worker exited unexpectedly during process inspection")
            raise

    # Signal handlers belong only to the main thread; threaded integration tests
    # use external stop. Install before launch so no child is left by SIGTERM.
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            saved_handlers[sig] = signal.signal(sig, handle_signal)
    try:
        with locked(run_dir / ".process.lock"):
            if (run_dir / "latest_attempt.json").exists():
                _, previous, prior_state, _ = _load(run_dir)
                require(not (_alive(previous.get("worker"))
                             or (prior_state["state"] in _ACTIVE and _alive(previous.get("supervisor")))),
                        "Another serve owns this run; stop it before retrying", Code.OWNERSHIP)
            attempt_id, token = str(uuid.uuid4()), uuid.uuid4().hex
            attempt = run_dir / "attempts" / attempt_id
            attempt.mkdir(parents=True, exist_ok=False)
            owner = {"run_id": snapshot["run_id"], "run_dir": str(run_dir), "attempt_id": attempt_id,
                     "attempt_token": token, "snapshot_digest": digest(snapshot),
                     "supervisor": _identity(os.getpid()), "worker": None, "created_at": now()}
            state = {"run_id": snapshot["run_id"], "attempt_id": attempt_id, "attempt_token": token,
                     "state": "starting", "phase": "launch", "receipt_validated": False,
                     "smoke_passed": False, "stop_requested": False, "ready": False,
                     "runtime_ready": False, "created_at": now(), "updated_at": now()}
            atomic_json(attempt / "snapshot.json", snapshot, exclusive=True)
            atomic_json(attempt / "owner.json", owner, exclusive=True)
            atomic_json(attempt / "state.json", state, exclusive=True)
            # Logs exist even if exec/bind fails before a worker is created.
            with (attempt / "stdout.log").open("xb"), (attempt / "stderr.log").open("xb"):
                pass
            atomic_json(run_dir / "latest_attempt.json", {"run_id": snapshot["run_id"],
                        "attempt_id": attempt_id, "attempt_token": token})
            _free_port(snapshot)
            # Probe safe signaling support before starting a worker.
            probe = _pidfd_open(os.getpid())
            os.close(probe)
            if not requested.is_set():
                with (attempt / "stdout.log").open("ab") as stdout, (attempt / "stderr.log").open("ab") as stderr:
                    try:
                        worker = subprocess.Popen(snapshot["argv"], env=snapshot["env"],
                                                  stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                                  start_new_session=True, close_fds=True)
                    except OSError as exc:
                        raise DeployError(f"Worker launch failed: {exc}", Code.NOT_READY) from exc
                # A direct child cannot have its PID reused until we reap it.
                fd = _pidfd_open(worker.pid)
                identity = inspect_worker(_identity, worker.pid)
                require(identity is not None, "Worker exited unexpectedly during launch", Code.INFERENCE)
                if identity["argv"] != snapshot["argv"]:
                    check_worker_exit("Worker exited while its launch identity was being inspected")
                require(identity["argv"] == snapshot["argv"],
                        "Worker changed argv during launch", Code.OWNERSHIP)
                owner["worker"] = identity
                atomic_json(attempt / "owner.json", owner)
                state = _write_state(attempt, state, pid=worker.pid, phase="receipt")

        deadline = time.monotonic() + timeout

        def control(starting=False):
            if requested.is_set():
                return False
            with locked(run_dir / ".process.lock"):
                current = read_json(attempt / "state.json")
            if current.get("stop_requested"):
                requested.set()
                return False
            if worker is None:
                return False
            code = worker.poll()
            require(code is None, f"Worker exited unexpectedly (returncode={code})", Code.INFERENCE)
            actual = inspect_worker(_identity, worker.pid)
            require(actual is not None, "Worker exited unexpectedly during monitoring", Code.INFERENCE)
            if actual != owner["worker"]:
                # _identity handles teardown already in progress; the pinned
                # pidfd/waitpid checks also cover exits after its final stat.
                # A still-live identity change remains an ownership failure.
                check_worker_exit("Worker exited while its identity was being inspected")
            require(actual == owner["worker"], "Worker identity changed during monitoring", Code.OWNERSHIP)
            if starting:
                require(time.monotonic() < deadline, "Worker startup timed out", Code.NOT_READY)
            elif current.get("receipt_validated"):
                listener_owned = inspect_worker(_owns_listener, worker.pid, snapshot["port"])
                if not listener_owned:
                    check_worker_exit("Worker exited while its listener was being inspected")
                require(listener_owned, "Owned worker lost its receipt listener", Code.NOT_READY)
            return True

        def callback(function, arguments, code):
            results = queue.Queue(maxsize=1)

            def execute():
                try:
                    results.put((True, function(*arguments)))
                except BaseException as exc:
                    results.put((False, exc))

            threading.Thread(target=execute, daemon=True, name="deploy-validation").start()
            while control(starting=True):
                try:
                    success, value = results.get(timeout=0.03)
                except queue.Empty:
                    continue
                if not success:
                    if isinstance(value, DeployError):
                        raise value
                    raise DeployError(f"Worker validation failed: {value}", code) from value
                require(value is not False, "Worker validation returned False", code)
                if isinstance(value, dict) and "passed" in value:
                    require(value["passed"] is True, "Worker validation did not pass", code)
                return True
            return False

        receipt = None
        while control(starting=True):
            if inspect_worker(_owns_listener, worker.pid, snapshot["port"]):
                receipt = _receipt(snapshot, max(0.001, min(0.2, deadline - time.monotonic())))
                if receipt is not None:
                    atomic_json(attempt / "actual_receipt.json", receipt, exclusive=True)
                    _validate_receipt(receipt, snapshot)
                    if validate_receipt is not None and not callback(
                            validate_receipt, (copy.deepcopy(receipt), copy.deepcopy(snapshot)), Code.INTEGRITY):
                        break
                    if not control(starting=True):
                        break
                    with locked(run_dir / ".process.lock"):
                        current = read_json(attempt / "state.json")
                        if not current.get("stop_requested"):
                            _write_state(attempt, current, receipt_validated=True,
                                         phase="smoke" if smoke is not None else "awaiting_smoke")
                    if smoke is not None:
                        if not callback(smoke, (copy.deepcopy(snapshot), attempt), Code.INFERENCE):
                            break
                        if not control(starting=True):
                            break
                        with locked(run_dir / ".process.lock"):
                            current = read_json(attempt / "state.json")
                            if not current.get("stop_requested"):
                                atomic_json(attempt / "smoke.json", {"passed": True, "completed_at": now()}, exclusive=True)
                                _write_state(attempt, current, state="ready", phase="monitor", smoke_passed=True)
                    break
            requested.wait(0.03)
        if receipt is not None and not requested.is_set():
            while control():
                requested.wait(0.05)
    except BaseException as exc:
        failure = exc if isinstance(exc, DeployError) else DeployError(f"Worker lifecycle failed: {exc}", Code.NOT_READY)
    finally:
        try:
            # The pidfd was opened on our direct child before reaping. No other
            # run, listener, process group, supervisor, or bare PID is signaled.
            if worker is not None:
                try:
                    if fd is None:
                        # Recover from a transient pidfd-open error after Popen.
                        # The unreaped direct child still pins its PID here.
                        fd = _pidfd_open(worker.pid)
                    _terminate(fd, min(timeout, 10))
                    worker.wait(timeout=5)
                except BaseException as exc:
                    failure = failure or DeployError(f"Owned worker cleanup failed: {exc}", Code.NOT_READY)
            if attempt is not None:
                with locked(run_dir / ".process.lock"):
                    current = read_json(attempt / "state.json")
                    stopped = failure is None
                    state = _write_state(attempt, current, state="stopped" if stopped else "failed",
                                         phase="exit", reason=("Signal stop" if signal_number else "Stop requested")
                                         if stopped else str(failure),
                                         stop_requested=current.get("stop_requested") or requested.is_set(),
                                         returncode=worker.returncode if worker is not None else None,
                                         error_code=int(failure.code) if failure else None,
                                         signal=signal_number)
        finally:
            if fd is not None:
                os.close(fd)
            for sig, handler in saved_handlers.items():
                signal.signal(sig, handler)
    if failure is not None:
        raise failure
    return dict(state, process_alive=False, attempt_dir=str(attempt))
