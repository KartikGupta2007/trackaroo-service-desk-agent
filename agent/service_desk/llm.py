"""Groq chat client (OpenAI-compatible endpoint). Groq is the only supported provider.

Error classes are kept apart on purpose:
- 429 -> wait (retry-after header, else exponential backoff) while the deadline allows, then RateLimited;
- 401/403 -> AuthError at once, no retry (a bad key never fixes itself);
- 5xx / network -> one retry, then LLMError.

Pacing: Groq reports the remaining tokens-per-minute budget on every response. When the last
response says the next request will not fit, the client waits for the window to refill instead of
spending a request on a 429. This adapts to whatever limits the key's organisation has.
"""
import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h)")
_UNIT_S = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}


class LLMError(Exception):
    pass


class RateLimited(LLMError):
    pass


class AuthError(LLMError):
    pass


@dataclass
class Usage:
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


def _retry_after(response):
    try:
        return max(0.0, float(response.headers.get("retry-after", "")))
    except ValueError:
        return None


def parse_duration_s(value):
    """Groq reset headers look like '7.66s', '2m59.56s' or '120ms'. None if absent or unparseable."""
    parts = _DURATION_RE.findall(value or "")
    return sum(float(n) * _UNIT_S[u] for n, u in parts) if parts else None


class GroqClient:
    def __init__(self, model, api_key, transport=None, sleep=asyncio.sleep, max_backoff_s=20.0, max_tokens=700):
        self.model, self.api_key = model, api_key
        self.sleep, self.max_backoff_s, self.max_tokens = sleep, max_backoff_s, max_tokens
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.http = httpx.AsyncClient(base_url=GROQ_BASE_URL, headers=headers, transport=transport)
        # shortcut: pacing state is per process and not locked; fine for sequential traffic,
        # concurrent callers may both send and one gets a 429 (still handled). Upgrade: shared limiter.
        self._tokens_left = None
        self._tokens_reset_at = 0.0

    @classmethod
    def from_settings(cls, settings):
        if settings.llm_provider != "groq":
            raise ValueError(f"LLM_PROVIDER must be 'groq', got {settings.llm_provider!r}")
        return cls(settings.llm_model, settings.llm_api_key)

    async def aclose(self):
        await self.http.aclose()

    def _note_limits(self, response):
        left = response.headers.get("x-ratelimit-remaining-tokens")
        reset_s = parse_duration_s(response.headers.get("x-ratelimit-reset-tokens"))
        if left is not None and reset_s is not None:
            try:
                self._tokens_left = int(float(left))
                self._tokens_reset_at = time.monotonic() + reset_s
            except ValueError:
                pass

    def window_tokens_left(self):
        """Tokens left in the provider's minute window per the last response; None if unknown or reset."""
        if self._tokens_left is None or time.monotonic() >= self._tokens_reset_at:
            return None
        return self._tokens_left

    async def _pace(self, needed_tokens, deadline):
        if self._tokens_left is None or self._tokens_left >= needed_tokens:
            return
        wait = self._tokens_reset_at - time.monotonic()
        if 0 < wait and time.monotonic() + wait < deadline:
            log.info("pacing: %d tokens left in the minute window, waiting %.1fs", self._tokens_left, wait)
            await self.sleep(wait)
        self._tokens_left = None  # stale now; the next response refreshes it

    async def chat_json(self, messages, usage, deadline, max_tokens=None, wait=True):
        """Return the raw message content. Every request sent is counted in usage.llm_calls.

        wait=False is for optional callers (reply drafts): no pacing sleep and no 429 retry, so they
        never hold up /process; they get RateLimited instead.
        """
        if not self.api_key:
            raise AuthError("LLM_API_KEY is empty")
        max_tokens = max_tokens or self.max_tokens
        payload = {"model": self.model, "messages": messages, "temperature": 0,
                   "max_tokens": max_tokens, "response_format": {"type": "json_object"}}
        if "gpt-oss" in self.model:
            payload["reasoning_effort"] = "low"  # reasoning tokens count against the daily token cap
        # rough upper bound: ~3 chars per token for mixed Hindi/English, plus the completion cap
        needed = len(json.dumps(messages, ensure_ascii=False)) // 3 + max_tokens
        n429, transient_left = 0, 1
        while True:
            if wait:
                await self._pace(needed, deadline)
            left = deadline - time.monotonic()
            if left <= 0:
                raise RateLimited("thread budget spent") if n429 else LLMError("thread budget spent")
            usage.llm_calls += 1
            try:
                r = await self.http.post("/chat/completions", json=payload, timeout=min(30.0, left))
            except httpx.TransportError as e:
                if transient_left:
                    transient_left -= 1
                    continue
                raise LLMError(f"transport error: {e!r}") from e
            self._note_limits(r)
            if r.status_code == 200:
                try:
                    j = r.json()
                    content = j["choices"][0]["message"]["content"] or ""
                except (ValueError, KeyError, IndexError, TypeError) as e:
                    raise LLMError(f"unexpected response shape: {r.text[:200]}") from e
                u = j.get("usage") or {}
                usage.prompt_tokens += int(u.get("prompt_tokens") or 0)
                usage.completion_tokens += int(u.get("completion_tokens") or 0)
                return content
            if r.status_code in (401, 403):
                log.error("LLM auth failed (HTTP %s): check LLM_API_KEY", r.status_code)
                raise AuthError(f"HTTP {r.status_code}")
            if r.status_code == 429:
                delay = _retry_after(r)
                delay = min(self.max_backoff_s, 2.0 ** n429) if delay is None else delay
                n429 += 1
                if not wait:
                    raise RateLimited("429 and the caller does not wait")
                if time.monotonic() + delay >= deadline:
                    raise RateLimited(f"429 x{n429}, next wait {delay:.1f}s exceeds thread budget")
                log.warning("LLM 429, waiting %.1fs", delay)
                await self.sleep(delay)
                continue
            if r.status_code >= 500 and transient_left:
                transient_left -= 1
                await self.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
                continue
            raise LLMError(f"HTTP {r.status_code}: {r.text[:200]}")
