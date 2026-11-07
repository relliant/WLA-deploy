#!/usr/bin/env python3
"""Local-only sequential HTTP facade for offline GR00T inference."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import signal
import sys
import threading
import time
from urllib.parse import urlparse

from md_wla_thor.gr00t.gr00t_adapter import ACTION_DIMS, HORIZON, ActionPlan, Observation
from md_wla_thor.gr00t.gr00t_model_selection import load_selection
import numpy as np


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18078
MAX_REQUEST_BYTES = 32 * 1024 * 1024
READ_TIMEOUT_SECONDS = 10


class ServiceBusyError(RuntimeError):
    pass


def _seed_everything(seed):
    random.seed(seed)
    np.random.seed(seed)
    try:
        import torch

        torch.manual_seed(seed)
        if torch.cuda.is_available():
            torch.cuda.manual_seed_all(seed)
    except ImportError:
        pass


class PolicyRuntime:
    """Owns one policy and serializes inference; importing Isaac is delayed until construction."""

    def __init__(self, selection, backbone_model_path, *, device="cuda", policy=None):
        self.selection = selection
        self.lock = threading.Lock()
        if policy is None:
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
            from gr00t.policy.gr00t_policy import Gr00tPolicy

            policy = Gr00tPolicy(
                model_path=str(selection.checkpoint_path),
                backbone_model_path=str(
                    Path(backbone_model_path).expanduser().resolve(strict=True)
                ),
                local_files_only=True,
                embodiment_tag="NEW_EMBODIMENT",
                device=device,
            )
        self.policy = policy

    def infer(self, observation):
        with self.lock:
            _seed_everything(observation.seed)
            started = time.perf_counter()
            result = self.policy.get_action(observation.to_policy_observation())
            actions = result[0] if isinstance(result, tuple) else result
            elapsed = time.perf_counter() - started
        if type(actions) is not dict or set(actions) != set(ACTION_DIMS):
            raise ValueError("Policy returned unexpected action keys")
        unbatched = {}
        for key, width in ACTION_DIMS.items():
            value = np.asarray(actions[key])
            if value.shape != (1, HORIZON, width) or value.dtype != np.float32:
                raise ValueError(
                    f"Policy returned invalid action.{key}: {value.shape} {value.dtype}"
                )
            unbatched[key] = value[0]
        return ActionPlan(
            observation.request_id, observation.capture_monotonic_ns, unbatched
        ), elapsed


class ServiceState:
    def __init__(self, selection):
        self.runtime = None
        self.selection = selection
        self.ready = False
        self.loading = True
        self.load_error = None
        self.stopping = False
        self.inference_gate = threading.Lock()

    def install_runtime(self, runtime):
        self.runtime = runtime
        self.loading = False
        self.ready = True

    def fail_loading(self, error):
        self.loading = False
        self.load_error = f"{type(error).__name__}: {error}"
        self.ready = False

    @property
    def receipt(self):
        return {
            "ready": self.ready and not self.stopping,
            "loading": self.loading,
            "load_error": self.load_error,
            "mode": "no_robot",
            "robot_command_sockets": 0,
            "sequential_inference": True,
            "source_identity": self.selection.source_identity,
            "decoder_identity": "unknown",
            "physical_control_ready": False,
        }


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Gr00tOfflineHTTP/1"

        def log_message(self, fmt, *args):
            sys.stderr.write("gr00t-service " + fmt % args + "\n")

        def _send(self, status, payload):
            data = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _loopback(self):
            return self.client_address[0] in ("127.0.0.1", "::1")

        def _valid_host(self):
            host = self.headers.get("Host", "")
            return host.split(":", 1)[0].strip("[]") in ("127.0.0.1", "::1", "localhost")

        def _allowed(self):
            return self._loopback() and self._valid_host() and "Origin" not in self.headers

        def do_GET(self):
            if not self._allowed():
                self._send(403, {"error": "same-origin loopback clients only"})
            elif urlparse(self.path).path == "/ready":
                self._send(200 if state.receipt["ready"] else 503, state.receipt)
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._allowed():
                self._send(403, {"error": "same-origin loopback clients only"})
                return
            path = urlparse(self.path).path
            if path != "/infer":
                self._send(404, {"error": "not found"})
                return
            try:
                if state.stopping or not state.ready or state.runtime is None:
                    raise ServiceBusyError("Service is not accepting inference")
                if not state.inference_gate.acquire(blocking=False):
                    raise ServiceBusyError("Sequential inference is busy")
                try:
                    length = int(self.headers.get("Content-Length", "-1"))
                    if not 0 < length <= MAX_REQUEST_BYTES:
                        raise ValueError("Invalid request body size")
                    self.connection.settimeout(READ_TIMEOUT_SECONDS)
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        raise ValueError("Incomplete request body")

                    def pairs(items):
                        result = {}
                        for key, value in items:
                            if key in result:
                                raise ValueError(f"Duplicate JSON key: {key}")
                            result[key] = value
                        return result

                    payload = json.loads(
                        raw,
                        object_pairs_hook=pairs,
                        parse_constant=lambda value: (_ for _ in ()).throw(
                            ValueError(f"Nonfinite JSON value: {value}")
                        ),
                    )
                    observation = Observation.from_request(payload, state.selection.source_identity)
                    plan, elapsed = state.runtime.infer(observation)
                    self._send(200, plan.to_response(state.selection.source_identity, elapsed))
                finally:
                    state.inference_gate.release()
            except ServiceBusyError as error:
                self._send(503, {"error": str(error)})
            except (ValueError, TypeError, KeyError) as error:
                self._send(400, {"error": f"{type(error).__name__}: {error}"})
            except Exception as error:
                self._send(500, {"error": f"{type(error).__name__}: {error}"})

    return Handler


def create_server(selection, host=DEFAULT_HOST, port=DEFAULT_PORT, *, runtime=None):
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise ValueError("GR00T service may bind only to loopback")
    state = ServiceState(selection)
    if runtime is not None:
        state.install_runtime(runtime)
    server = ThreadingHTTPServer((host, port), make_handler(state))
    server.daemon_threads = True
    server.state = state
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model-path", type=Path, required=True, help="Hash-manifested local checkpoint directory"
    )
    parser.add_argument(
        "--backbone-model-path",
        type=Path,
        required=True,
        help="Local Cosmos-Reason2-2B directory (runtime override)",
    )
    parser.add_argument(
        "--isaac-root", type=Path, help="Isaac-GR00T checkout to prepend to sys.path"
    )
    parser.add_argument("--host", default=DEFAULT_HOST, choices=("127.0.0.1", "::1", "localhost"))
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--device", default="cuda")
    parser.add_argument(
        "--no-robot",
        action="store_true",
        required=True,
        help="Required safety acknowledgement; this service has no robot transport",
    )
    parser.add_argument(
        "--skip-checkpoint-hashes",
        action="store_true",
        help="Skip expensive file hashes only after a prior full validation",
    )
    args = parser.parse_args()
    if args.isaac_root:
        sys.path.insert(0, str(args.isaac_root.expanduser().resolve(strict=True)))
    selection = load_selection(args.model_path, verify_hashes=not args.skip_checkpoint_hashes)
    server = create_server(selection, args.host, args.port)
    address = server.server_address
    serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1})
    serving.start()
    print(
        json.dumps(
            {
                "event": "loading",
                "url": f"http://{address[0]}:{address[1]}",
                **server.state.receipt,
            },
            allow_nan=False,
        ),
        flush=True,
    )
    try:
        runtime = PolicyRuntime(selection, args.backbone_model_path, device=args.device)
        server.state.install_runtime(runtime)
        print(
            json.dumps(
                {
                    "event": "ready",
                    "url": f"http://{address[0]}:{address[1]}",
                    **server.state.receipt,
                },
                allow_nan=False,
            ),
            flush=True,
        )
        stop_event = threading.Event()

        def stop(*_):
            server.state.stopping = True
            server.state.ready = False
            stop_event.set()

        for signum in (signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, stop)
        stop_event.wait()
    except Exception as error:
        server.state.fail_loading(error)
        print(json.dumps({"event": "load_failed", **server.state.receipt}), flush=True)
        raise
    finally:
        server.state.stopping = True
        server.state.ready = False
        server.shutdown()
        serving.join(timeout=5)
        server.server_close()
        print(json.dumps({"event": "stopped", **server.state.receipt}), flush=True)


if __name__ == "__main__":
    main()
