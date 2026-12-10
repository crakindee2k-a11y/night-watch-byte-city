"""Minimal threaded HTTP wrapper for Night Watch."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .engine import NightWatch


class Handler(BaseHTTPRequestHandler):
    engine = NightWatch()

    def do_GET(self) -> None:
        if self.path != "/health":
            self.send_error(404)
            return
        self._respond(200, {"status": "ok"})

    def do_POST(self) -> None:
        if self.path != "/decide":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._respond(400, {"error": "MALFORMED_JSON"})
            return
        status, body = self.engine.handle_raw(self.rfile.read(length))
        self._respond(status, body)

    def _respond(self, status: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt: str, *args: object) -> None:
        return


def main() -> None:
    from os import environ
    host = environ.get("HOST", "0.0.0.0")
    port = int(environ.get("PORT", "8000"))
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
