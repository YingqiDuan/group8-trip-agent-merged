import copy
import operator
from .message import add_messages
from ..types import GraphInterrupt, Interrupt, Command, _RESUME, _NOTSET
START, END = "__start__", "__end__"
REDUCERS = {"messages": add_messages, "trace": operator.add}
class StateGraph:
    def __init__(self, schema):
        self.nodes, self.edges, self.cond = {}, {}, {}
    def add_node(self, name, fn): self.nodes[name] = fn
    def add_edge(self, a, b): self.edges[a] = b
    def add_conditional_edges(self, a, fn, path_map): self.cond[a] = (fn, path_map)
    def compile(self, checkpointer=None): return Compiled(self, checkpointer)
class Compiled:
    def __init__(self, g, cp):
        self.g, self.cp = g, cp
        self.visited = []
    def _apply(self, state, update):
        for k, v in (update or {}).items():
            if k in REDUCERS:
                state[k] = REDUCERS[k](state.get(k, []), v)
            else:
                state[k] = v
    def _next(self, node, state):
        if node in self.g.cond:
            fn, pm = self.g.cond[node]
            return pm[fn(state)]
        return self.g.edges[node]
    async def ainvoke(self, inp, config):
        tid = config["configurable"]["thread_id"]
        saved = self.cp.data.get(tid, {"state": {}, "next": None})
        state = copy.copy(saved["state"])
        if isinstance(inp, Command):
            node = saved["next"]
            assert node, "nothing to resume"
            _RESUME[0] = inp.resume
        else:
            self._apply(state, inp)
            node = self.g.edges[START]
            _RESUME[0] = _NOTSET
        for _ in range(config.get("recursion_limit", 25)):
            self.visited.append(node)
            try:
                update = await self.g.nodes[node](state)
            except GraphInterrupt as gi:
                self.cp.data[tid] = {"state": state, "next": node}
                return {**state, "__interrupt__": [Interrupt(gi.value)]}
            _RESUME[0] = _NOTSET
            self._apply(state, update)
            node = self._next(node, state)
            if node == END:
                self.cp.data[tid] = {"state": state, "next": None}
                return dict(state)
        raise RuntimeError("recursion limit")
