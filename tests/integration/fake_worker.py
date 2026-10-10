"""CPU-only HTTP fixture; never import torch or contact robot interfaces."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import signal
import threading
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--receipt", required=True)
    parser.add_argument("--delay", type=float, default=0)
    parser.add_argument("--exit-code", type=int)
    parser.add_argument("--exit-after", type=float)
    parser.add_argument("--malformed", action="store_true")
    parser.add_argument("--ignore-term", action="store_true")
    args = parser.parse_args()
    print(json.dumps({"env": dict(os.environ)}), flush=True)
    if args.ignore_term:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if args.exit_code is not None:
        raise SystemExit(args.exit_code)
    if args.delay:
        time.sleep(args.delay)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/receipt":
                self.send_error(404)
                return
            body = b"invalid-json" if args.malformed else args.receipt.encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *values):
            print(format % values, flush=True)

    if args.exit_after is not None:
        def exit_later():
            time.sleep(args.exit_after)
            os._exit(0)
        threading.Thread(target=exit_later, daemon=True).start()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.serve_forever(poll_interval=0.02)


if __name__ == "__main__":
    main()
