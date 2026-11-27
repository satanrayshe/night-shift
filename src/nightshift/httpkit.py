"""A very small HTTP toolkit on the standard library.

Every Night Shift process (sandbox services, hands) is a ``ThreadingHTTPServer``
built with :class:`App`. Keeping this dependency-free means ``pip install -e .``
pulls nothing and a judge's setup cannot break on a wheel.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


class Request:
    def __init__(self, handler: BaseHTTPRequestHandler, params: dict):
        u = urlparse(handler.path)
        self.method = handler.command
        self.path = u.path
        self.query = {k: v[0] for k, v in parse_qs(u.query).items()}
        self.params = params
        self.headers = handler.headers
        n = int(handler.headers.get("Content-Length") or 0)
        self.body = handler.rfile.read(n) if n else b""
        self.handler = handler

    def json(self) -> dict:
        if not self.body:
            return {}
        try:
            v = json.loads(self.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise HTTPError(400, "body is not valid JSON")
        if not isinstance(v, dict):
            raise HTTPError(400, "JSON body must be an object")
        return v

    @property
    def bearer(self) -> str:
        a = self.headers.get("Authorization") or ""
        return a[7:] if a.startswith("Bearer ") else ""


class HTTPError(Exception):
    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status = status
        self.payload = {"error": message, **extra}


class Raw:
    """A non-JSON response."""

    def __init__(self, body: bytes | str, content_type: str = "text/plain; charset=utf-8", status: int = 200):
        self.body = body.encode("utf-8") if isinstance(body, str) else body
        self.content_type = content_type
        self.status = status


class Stream:
    """Marker: the handler wrote the response itself (server-sent events)."""


class App:
    def __init__(self, name: str):
        self.name = name
        self.routes: list[tuple[str, re.Pattern, callable]] = []
        self.fallback = None  # used by the edge proxy

    def route(self, method: str, pattern: str):
        rx = re.compile("^" + re.sub(r"<(\w+)>", r"(?P<\1>[^/]+)", pattern) + "$")

        def deco(fn):
            self.routes.append((method, rx, fn))
            return fn

        return deco

    def dispatch(self, handler: BaseHTTPRequestHandler):
        path = urlparse(handler.path).path
        for method, rx, fn in self.routes:
            if method != handler.command:
                continue
            m = rx.match(path)
            if m:
                return fn(Request(handler, m.groupdict()))
        if self.fallback:
            return self.fallback(Request(handler, {}))
        # Read the body so the connection stays usable, then refuse.
        n = int(handler.headers.get("Content-Length") or 0)
        if n:
            handler.rfile.read(n)
        raise HTTPError(404, f"no route {handler.command} {path}")

    def make_handler(self):
        app = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "nightshift/" + app.name

            def log_message(self, *a):  # quiet
                pass

            def _send(self, status: int, body: bytes, ctype: str):
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionError, OSError):
                    pass

            def _handle(self):
                try:
                    out = app.dispatch(self)
                    if isinstance(out, Stream):
                        return
                    if isinstance(out, Raw):
                        return self._send(out.status, out.body, out.content_type)
                    status = 200
                    if isinstance(out, tuple):
                        status, out = out
                    self._send(status, json.dumps(out).encode("utf-8"), "application/json")
                except HTTPError as e:
                    self._send(e.status, json.dumps(e.payload).encode("utf-8"), "application/json")
                except (BrokenPipeError, ConnectionError):
                    pass
                except Exception as e:  # last resort: never leak a traceback to a client
                    self._send(500, json.dumps({"error": f"{type(e).__name__}: {e}"}).encode("utf-8"), "application/json")

            do_GET = do_POST = do_DELETE = do_PUT = _handle

        return H

    def serve(self, port: int, host: str = "127.0.0.1", background: bool = False):
        ThreadingHTTPServer.daemon_threads = True
        ThreadingHTTPServer.request_queue_size = 128
        srv = ThreadingHTTPServer((host, port), self.make_handler())
        if background:
            threading.Thread(target=srv.serve_forever, name=f"{self.name}-http", daemon=True).start()
            return srv
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        return srv


def require_token(req: Request, *accepted: str) -> None:
    if not req.bearer or req.bearer not in accepted:
        raise HTTPError(403, "forbidden: missing or wrong token")


class CallError(Exception):
    def __init__(self, status: int, message: str, body=None):
        super().__init__(message)
        self.status = status  # 0 = transport failure / timeout
        self.body = body


def call(method: str, url: str, body: dict | None = None, token: str | None = None,
         timeout: float = 5.0, raw: bool = False):
    """HTTP client. Returns parsed JSON (or text when ``raw``). Raises CallError."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = r.read().decode("utf-8", "replace")
            return text if raw else (json.loads(text) if text else {})
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = {"error": text[:300]}
        msg = parsed.get("error") if isinstance(parsed, dict) else text[:300]
        raise CallError(e.code, str(msg), parsed) from None
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        raise CallError(0, f"{type(e).__name__}: {e}") from None
    except ValueError as e:
        raise CallError(0, f"bad JSON from {url}: {e}") from None


def wait_until(fn, timeout: float, interval: float = 0.25) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


class Counters:
    """Thread-safe metric counters and gauges exposed as flat JSON on /metrics."""

    def __init__(self):
        self._lock = threading.Lock()
        self._v: dict[str, float] = {}

    def inc(self, name: str, by: float = 1.0):
        with self._lock:
            self._v[name] = self._v.get(name, 0.0) + by

    def set(self, name: str, value: float):
        with self._lock:
            self._v[name] = value

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._v)


class LogFile:
    """Line-oriented service log: ``<iso ts> <LEVEL> <service> <message>``."""

    def __init__(self, path, service: str):
        self.path = path
        self.service = service
        self.level = "INFO"
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)

    def _write(self, level: str, msg: str):
        ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".%03dZ" % (int(time.time() * 1000) % 1000)
        line = f"{ts} {level} {self.service} {msg}\n"
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line)

    def info(self, msg: str):
        self._write("INFO", msg)

    def warn(self, msg: str):
        self._write("WARN", msg)

    def error(self, msg: str):
        self._write("ERROR", msg)

    def debug(self, msg: str):
        if self.level == "DEBUG":
            self._write("DEBUG", msg)
