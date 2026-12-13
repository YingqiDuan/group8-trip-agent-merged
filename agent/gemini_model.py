"""Gemini REST client for structured schedules and the existing LangGraph tool loop."""
import asyncio
import os
import re
import time

import requests

from . import config


class GeminiError(RuntimeError):
    """User-safe messages only. Never log a response body or request headers."""

    def __init__(self, message, reason="AI service error"):
        super().__init__(message)
        self.metric_reason = reason


def generate(system, prompt, *, model=None, as_json=False, schema=None, max_tokens=4096, timeout=30, retries=1):
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise GeminiError("The AI service is not configured.", "Configuration")
    model = model or config.GEMINI_MODEL
    if not re.fullmatch(r"gemini-[a-z0-9.-]+", model):
        raise GeminiError("Invalid AI service configuration.", "Configuration")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    settings = {"maxOutputTokens": max_tokens}
    if as_json:
        settings["responseMimeType"] = "application/json"
    if schema:
        settings["responseJsonSchema"] = schema
    if not as_json:
        system += "\nUse English for all traveler-facing text. Retain proper names."
    body = {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": settings}
    for attempt in range(retries + 1):
        try:
            response = requests.post(url, json=body, headers={"x-goog-api-key": key},
                                     timeout=(5, timeout), allow_redirects=False)
        except requests.RequestException as exc:
            if attempt >= retries:
                reason = "Timeout" if isinstance(exc, requests.Timeout) else "Connection error"
                raise GeminiError("The AI service could not be reached.", reason) from None
        else:
            if response.status_code == 200:
                break
            if response.status_code == 429:
                raise GeminiError("AI quota reached. Try again later.", "Rate limit or quota")
            if response.status_code < 500 or attempt >= retries:
                raise GeminiError(f"The AI service returned HTTP {response.status_code}.", f"HTTP {response.status_code}")
        time.sleep(0.5 * (attempt + 1))
    try:
        data = response.json()
        candidate = data["candidates"][0]
        text = "".join(p.get("text", "") for p in candidate["content"]["parts"] if not p.get("thought"))
        if not text.strip() or candidate.get("finishReason") not in (None, "STOP"):
            raise GeminiError("The AI service did not complete the response.", "Incomplete response")
    except (KeyError, ValueError, TypeError, IndexError):
        raise GeminiError("The AI service returned an incomplete response.", "Incomplete response") from None
    usage = data.get("usageMetadata", {})
    sent = usage.get("promptTokenCount", 0)
    received = usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
    return text.strip(), {"input_tokens": sent, "output_tokens": received, "total_tokens": sent + received,
                          "input_token_details": {"cache_read": usage.get("cachedContentTokenCount", 0)}}


class GeminiChat:
    """Use the same explicit TOOL_CALL protocol and approval gate as the CLI adapter."""

    def __init__(self, model, timeout=30, max_retries=1, max_tokens=4096, **_):
        self.options = dict(model=model, timeout=timeout, retries=max_retries, max_tokens=max_tokens)
        self.usage_metadata = None

    async def generate(self, system, convo, *, as_json=False):
        text, self.usage_metadata = await asyncio.to_thread(
            generate, system, convo, as_json=as_json, **self.options)
        return text

    def bind_tools(self, tools, tool_choice=None):
        from .cli_model import TextToolBinding
        return TextToolBinding(self, tools, tool_choice)

    async def ainvoke(self, messages):
        from langchain_core.messages import AIMessage
        from .cli_model import transcript
        system, convo = transcript(messages)
        text = await self.generate(system or "Classify the message. Reply with one JSON object.", convo, as_json=True)
        return AIMessage(content=text, usage_metadata=self.usage_metadata)
