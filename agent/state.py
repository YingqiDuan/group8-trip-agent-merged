"""Graph state. `messages` and `trace` are append-only (reducers); the rest is per turn."""
import operator
from typing import Annotated

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
try:
    from typing_extensions import TypedDict
except ImportError:  # Offline tests also run in a bare Python environment.
    from typing import TypedDict


class TripState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    user_text: str          # raw traveler message for this turn
    turn: int
    route: dict             # router decision: stage, missing fields, reason
    steps: int              # ReAct rounds used this turn
    retries: int            # validator send-backs this turn
    pending: dict | None    # purchase waiting for approval
    decision: str | None    # confirm / decline from the approval gate
    next_hop: str | None    # where the booking nodes route next
    check: dict | None      # last validator report
    flags: dict | None      # A5 input guard: injection / emergency flags for this turn
    trace: Annotated[list[dict], operator.add]
