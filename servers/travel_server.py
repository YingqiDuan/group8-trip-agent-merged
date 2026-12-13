"""MCP server "travel": places index, routes, weather and venue pages (read-only).

Run standalone:  python servers/travel_server.py [--http PORT]   (stdio by default)
The app starts it (agent/mcp_pool.py) and connects through LangChain's MCPAdapter.
"""
from fastmcp import FastMCP

import travel_core as core
from session_scope import run_scoped, serve

mcp = FastMCP("travel")


def read_only():
    return {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}


def _run(fn, *args, **kwargs):
    return run_scoped(core, fn, *args, **kwargs)   # the session's state folder; ToolFailure -> ToolError


@mcp.tool(annotations=read_only())
def places_search(query: str = "", near: str | None = None, open_at: str | None = None, kind: str | None = None,
                  indoor_only: bool = False, vegetarian: bool = False, wheelchair: bool = False,
                  max_walk_min: int | None = None, limit: int = 8) -> dict:
    """Search the city places index (museums, markets, restaurants, parks).

    Hard filters run first, then results are ranked by keyword match, popularity and distance.
    near: place_id, "lat,lon", or "current" (the traveler's shared location).
    open_at: local time "YYYY-MM-DDTHH:MM"; keeps only places the index lists as open then.
    kind: museum, aquarium, market, restaurant, library, landmark or park.
    max_walk_min: keep places within this many walking minutes of `near`.
    Index hours can be stale: confirm a pick with venue_status.
    """
    return _run(core.places_search, query, near, open_at, kind, indoor_only, vegetarian, wheelchair, max_walk_min, limit)


@mcp.tool(annotations=read_only())
def route(origin: str, destination: str, mode: str = "walk", depart_at: str | None = None,
          arrive_by: str | None = None, buffer_min: int = 0) -> dict:
    """Travel time and fare between two points (walk, taxi or transit).

    origin/destination: place_id, "lat,lon", or "current".
    depart_at "HH:MM" returns arrive_at. arrive_by "HH:MM" with buffer_min returns latest_departure,
    which protects a booked time slot.
    """
    return _run(core.route, origin, destination, mode, depart_at, arrive_by, buffer_min)


@mcp.tool(annotations=read_only())
def weather(date: str | None = None, hour: int | None = None) -> dict:
    """Forecast for the trip city on a date ("YYYY-MM-DD"); hour (0-23) picks the closest hourly entry."""
    return _run(core.weather, date, hour)


@mcp.tool(annotations=read_only())
def venue_status(place_id: str, date: str | None = None) -> dict:
    """The venue's own page for a date: open or closed, hours, closure notices, ticket price, last update."""
    return _run(core.venue_status, place_id, date)


if __name__ == "__main__":
    serve(mcp)   # stdio, or --http PORT (see session_scope.py)
