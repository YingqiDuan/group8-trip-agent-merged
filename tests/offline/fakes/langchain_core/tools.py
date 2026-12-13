import inspect
from .messages import ToolMessage
class FakeTool:
    def __init__(self, fn):
        self.fn, self.name, self.description = fn, fn.__name__, fn.__doc__
        self.metadata = {}
    async def ainvoke(self, call):
        if isinstance(call, dict) and call.get("type") == "tool_call":
            out = self.fn(**call["args"])
            return ToolMessage(content=str(out), tool_call_id=call["id"], name=self.name)
        return self.fn(**call)
def tool(fn):
    return FakeTool(fn)
