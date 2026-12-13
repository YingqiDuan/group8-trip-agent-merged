import uuid
def add_messages(left, right):
    out = list(left)
    for m in right:
        if m.id is None:
            m.id = uuid.uuid4().hex
        for i, old in enumerate(out):
            if old.id == m.id:
                out[i] = m
                break
        else:
            out.append(m)
    return out
