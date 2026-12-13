"""Helpers for message content (Claude replies can be lists of content blocks)."""
import json
import re

ANALYSIS = re.compile(r"<analysis>(.*?)</analysis>", re.S | re.I)
_MODEL_NAME = re.compile(r"\b(?:Google(?:'s)?\s+)?Gemini(?:[-_][\w.-]+|\s+\d+(?:\.\d+)*(?:\s+(?:Flash|Pro|Lite))*)?", re.I)


def public_text(text: str) -> str:
    """Keep model identifiers out of generated replies and user-visible traces."""
    return _MODEL_NAME.sub("AI assistant", text)


def message_text(msg) -> str:
    content = getattr(msg, "content", msg)
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
    return "\n".join(p for p in parts if p)


def strip_analysis(text: str) -> str:
    """The hidden <analysis> block is removed before the traveler sees the reply (A2 design)."""
    text = ANALYSIS.sub("", text or "")
    text = re.sub(r"<analysis>.*", "", text, flags=re.S | re.I)  # unterminated block
    return text.strip()


def analysis_of(msg) -> str:
    m = ANALYSIS.search(message_text(msg))
    return " ".join(m.group(1).split()) if m else ""


def parse_json_object(text: str):
    if not text:
        return None
    text = text.strip()
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        pass
    fenced = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    start, end = fenced.find("{"), fenced.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(fenced[start:end + 1])
        except json.JSONDecodeError:
            return None
    return None


def short(text: str, n: int = 220) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"
