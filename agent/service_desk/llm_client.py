"""Groq chat client (OpenAI-compatible endpoint). Groq is the only supported provider.

Error classes are kept apart on purpose:
- 429 -> wait (retry-after header, else exponential backoff) while the deadline allows, then RateLimited;
- 401/403 -> AuthError at once, no retry (a bad key never fixes itself);
- 5xx / network -> one retry, then LLMError.

Pacing: Groq reports the remaining tokens-per-minute budget on every response. When the last
response says the next request will not fit, the client waits for the window to refill instead of
spending a request on a 429. This adapts to whatever limits the key's organisation has. The window
refills steadily (dev logs: reset-tokens = used / (limit/60)), so the wait covers only the shortfall.

One model call at a time per process: concurrent callers queue (within their own deadline) instead of
all sending at once and spending requests on 429s.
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
# pacing estimate: dev60 prompts are never above chars/3.3; completions (reasoning + JSON) mean 313, max 437
_CHARS_PER_TOKEN = 3.3
_TYPICAL_COMPLETION = 450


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
    reasoning_tokens: int = 0  # part of completion_tokens, when the provider reports it


def _retry_after(response):
    try:
        return max(0.0, float(response.headers.get("retry-after", "")))
    except ValueError:
        return None


def parse_duration_s(value):
    """Groq reset headers look like '7.66s', '2m59.56s' or '120ms'. None if absent or unparseable."""
    parts = _DURATION_RE.findall(value or "")
    return sum(float(n) * _UNIT_S[u] for n, u in parts) if parts else None


def estimate_tokens(messages, max_tokens):
    """Tokens one request will use, for pacing: a slight overestimate of real dev usage, not the worst case."""
    return int(len(json.dumps(messages, ensure_ascii=False)) / _CHARS_PER_TOKEN) + min(max_tokens, _TYPICAL_COMPLETION)


class GroqClient:
    def __init__(self, model, api_key, transport=None, sleep=asyncio.sleep, max_backoff_s=20.0, max_tokens=700):
        self.model, self.api_key = model, api_key
        self.sleep, self.max_backoff_s, self.max_tokens = sleep, max_backoff_s, max_tokens
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.http = httpx.AsyncClient(base_url=GROQ_BASE_URL, headers=headers, transport=transport)
        self._one_at_a_time = asyncio.Lock()  # pacing state below is read and updated under this lock
        self._tokens_left = self._tokens_limit = None
        self._tokens_noted_at = self._tokens_reset_at = 0.0
        self._credits_back_at = 0.0  # set when Groq says the key's daily limit is used up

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
                self._tokens_limit = int(float(response.headers.get("x-ratelimit-limit-tokens") or 0)) or None
                self._tokens_noted_at = time.monotonic()
                self._tokens_reset_at = self._tokens_noted_at + reset_s
            except ValueError:
                pass

    def out_of_credits(self):
        """True after Groq said the key's daily token or request limit is used up, until its retry-after passes."""
        return time.monotonic() < self._credits_back_at

    def window_tokens_left(self):
        """Tokens left in the provider's minute window per the last response; None if unknown or reset."""
        if self._tokens_left is None or time.monotonic() >= self._tokens_reset_at:
            return None
        return self._tokens_left

    async def _pace(self, needed_tokens, deadline):
        left = self._tokens_left
        if left is None or left >= needed_tokens:
            return
        now = time.monotonic()
        wait = self._tokens_reset_at - now  # until the window is full again
        if self._tokens_limit and self._tokens_limit > left:  # steady refill: wait for the shortfall only
            full_s = self._tokens_reset_at - self._tokens_noted_at
            wait = min(wait, full_s * (needed_tokens - left) / (self._tokens_limit - left)
                       - (now - self._tokens_noted_at))
        if 0 < wait and time.monotonic() + wait < deadline:
            log.info("pacing: %d tokens left in the minute window, waiting %.1fs", self._tokens_left, wait)
            await self.sleep(wait)
        self._tokens_left = None  # stale now; the next response refreshes it

    async def chat_json(self, messages, usage, deadline, max_tokens=None, wait=True):
        """Return the raw message content. Every request sent is counted in usage.llm_calls.

        wait=False is for optional callers (reply drafts): no queueing, no pacing sleep and no 429 retry,
        so they never hold up /process; they get RateLimited instead.
        """
        if not self.api_key:
            raise AuthError("LLM_API_KEY is empty")
        if not wait and self._one_at_a_time.locked():
            raise RateLimited("another model call is in flight")
        try:
            await asyncio.wait_for(self._one_at_a_time.acquire(), max(0.0, deadline - time.monotonic()))
        except TimeoutError:
            raise LLMError("thread budget spent waiting for other model calls") from None
        try:
            return await self._chat_json(messages, usage, deadline, max_tokens, wait)
        finally:
            self._one_at_a_time.release()

    async def _chat_json(self, messages, usage, deadline, max_tokens, wait):
        max_tokens = max_tokens or self.max_tokens
        payload = {"model": self.model, "messages": messages, "temperature": 0,
                   "max_tokens": max_tokens, "response_format": {"type": "json_object"}}
        if "gpt-oss" in self.model:
            payload["reasoning_effort"] = "low"  # reasoning tokens count against the daily token cap
        needed = estimate_tokens(messages, max_tokens)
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
                details = u.get("completion_tokens_details")
                if isinstance(details, dict):
                    usage.reasoning_tokens += int(details.get("reasoning_tokens") or 0)
                return content
            if r.status_code in (401, 403):
                log.error("LLM auth failed (HTTP %s): check LLM_API_KEY", r.status_code)
                raise AuthError(f"HTTP {r.status_code}")
            if r.status_code == 429:
                delay = _retry_after(r)
                if "per day" in r.text:  # "tokens per day (TPD)" / "requests per day (RPD)", not the minute window
                    self._credits_back_at = time.monotonic() + (delay or 600)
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
