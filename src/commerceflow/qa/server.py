"""Loopback HTTP server for the synthetic checkout fixture."""

from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit


@contextmanager
def serve_storefront(path: Path = Path("qa/storefront/index.html")) -> Iterator[str]:
    html = path.read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *args: object) -> None:
            pass

        def send_body(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            if url.path == "/":
                self.send_body(200, "text/html; charset=utf-8", html)
            elif url.path == "/favicon.ico":
                self.send_body(204, "image/x-icon", b"")
            elif url.path == "/api/shipping-rates":
                if parse_qs(url.query).get("fail") == ["1"]:
                    self.send_body(500, "application/json", b'{"error":"shipping unavailable"}')
                else:
                    self.send_body(200, "application/json", b'{"available":true}')
            else:
                self.send_body(404, "text/plain", b"Not found")

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()
