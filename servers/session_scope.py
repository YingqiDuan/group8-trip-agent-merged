"""Run a tool call against the right session's state folder, and start a server in either mode.

stdio mode (MCP_TRANSPORT=stdio): the app starts one server pair per turn and sets
TRIP_AGENT_STATE_DIR to the session's folder, so no header is needed.
HTTP mode (default): the app starts one long-lived server pair per instance (agent/mcp_pool.py).
Every request carries the session id in the x-trip-session header, and the tool runs against
STATE_DIR/sessions/<id>, the same folder the app uses for that session.
"""
import argparse
import re

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers

_SID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def run_scoped(core, fn, *args, **kwargs):
    sid = (get_http_headers() or {}).get("x-trip-session", "")
    token = None
    if sid and sid != "-":
        if not _SID.match(sid):  # never build a path from an unchecked header
            raise ToolError("Invalid session id.")
        token = core.use_state_dir(core.STATE_DIR / "sessions" / sid)
    try:
        return fn(*args, **kwargs)
    except core.ToolFailure as exc:
        raise ToolError(str(exc)) from exc
    finally:
        if token is not None:
            core.reset_state_dir(token)


def serve(mcp):
    """stdio by default; --http PORT serves streamable HTTP on 127.0.0.1 only (not reachable from outside)."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--http", type=int, metavar="PORT")
    a = ap.parse_args()
    if a.http:
        mcp.run(transport="http", host="127.0.0.1", port=a.http, path="/mcp", log_level="warning",
                stateless_http=True, show_banner=False)
    else:
        mcp.run(show_banner=False)
