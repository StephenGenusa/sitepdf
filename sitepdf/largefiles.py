"""Hands large files to the browser from a local web server.

A body passed to Playwright's route.fulfill travels to the browser in one
message. A 40 MB body arrives; a 95 MB one closes the page about 40 seconds
later (a 94 MB GIF on unsloth.ai did). So a large file is answered with a
redirect to this server, and the browser downloads it in the ordinary way.
"""
import http.server
import secrets
import threading

# bodies up to this size go through route.fulfill as before
DIRECT_LIMIT = 32 * 1024 * 1024

# Chromium asks for this before a public page may load from 127.0.0.1
PERMISSION = "local-network-access"


class LargeFiles:
    def __init__(self, limit: int = DIRECT_LIMIT):
        self.limit = limit
        self._bodies: dict[str, tuple[str, bytes]] = {}
        bodies = self._bodies

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                found = bodies.get(self.path)
                if found is None:
                    self.send_error(404)
                    return
                content_type, body = found
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                # the page is on another origin; let its scripts read the file too
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass  # the page closed before the file arrived

            def log_message(self, *args):
                pass

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.base = f"http://127.0.0.1:{self._httpd.server_address[1]}/"
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def is_ours(self, url: str) -> bool:
        return url.startswith(self.base)

    def offer(self, body: bytes, headers: dict) -> str | None:
        """The address to send the browser to for body, or None when it is small."""
        if len(body) <= self.limit:
            return None
        content_type = next((v for k, v in headers.items() if k.lower() == "content-type"),
                            "application/octet-stream")
        name = secrets.token_urlsafe(16)
        self._bodies["/" + name] = (content_type, body)
        return self.base + name

    def clear(self) -> None:
        """Forget the files of the page just finished."""
        self._bodies.clear()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._bodies.clear()


def answer(route, large: LargeFiles | None, *, status: int, headers: dict, body: bytes) -> None:
    """Fulfill route with body, through the local server when the body is large."""
    address = large.offer(body, headers) if large is not None else None
    if address is None:
        route.fulfill(status=status, headers=headers, body=body)
    else:
        # the page may read the file on the local server, so it may follow this too
        route.fulfill(status=302, headers={"location": address,
                                           "access-control-allow-origin": "*"})
