"""Real Linux subprocess/HTTP integration coverage, using only stdlib fixtures.

Run with: PYTHONPATH=src python3 -m unittest discover -s tests/integration -v
No model, GPU, robot, registry, resolver, or CLI implementation is needed.
"""
import copy
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from md_wla_deploy import process
from md_wla_deploy.errors import Code, DeployError
from md_wla_deploy.io import atomic_json, digest, read_json
from md_wla_deploy.process import serve, status, stop

FAKE = str(Path(__file__).with_name("fake_worker.py").resolve())
SRC = str(Path(__file__).resolve().parents[2] / "src")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Running:
    def __init__(self, run, snapshot, **kwargs):
        self.run = run
        self.result = None
        self.error = None

        def target():
            try:
                self.result = serve(run, snapshot, **kwargs)
            except BaseException as exc:
                self.error = exc
        self.thread = threading.Thread(target=target, daemon=True)
        self.thread.start()

    def join(self, timeout=10):
        self.thread.join(timeout)
        if self.thread.is_alive():
            raise AssertionError("Foreground serve failed to complete")
        return self


@unittest.skipUnless(sys.platform == "linux", "Linux /proc and pidfds required")
class ProcessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.run = self.root / "run"
        self.running = []
        self.snap = self.snapshot()

    def tearDown(self):
        # All tests restore any intentionally corrupted records before cleanup.
        for running in self.running:
            try:
                stop(running.run, timeout=0.2)
            except (DeployError, OSError):
                pass
            running.join()
        self.temp.cleanup()

    def snapshot(self, *, receipt=None, flags=(), port=None):
        checkpoint = {"bundle_id": "bundle-test-A", "training_source": {"revision": "fixture-source"}}
        port = port or free_port()
        return {"run_id": "cpu-test-run", "host": "127.0.0.1", "port": port,
                "mode": "recorded_shadow", "authorization": {"no_robot": True, "actuation": False},
                "checkpoint": checkpoint,
                "paths": {"python": sys.executable, "model_path": str(self.root / "model"),
                          "bundle": str(self.root / "bundle")},
                "env": {"PYTHONUNBUFFERED": "1", "LC_ALL": "C.UTF-8"},
                "argv": [sys.executable, FAKE, "--port", str(port), "--receipt",
                         json.dumps(checkpoint if receipt is None else receipt), *flags]}

    def start(self, snapshot=None, run=None, **kwargs):
        running = Running(run or self.run, snapshot or self.snap, **kwargs)
        self.running.append(running)
        return running

    def wait_state(self, predicate, run=None, timeout=8):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = status(run or self.run)
            if predicate(last):
                return last
            time.sleep(0.02)
        self.fail(f"State predicate timed out: {last}")

    def attempt(self):
        pointer = read_json(self.run / "latest_attempt.json")
        return self.run / "attempts" / pointer["attempt_id"]

    def assert_failure(self, running, code):
        running.join()
        self.assertIsInstance(running.error, DeployError)
        self.assertEqual(running.error.code, code)
        observed = status(running.run)
        self.assertEqual(observed["state"], "failed")
        self.assertFalse(observed["process_alive"])
        self.assertFalse(observed["runtime_ready"])
        return observed

    def test_receipt_only_remains_starting_then_stop(self):
        running = self.start(timeout=2)
        state = self.wait_state(lambda s: s.get("receipt_validated"))
        self.assertEqual(state["state"], "starting")
        self.assertFalse(state["ready"])
        self.assertEqual(state["phase"], "awaiting_smoke")
        # The startup timeout no longer expires once receipt-only startup passed.
        time.sleep(2.1)
        self.assertTrue(status(self.run)["process_alive"])
        attempt = self.attempt()
        self.assertEqual(read_json(attempt / "actual_receipt.json"), self.snap["checkpoint"])
        result = stop(self.run, timeout=1)
        self.assertEqual(result["state"], "stopped")
        running.join()
        self.assertIsNone(running.error)
        self.assertEqual(running.result["state"], "stopped")
        self.assertEqual(status(self.run)["state"], "stopped")
        self.assertFalse(status(self.run)["runtime_ready"])

    def test_callbacks_prove_ready_and_do_not_mutate_snapshot(self):
        observed = []

        def validate(receipt, snapshot):
            observed.append(receipt["bundle_id"])
            receipt.clear()
            snapshot["authorization"]["actuation"] = True

        def smoke(snapshot, attempt):
            self.assertFalse(snapshot["authorization"]["actuation"])
            self.assertTrue((attempt / "actual_receipt.json").is_file())
            return {"protocol": "fixture", "passed": True}

        running = self.start(validate_receipt=validate, smoke=smoke)
        result = self.wait_state(lambda s: s["state"] == "ready")
        self.assertTrue(result["runtime_ready"])
        self.assertTrue(result["smoke_passed"])
        self.assertEqual(observed, [self.snap["checkpoint"]["bundle_id"]])
        self.assertEqual(read_json(self.attempt() / "snapshot.json"), self.snap)
        stop(self.run)
        running.join()
        self.assertIsNone(running.error)

    def test_port_occupied_fails_without_signaling_listener(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", self.snap["port"]))
            listener.listen()
            running = self.start()
            self.assert_failure(running, Code.OWNERSHIP)
            self.assertEqual(listener.getsockname()[1], self.snap["port"])
            owner = read_json(self.attempt() / "owner.json")
            self.assertIsNone(owner["worker"])
            self.assertTrue((self.attempt() / "stderr.log").exists())

    def test_bad_receipt_preserved_and_worker_cleaned(self):
        snapshot = self.snapshot(receipt={"bundle_id": "wrong", "training_source": "wrong"})
        running = self.start(snapshot)
        self.assert_failure(running, Code.INTEGRITY)
        self.assertEqual(read_json(self.attempt() / "actual_receipt.json")["bundle_id"], "wrong")

    def test_malformed_receipt_fails_integrity(self):
        running = self.start(self.snapshot(flags=("--malformed",)))
        self.assert_failure(running, Code.INTEGRITY)

    def test_missing_executable_is_recorded_launch_failure(self):
        snapshot = self.snapshot()
        snapshot["argv"][0] = snapshot["paths"]["python"] = str(self.root / "missing-python")
        self.assert_failure(self.start(snapshot), Code.NOT_READY)
        self.assertIsNone(read_json(self.attempt() / "owner.json")["worker"])

    def test_early_worker_exit_is_failed_even_zero(self):
        for exit_code in (0, 9):
            with self.subTest(exit_code=exit_code):
                running = self.start(self.snapshot(flags=("--exit-code", str(exit_code))))
                state = self.assert_failure(running, Code.INFERENCE)
                self.assertEqual(state["returncode"], exit_code)

    def test_identity_detects_teardown_before_exit_notification(self):
        # Model Linux's PF_EXITING interval while stat still says R and cmdline
        # is empty. Neither a zombie nor a readable pidfd is required yet.
        pid = os.getpid()
        root = Path(f"/proc/{pid}")
        original_text = Path.read_text
        original_bytes = Path.read_bytes
        fields = (root / "stat").read_text().rsplit(")", 1)[1].split()

        for exiting_before_first_stat in (True, False):
            with self.subTest(exiting_before_first_stat=exiting_before_first_stat):
                reads = []

                def stat_text(path, *args, **kwargs):
                    if path == root / "stat":
                        current = fields.copy()
                        current[0] = "R"
                        current[6] = str((int(current[6]) & ~process._PF_EXITING)
                                         | (process._PF_EXITING if reads or exiting_before_first_stat else 0))
                        reads.append(current)
                        return f"{pid} (fixture with ) spaces) " + " ".join(current)
                    return original_text(path, *args, **kwargs)

                def cmdline(path, *args, **kwargs):
                    return b"" if path == root / "cmdline" else original_bytes(path, *args, **kwargs)

                with mock.patch.object(Path, "read_text", stat_text), \
                        mock.patch.object(Path, "read_bytes", cmdline), \
                        mock.patch.object(process, "_exited", return_value=False):
                    self.assertIsNone(process._identity(pid))
                self.assertEqual(len(reads), 1 if exiting_before_first_stat else 2)

    def test_live_empty_cmdline_remains_an_ownership_mismatch(self):
        pid = os.getpid()
        original_identity = process._identity(pid)
        original_bytes = Path.read_bytes

        def cmdline(path, *args, **kwargs):
            if path == Path(f"/proc/{pid}/cmdline"):
                return b""
            return original_bytes(path, *args, **kwargs)

        with mock.patch.object(Path, "read_bytes", cmdline), \
                mock.patch.object(signal, "pidfd_send_signal") as send_signal:
            actual = process._identity(pid)
            self.assertIsNotNone(actual)
            self.assertEqual(actual["argv"], [""])
            with self.assertRaises(DeployError) as raised:
                process._open_owned(original_identity)
            self.assertEqual(raised.exception.code, Code.OWNERSHIP)
            send_signal.assert_not_called()

    def test_monitor_teardown_between_stat_and_cmdline_is_inference(self):
        # Inject the exact /proc interleaving into a real pinned-child lifecycle.
        # The child remains live until cleanup, so waitpid/pidfd cannot mask the
        # regression by delivering an exit notification early.
        original_text = Path.read_text
        original_bytes = Path.read_bytes
        worker_reads = {}
        injected = threading.Event()

        def stat_text(path, *args, **kwargs):
            text = original_text(path, *args, **kwargs)
            if path.name == "stat" and path.parent.parent == Path("/proc") \
                    and path.parent.name != str(os.getpid()):
                count = worker_reads.get(path, 0) + 1
                worker_reads[path] = count
                if count >= 3:
                    fields = text.rsplit(")", 1)[1].split()
                    fields[0] = "R"
                    fields[6] = str((int(fields[6]) & ~process._PF_EXITING)
                                     | (process._PF_EXITING if count >= 4 else 0))
                    return text.rsplit(")", 1)[0] + ") " + " ".join(fields)
            return text

        def cmdline(path, *args, **kwargs):
            if worker_reads.get(path.with_name("stat"), 0) >= 3:
                injected.set()
                return b""
            return original_bytes(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", stat_text), \
                mock.patch.object(Path, "read_bytes", cmdline):
            running = self.start(self.snapshot(flags=("--delay", "20")))
            running.join()
        self.assertTrue(injected.is_set())
        self.assert_failure(running, Code.INFERENCE)
        self.assertIn("during monitoring", str(running.error))

    def test_exit_before_launch_identity_is_inference_even_zero(self):
        original_popen = subprocess.Popen
        original_identity = process._identity
        children = {}

        def popen(*args, **kwargs):
            child = original_popen(*args, **kwargs)
            children[child.pid] = child
            return child

        def identity(pid):
            if pid in children:
                # The launch has already pinned the child before this read.
                children[pid].wait(timeout=5)
            return original_identity(pid)

        with mock.patch.object(process.subprocess, "Popen", popen), \
                mock.patch.object(process, "_identity", identity):
            for exit_code in (0, 9):
                with self.subTest(exit_code=exit_code):
                    running = self.start(self.snapshot(flags=("--exit-code", str(exit_code))))
                    state = self.assert_failure(running, Code.INFERENCE)
                    self.assertEqual(state["returncode"], exit_code)
                    self.assertIn("during launch", str(running.error))

    def test_live_identity_changes_remain_ownership_failures(self):
        original_identity = process._identity
        for phase, field in (("launch", "argv"), ("monitor", "argv"), ("monitor", "start_ticks")):
            with self.subTest(phase=phase, field=field):
                reads = {}

                def identity(pid):
                    actual = original_identity(pid)
                    if pid != os.getpid() and actual is not None:
                        count = reads.get(pid, 0) + 1
                        reads[pid] = count
                        if count >= (1 if phase == "launch" else 2):
                            if field == "argv":
                                actual["argv"] = [""]
                            else:
                                actual["start_ticks"] += 1
                    return actual

                with mock.patch.object(process, "_identity", identity):
                    running = self.start(self.snapshot(flags=("--delay", "20")))
                    running.join()
                self.assert_failure(running, Code.OWNERSHIP)
                self.assertIn("changed", str(running.error))

    def test_proc_permission_errors_only_become_inference_with_exit_evidence(self):
        # /proc/fd (and cmdline) can deny access during task teardown even
        # though the child has not notified waitpid/pidfd yet. A live permission
        # failure must still fail closed as OWNERSHIP.
        original_text = Path.read_text
        original_bytes = Path.read_bytes
        original_iterdir = Path.iterdir
        for inspector in ("fd", "cmdline"):
            for exiting in (True, False):
                with self.subTest(inspector=inspector, exiting=exiting):
                    denied = threading.Event()
                    cmdline_reads = {}

                    def worker_path(path):
                        return path.parent.parent == Path("/proc") and path.parent.name != str(os.getpid())

                    def stat_text(path, *args, **kwargs):
                        text = original_text(path, *args, **kwargs)
                        if path.name == "stat" and worker_path(path) and denied.is_set() and exiting:
                            fields = text.rsplit(")", 1)[1].split()
                            fields[0] = "R"
                            fields[6] = str(int(fields[6]) | process._PF_EXITING)
                            return text.rsplit(")", 1)[0] + ") " + " ".join(fields)
                        return text

                    def cmdline(path, *args, **kwargs):
                        if inspector == "cmdline" and path.name == "cmdline" and worker_path(path):
                            cmdline_reads[path] = cmdline_reads.get(path, 0) + 1
                            if cmdline_reads[path] >= 2:
                                denied.set()
                                raise PermissionError(13, "Permission denied", str(path))
                        return original_bytes(path, *args, **kwargs)

                    def iterdir(path):
                        if inspector == "fd" and path.name == "fd" and worker_path(path):
                            denied.set()
                            raise PermissionError(13, "Permission denied", str(path))
                        return original_iterdir(path)

                    with mock.patch.object(Path, "read_text", stat_text), \
                            mock.patch.object(Path, "read_bytes", cmdline), \
                            mock.patch.object(Path, "iterdir", iterdir):
                        running = self.start(self.snapshot(flags=("--delay", "20")))
                        running.join()
                    self.assertTrue(denied.is_set())
                    self.assert_failure(running, Code.INFERENCE if exiting else Code.OWNERSHIP)

    def test_unreadable_stat_is_not_exit_evidence(self):
        for error in (PermissionError(13, "Permission denied"), ValueError("bad stat")):
            with self.subTest(error=error), mock.patch.object(Path, "read_text", side_effect=error):
                self.assertFalse(process._exit_started(os.getpid()))

    def test_startup_timeout_cleans_worker(self):
        running = self.start(self.snapshot(flags=("--delay", "20")), timeout=0.2)
        self.assert_failure(running, Code.NOT_READY)

    def test_unexpected_exit_after_ready_is_failed(self):
        running = self.start(self.snapshot(flags=("--exit-after", "0.7")), smoke=lambda *_: True)
        self.wait_state(lambda s: s["state"] == "ready")
        result = self.assert_failure(running, Code.INFERENCE)
        self.assertEqual(result["returncode"], 0)

    def test_smoke_false_and_exception_fail_without_ready(self):
        def fail(*_):
            raise ValueError("fixture smoke mismatch")
        for smoke in (lambda *_: False, lambda *_: {"passed": False}, fail):
            with self.subTest(smoke=smoke):
                self.assert_failure(self.start(smoke=smoke), Code.INFERENCE)
                self.assertFalse(read_json(self.attempt() / "state.json")["smoke_passed"])

    def test_hanging_callback_is_bounded_and_worker_cleaned(self):
        gate = threading.Event()
        try:
            running = self.start(timeout=0.4, smoke=lambda *_: gate.wait(20))
            self.assert_failure(running, Code.NOT_READY)
        finally:
            gate.set()

    def test_validator_rejection_fails_integrity(self):
        self.assert_failure(self.start(validate_receipt=lambda *_: False), Code.INTEGRITY)

    def test_duplicate_serve_rejected_without_changing_attempt(self):
        first = self.start(smoke=lambda *_: True)
        self.wait_state(lambda s: s["state"] == "ready")
        pointer = read_json(self.run / "latest_attempt.json")
        duplicate = self.start()
        duplicate.join()
        self.assertIsInstance(duplicate.error, DeployError)
        self.assertEqual(duplicate.error.code, Code.OWNERSHIP)
        self.assertEqual(read_json(self.run / "latest_attempt.json"), pointer)
        self.assertTrue(status(self.run)["process_alive"])
        stop(self.run)
        first.join()
        self.assertIsNone(first.error)

    def test_retry_preserves_distinct_attempt_evidence(self):
        first = self.start(self.snapshot(receipt={"bundle_id": "wrong", "training_source": "wrong"}))
        self.assert_failure(first, Code.INTEGRITY)
        old = self.attempt()
        before = {p.name: p.read_bytes() for p in old.iterdir() if p.is_file()}
        second = self.start(smoke=lambda *_: True)
        self.wait_state(lambda s: s["state"] == "ready")
        latest = self.attempt()
        self.assertNotEqual(old, latest)
        self.assertEqual({p.name: p.read_bytes() for p in old.iterdir() if p.is_file()}, before)
        stop(self.run)
        second.join()

    def test_a_b_a_rebuilds_worker_and_preserves_identity(self):
        attempts = []
        for bundle in ("bundle-test-A", "bundle-test-B", "bundle-test-A"):
            snapshot = self.snapshot()
            snapshot["checkpoint"]["bundle_id"] = bundle
            snapshot["argv"][snapshot["argv"].index("--receipt") + 1] = json.dumps(snapshot["checkpoint"])
            running = self.start(snapshot, smoke=lambda *_: True)
            self.wait_state(lambda s: s["state"] == "ready")
            attempt = self.attempt()
            attempts.append(attempt)
            self.assertEqual(read_json(attempt / "actual_receipt.json")["bundle_id"], bundle)
            stop(self.run)
            running.join()
            self.assertIsNone(running.error)
        self.assertEqual(len(set(attempts)), 3)
        self.assertTrue(all((attempt / "stdout.log").is_file() for attempt in attempts))

    def test_other_run_remains_alive_on_stop(self):
        a = self.start(smoke=lambda *_: True)
        other = self.root / "other"
        snapshot = self.snapshot()
        snapshot["run_id"] = "other-run"
        b = self.start(snapshot, run=other, smoke=lambda *_: True)
        self.wait_state(lambda s: s["state"] == "ready")
        self.wait_state(lambda s: s["state"] == "ready", run=other)
        stop(self.run)
        a.join()
        self.assertTrue(status(other)["runtime_ready"])
        stop(other)
        b.join()

    def test_forged_pid_or_start_ticks_cannot_signal_unrelated_process(self):
        unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        running = self.start(smoke=lambda *_: True)
        self.wait_state(lambda s: s["state"] == "ready")
        attempt = self.attempt()
        owner = read_json(attempt / "owner.json")
        try:
            for mutate in (lambda w: w.update(pid=unrelated.pid),
                           lambda w: w.update(start_ticks=w["start_ticks"] + 1)):
                bad = copy.deepcopy(owner)
                mutate(bad["worker"])
                atomic_json(attempt / "owner.json", bad)
                with self.assertRaises(DeployError) as raised:
                    stop(self.run, timeout=0.1)
                self.assertEqual(raised.exception.code, Code.OWNERSHIP)
                self.assertIsNone(unrelated.poll())
                # No false claim of readiness under mismatched process identity.
                self.assertFalse(status(self.run)["runtime_ready"])
                atomic_json(attempt / "owner.json", owner)
                original_state = read_json(attempt / "state.json")
                original_state.update(state="ready", ready=True, runtime_ready=True)
                atomic_json(attempt / "state.json", original_state)
            stop(self.run)
            running.join()
        finally:
            atomic_json(attempt / "owner.json", owner)
            unrelated.terminate()
            unrelated.wait(timeout=3)

    def test_tampered_snapshot_cannot_redirect_stop(self):
        running = self.start(smoke=lambda *_: True)
        self.wait_state(lambda s: s["state"] == "ready")
        attempt = self.attempt()
        altered = copy.deepcopy(self.snap)
        altered["run_id"] = "different"
        try:
            atomic_json(attempt / "snapshot.json", altered)
            with self.assertRaises(DeployError) as raised:
                stop(self.run)
            self.assertEqual(raised.exception.code, Code.OWNERSHIP)
        finally:
            atomic_json(attempt / "snapshot.json", self.snap)
        stop(self.run)
        running.join()

    def test_term_ignoring_worker_gets_safe_pidfd_kill(self):
        running = self.start(self.snapshot(flags=("--ignore-term",)), smoke=lambda *_: True)
        self.wait_state(lambda s: s["state"] == "ready")
        result = stop(self.run, timeout=0.1)
        self.assertEqual(result["state"], "stopped")
        running.join()
        self.assertIsNone(running.error)
        self.assertEqual(running.result["returncode"], -signal.SIGKILL)

    def test_worker_uses_exact_clean_environment(self):
        old = os.environ.get("DEPLOY_FIXTURE_SECRET")
        os.environ["DEPLOY_FIXTURE_SECRET"] = "must-not-leak"
        try:
            running = self.start()
            self.wait_state(lambda s: s.get("receipt_validated"))
            first = (self.attempt() / "stdout.log").read_text().splitlines()[0]
            self.assertEqual(json.loads(first)["env"], self.snap["env"])
            owner = read_json(self.attempt() / "owner.json")
            self.assertEqual(owner["snapshot_digest"], digest(self.snap))
            self.assertEqual(owner["worker"]["argv"], self.snap["argv"])
            stop(self.run)
            running.join()
        finally:
            if old is None:
                os.environ.pop("DEPLOY_FIXTURE_SECRET", None)
            else:
                os.environ["DEPLOY_FIXTURE_SECRET"] = old

    def test_authorization_mode_and_loopback_are_enforced(self):
        for mutate, code in ((lambda s: s["authorization"].update(actuation=True), Code.CONFIG),
                             (lambda s: s["authorization"].update(no_robot=False), Code.CONFIG),
                             (lambda s: s.update(mode="robot"), Code.UNSUPPORTED),
                             (lambda s: s.update(host="0.0.0.0"), Code.CONFIG)):
            snapshot = copy.deepcopy(self.snap)
            mutate(snapshot)
            with self.assertRaises(DeployError) as raised:
                serve(self.run, snapshot)
            self.assertEqual(raised.exception.code, code)
        self.assertFalse((self.run / "latest_attempt.json").exists())

    def test_sigint_and_sigterm_cleanup_in_main_thread(self):
        code = ("import json,sys; from md_wla_deploy.process import serve; "
                "serve(sys.argv[1], json.loads(sys.argv[2]), smoke=lambda *_: True)")
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(sig=sig):
                snapshot = self.snapshot()
                child = subprocess.Popen([sys.executable, "-c", code, str(self.run), json.dumps(snapshot)],
                                         env=dict(os.environ, PYTHONPATH=SRC), stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE)
                try:
                    observed = self.wait_state(lambda s: s["state"] == "ready")
                    pid = observed["pid"]
                    child.send_signal(sig)
                    stdout, stderr = child.communicate(timeout=8)
                    self.assertEqual(child.returncode, 0, stderr.decode())
                    result = status(self.run)
                    self.assertEqual(result["state"], "stopped")
                    self.assertEqual(result["signal"], sig)
                    self.assertFalse(Path(f"/proc/{pid}").exists())
                    self.assertFalse(result["runtime_ready"])
                finally:
                    if child.poll() is None:
                        stop(self.run, timeout=0.2)
                        child.terminate()
                        child.communicate(timeout=5)

    def test_stop_during_callback_is_coordinated(self):
        gate = threading.Event()
        started = threading.Event()

        def smoke(*_):
            started.set()
            gate.wait(10)

        running = self.start(smoke=smoke)
        try:
            self.assertTrue(started.wait(8))
            result = stop(self.run, timeout=0.2)
            self.assertEqual(result["state"], "stopped")
            running.join()
            self.assertIsNone(running.error)
            self.assertFalse(status(self.run)["runtime_ready"])
        finally:
            gate.set()

    def test_no_attempt_status_and_stop_are_idempotent(self):
        self.assertEqual(status(self.run)["state"], "stopped")
        self.assertEqual(stop(self.run)["state"], "stopped")


if __name__ == "__main__":
    unittest.main()
