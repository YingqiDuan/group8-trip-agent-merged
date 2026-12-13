class BaseMessage:
    type = "base"
    def __init__(self, content="", additional_kwargs=None, id=None, **kw):
        self.content = content
        self.additional_kwargs = additional_kwargs or {}
        self.id = id
        for k, v in kw.items():
            setattr(self, k, v)
    def __repr__(self):
        return f"{type(self).__name__}({str(self.content)[:60]!r})"
class HumanMessage(BaseMessage): type = "human"
class SystemMessage(BaseMessage): type = "system"
class AIMessage(BaseMessage):
    type = "ai"
    def __init__(self, content="", tool_calls=None, **kw):
        super().__init__(content, **kw)
        self.tool_calls = tool_calls or []
class ToolMessage(BaseMessage):
    type = "tool"
    def __init__(self, content="", tool_call_id=None, status="success", artifact=None, name=None, **kw):
        if tool_call_id is None:
            raise ValueError("tool_call_id required")
        if not isinstance(content, (str, list)):
            raise ValueError("content must be str or list")
        super().__init__(content, **kw)
        self.tool_call_id, self.status, self.artifact, self.name = tool_call_id, status, artifact, name
AnyMessage = BaseMessage
