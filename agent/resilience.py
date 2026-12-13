"""Model calls that degrade gracefully (Assignment 6).

Layer 1  The Anthropic SDK retries 429 / 5xx / connection errors with exponential backoff
         (MODEL_MAX_RETRIES) and gives up after MODEL_TIMEOUT_S per request.
Layer 2  If the primary model still fails, the same messages go to FALLBACK_MODEL with the same
         tools. Quality may drop, but the traveler gets an answer and the turn is flagged.
Layer 3  If both fail, ModelUnavailable is raised; the runner turns it into a fixed message
         based on any changes already made to the trip.

Every attempt is recorded on the current turn (model, latency, tokens, cost, fallback flag).
"""
import time

from . import observability as obs


class ModelUnavailable(RuntimeError):
    pass


class ResilientModel:
    def __init__(self, primary, primary_name: str, role: str, fallback=None, fallback_name: str | None = None):
        self.primary, self.primary_name, self.role = primary, primary_name, role
        self.fallback, self.fallback_name = fallback, fallback_name

    async def _attempt(self, runnable, name, messages, is_fallback):
        t0 = time.perf_counter()
        try:
            msg = await runnable.ainvoke(messages)
        except Exception as exc:
            turn = obs.current()
            if turn:
                turn.model_call(name, self.role, (time.perf_counter() - t0) * 1000, False,
                                error=f"{type(exc).__name__}: {str(exc)[:160]}", fallback=is_fallback)
            raise
        turn = obs.current()
        if turn:
            turn.model_call(name, self.role, (time.perf_counter() - t0) * 1000, True, msg=msg, fallback=is_fallback)
        return msg

    async def ainvoke(self, messages):
        try:
            return await self._attempt(self.primary, self.primary_name, messages, False)
        except Exception as first:
            if self.fallback is None:
                raise ModelUnavailable(f"{self.role} model failed: {type(first).__name__}") from first
            turn = obs.current()
            if turn:
                turn.event("model_fallback", role=self.role, frm=self.primary_name, to=self.fallback_name,
                           reason=type(first).__name__)
            try:
                return await self._attempt(self.fallback, self.fallback_name, messages, True)
            except Exception as second:
                raise ModelUnavailable(f"{self.role} model and fallback failed: "
                                       f"{type(first).__name__}, {type(second).__name__}") from second
