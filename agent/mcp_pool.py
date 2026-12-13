"""Long-lived MCP servers, one pair per app instance (Assignment 6 scaling fix).

Measured with ops/load_test.py on one CPU: starting both MCP servers over stdio costs about
1.8 CPU-seconds, and the A4 design did that on every turn. So one vCPU topped out near 0.5
turns per second, and 5 concurrent users already waited about 11 s per turn before any model time.

Now each app process starts the two servers once, as local HTTP services bound to 127.0.0.1, and
every turn connects to them. The session id travels in the x-trip-session header, so each tool
call still reads and writes only that session's state folder (servers/session_scope.py).
A server that has died is started again on the next turn. MCP_TRANSPORT=stdio switches back
to one server pair per turn.
"""
import atexit
import os
import socket
import subprocess
import sys
import threading
import time

from . import config

SERVERS = {"travel": "travel_server.py", "booking": "booking_server.py"}
_PASS_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
             "http_proxy", "https_proxy", "no_proxy", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")
_LOCK = threading.Lock()
_PROCS: dict = {}          # name -> (Popen, port)
STARTS = {"count": 0}      # how many times a server was (re)started, shown on the Ops page


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_ready(proc, port: int, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"MCP server exited at start-up (code {proc.returncode})")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.05)
    proc.kill()
    raise TimeoutError(f"MCP server on port {port} did not start within {timeout:.0f}s")


def _start(name: str):
    port = _free_port()
    # Only what the server needs: no API keys or other secrets reach the tool servers.
    env = {k: os.environ[k] for k in _PASS_ENV if k in os.environ}
    env.update(config.server_env(shared=True))
    proc = subprocess.Popen([sys.executable, str(config.ROOT / "servers" / SERVERS[name]), "--http", str(port)],
                            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    _wait_ready(proc, port)
    STARTS["count"] += 1
    return proc, port


def urls() -> dict:
    """Server URLs for this instance, starting (or restarting) a server when needed."""
    with _LOCK:
        for name in SERVERS:
            entry = _PROCS.get(name)
            if entry is None or entry[0].poll() is not None:
                _PROCS[name] = _start(name)
        return {name: f"http://127.0.0.1:{port}/mcp" for name, (_, port) in _PROCS.items()}


def stop() -> None:
    with _LOCK:
        for proc, _ in _PROCS.values():
            if proc.poll() is None:
                proc.terminate()
        for proc, _ in _PROCS.values():
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        _PROCS.clear()


atexit.register(stop)
