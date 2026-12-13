SCRIPT = None
CALLS = []
class _Bound:
    def __init__(self, llm, tools, tool_choice):
        self.llm, self.tools, self.tool_choice = llm, tools, tool_choice
    async def ainvoke(self, messages):
        CALLS.append((self.llm.model, self.tool_choice))
        return SCRIPT(self.llm.model, messages, self.tools, self.tool_choice)
class ChatAnthropic:
    def __init__(self, model, max_tokens=None, **kw):
        assert "temperature" not in kw
        self.model = model
    def bind_tools(self, tools, tool_choice=None):
        return _Bound(self, tools, tool_choice)
    async def ainvoke(self, messages):
        CALLS.append((self.model, None))
        return SCRIPT(self.model, messages, None, None)
