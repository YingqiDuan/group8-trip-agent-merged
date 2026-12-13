"""Settings. Override any of these with environment variables (see .env.example)."""
import contextvars
import os
import sys
from pathlib import Path

# FastMCP: no start-up banner, no PyPI update check, warnings only. In stdio mode the servers start
# on every turn, and each start used to print two banner boxes into the logs. Set before fastmcp
# is imported (this module is imported first).
_FASTMCP_ENV = {"FASTMCP_SHOW_SERVER_BANNER": "false", "FASTMCP_CHECK_FOR_UPDATES": "off", "FASTMCP_LOG_LEVEL": "WARNING"}
for _k, _v in _FASTMCP_ENV.items():
    os.environ.setdefault(_k, _v)

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
STATE_DIR = Path(os.environ.get("TRIP_AGENT_STATE_DIR", ROOT / "demo_state"))
LOG_DIR = Path(os.environ.get("TRIP_AGENT_LOG_DIR", ROOT / "logs"))

# Per-session isolation: each browser session gets its own state folder (trip record, profile,
# provider sandbox), so concurrent users never share a trip. Without a session id (tests, CLI)
# the base folder is used, as before.
_SESSION = contextvars.ContextVar("trip_agent_session", default=None)


def use_session(session_id: str | None) -> None:
    _SESSION.set(session_id)


def current_session() -> str | None:
    return _SESSION.get()


def state_dir() -> Path:
    sid = _SESSION.get()
    return STATE_DIR / "sessions" / sid if sid else STATE_DIR


# Demo mode: no API key needed. A rule-based stand-in (agent/demo_model.py) plays both Claude
# models; the graph, MCP servers, tools, approval gate and checks stay the real code.
# A configured Gemini key takes precedence unless the backend is explicitly selected.
MODEL_BACKEND = os.environ.get("MODEL_BACKEND", "gemini" if os.getenv("GEMINI_API_KEY") else "api").strip().lower()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
IS_GEMINI = MODEL_BACKEND == "gemini"
KEY_NAME = "GEMINI_API_KEY" if IS_GEMINI else "ANTHROPIC_API_KEY"
ANTHROPIC_WORKSPACE_ID = os.environ.get("ANTHROPIC_WORKSPACE_ID") or None
_demo = os.environ.get("DEMO_MODE", "").strip().lower()
DEMO_MODE = _demo in ("1", "true", "yes") or (
    _demo not in ("0", "false", "no") and MODEL_BACKEND != "cli" and not os.environ.get(KEY_NAME)
)

AGENT_MODEL = GEMINI_MODEL if IS_GEMINI else os.environ.get("AGENT_MODEL", "claude-sonnet-5-5")
ROUTER_MODEL = GEMINI_MODEL if IS_GEMINI else os.environ.get("ROUTER_MODEL", "claude-haiku-5-5")
AGENT_EFFORT = os.environ.get("AGENT_EFFORT") or None      # e.g. "medium" for faster replies
AGENT_MAX_TOKENS = int(os.environ.get("AGENT_MAX_TOKENS", "16000"))
MAX_TOOL_ROUNDS = int(os.environ.get("MAX_TOOL_ROUNDS", "8"))     # ReAct rounds per turn
MAX_CHECK_RETRIES = int(os.environ.get("MAX_CHECK_RETRIES", "1"))  # validator send-backs per turn
HISTORY_TURNS = int(os.environ.get("HISTORY_TURNS", "10"))         # traveler turns kept in the prompt

# Production settings (Assignment 6): resilience, limits, release info.
FALLBACK_MODEL = "" if IS_GEMINI else os.environ.get("FALLBACK_MODEL", "claude-haiku-5-5")  # used if the agent model keeps failing
MODEL_TIMEOUT_S = float(os.environ.get("MODEL_TIMEOUT_S", "60"))       # per model request
MODEL_MAX_RETRIES = int(os.environ.get("MODEL_MAX_RETRIES", "2"))      # SDK retries 429/5xx with backoff
TOOL_TIMEOUT_S = float(os.environ.get("TOOL_TIMEOUT_S", "20"))         # per MCP tool call
MAX_INPUT_CHARS = int(os.environ.get("MAX_INPUT_CHARS", "4000"))
MAX_TURNS_PER_SESSION = int(os.environ.get("MAX_TURNS_PER_SESSION", "40"))  # cost guard per browser session
SESSION_TTL_HOURS = float(os.environ.get("SESSION_TTL_HOURS", "24"))   # idle session folders are pruned
APP_ACCESS_CODE = os.environ.get("APP_ACCESS_CODE", "")                # optional gate for the public URL
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")                  # protects the Ops metrics page
APP_VERSION = os.environ.get("APP_VERSION") or os.environ.get("GIT_SHA", "dev")[:12]
LOG_USER_TEXT = os.environ.get("LOG_USER_TEXT", "redacted")            # redacted | off


# How the app reaches the two MCP servers (Assignment 6):
#   http   one long-lived server pair per instance on 127.0.0.1, session id in a header (agent/mcp_pool.py)
#   stdio  a new server pair for every turn, as in Assignment 4 (about 1.8 CPU-seconds per turn)
MCP_TRANSPORT = os.environ.get("MCP_TRANSPORT", "http").strip().lower()


def server_env(shared: bool = False) -> dict:
    """Environment for the MCP servers. shared=True: one server for all sessions (HTTP mode)."""
    return {
        "TRIP_AGENT_STATE_DIR": str(STATE_DIR if shared else state_dir()),
        "WEATHER_LIVE": os.environ.get("WEATHER_LIVE", "0"),
        "PYTHONIOENCODING": "utf-8",
        **{k: os.environ.get(k, v) for k, v in _FASTMCP_ENV.items()},
    }


def mcp_config(urls: dict | None = None):
    """MCPConfig for LangChain's MCPAdapter: the two servers over HTTP (urls given) or stdio.

    FastMCP prefixes each tool with its server key, e.g. travel_places_search, booking_purchase.
    """
    if urls:
        headers = {"x-trip-session": current_session() or "-"}
        return {"mcpServers": {name: {"url": url, "transport": "http", "headers": headers}
                               for name, url in urls.items()}}
    env = server_env()
    return {
        "mcpServers": {
            "travel": {"command": sys.executable, "args": [str(ROOT / "servers" / "travel_server.py")], "env": env},
            "booking": {"command": sys.executable, "args": [str(ROOT / "servers" / "booking_server.py")], "env": env},
        }
    }
