"""Groq chat client (OpenAI-compatible endpoint). Groq is the only supported provider.

Error classes are kept apart on purpose:
- 429 -> wait (retry-after header, else exponential backoff) while the deadline allows, then RateLimited;
- 401/403 -> AuthError at once, no retry (a bad key never fixes itself);
- 5xx / network -> one retry, then LLMError.
"""
import asyncio
import logging
import os
import time
from dataclasses import dataclass

import httpx

log = logging.getLogger("agent.llm")

GROQ_BASE_URL = "https://api.groq.com/openai/v1"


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


def _retry_after(r):
    try:
        return max(0.0, float(r.headers.get("retry-after", "")))
    except ValueError:
        return None


class LLMClient:
    def __init__(self, provider, model, api_key, transport=None,
                 sleep=asyncio.sleep, max_backoff_s=20.0, max_tokens=700):
        if provider != "groq":
            raise ValueError(f"LLM_PROVIDER must be 'groq', got {provider!r}")
        self.model, self.api_key = model, api_key
        self.sleep, self.max_backoff_s, self.max_tokens = sleep, max_backoff_s, max_tokens
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.http = httpx.AsyncClient(base_url=GROQ_BASE_URL, headers=headers, transport=transport)

    @classmethod
    def from_env(cls):
        return cls(os.getenv("LLM_PROVIDER", "groq"), os.getenv("LLM_MODEL", "openai/gpt-oss-120b"),
                   os.getenv("LLM_API_KEY", ""))

    async def aclose(self):
        await self.http.aclose()

    async def chat_json(self, messages, usage, deadline):
        """Return the raw message content. Every request sent is counted in usage.llm_calls."""
        if not self.api_key:
            raise AuthError("LLM_API_KEY is empty")
        payload = {"model": self.model, "messages": messages, "temperature": 0,
                   "max_tokens": self.max_tokens, "response_format": {"type": "json_object"}}
        if "gpt-oss" in self.model:
            payload["reasoning_effort"] = "low"  # reasoning tokens count against the daily token cap
        n429, transient_left = 0, 1
        while True:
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
                log.error("LLM auth failed (HTTP %s): check LLM_API_KEY / LLM_PROVIDER", r.status_code)
                raise AuthError(f"HTTP {r.status_code}")
            if r.status_code == 429:
                wait = _retry_after(r)
                wait = min(self.max_backoff_s, 2.0 ** n429) if wait is None else wait
                n429 += 1
                if time.monotonic() + wait >= deadline:
                    raise RateLimited(f"429 x{n429}, next wait {wait:.1f}s exceeds thread budget")
                log.warning("LLM 429, waiting %.1fs", wait)
                await self.sleep(wait)
                continue
            if r.status_code >= 500 and transient_left:
                transient_left -= 1
                await self.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
                continue
            raise LLMError(f"HTTP {r.status_code}: {r.text[:200]}")
