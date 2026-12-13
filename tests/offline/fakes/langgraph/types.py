_NOTSET = object()
_RESUME = [_NOTSET]
class GraphInterrupt(Exception):
    def __init__(self, value): self.value = value
class Interrupt:
    def __init__(self, value): self.value = value
class Command:
    def __init__(self, resume=None): self.resume = resume
def interrupt(value):
    if _RESUME[0] is not _NOTSET:
        v = _RESUME[0]
        _RESUME[0] = _NOTSET
        return v
    raise GraphInterrupt(value)
