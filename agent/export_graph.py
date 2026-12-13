"""Print the compiled graph as Mermaid:  python -m agent.export_graph > docs/graph.mmd"""
import asyncio
import os

from langchain.mcp import MCPAdapter

from . import config
from .graph import build_graph


async def main():
    os.environ.setdefault("ANTHROPIC_API_KEY", "not-needed-for-export")
    async with MCPAdapter(config.mcp_config()) as adapter:
        graph = build_graph(await adapter.list_tools())
        print(graph.get_graph().draw_mermaid())


if __name__ == "__main__":
    asyncio.run(main())
