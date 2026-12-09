"""Client for the dealership mock tools. Retries 503s and timeouts within a deadline.

create_ticket is only ever retried with the same Idempotency-Key, so a failure after
commit replays the stored ticket instead of creating a duplicate.
"""
import asyncio
import time

import httpx

RETRY_STATUSES = {502, 503, 504}


class ToolsClient:
    def __init__(self, base_url, transport=None, attempts=6, backoff_s=0.3, timeout_s=10.0):
        self.http = httpx.AsyncClient(base_url=base_url, transport=transport)
        self.attempts, self.backoff_s, self.timeout_s = attempts, backoff_s, timeout_s
        self.calls = []  # (method, path) of every attempt, for logs and tests

    async def aclose(self):
        await self.http.aclose()

    async def _request(self, method, path, deadline, **kw):
        """Final non-retryable response, or None when every attempt failed or the deadline passed."""
        for i in range(self.attempts):
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            self.calls.append((method, path))
            try:
                r = await self.http.request(method, path, timeout=min(self.timeout_s, left), **kw)
                if r.status_code not in RETRY_STATUSES:
                    return r
            except httpx.TransportError:  # a timed-out create may have committed: retry with the same key
                pass
            await asyncio.sleep(max(0.0, min(self.backoff_s * 2 ** i, deadline - time.monotonic())))
        return None

    async def lookup(self, deadline, **params):
        """customer_lookup by phone / reg_number (dict or None) or name ({"matches": [...]} or None)."""
        r = await self._request("GET", "/customer_lookup", deadline, params=params)
        return r.json() if r is not None and r.status_code == 200 else None

    async def day_slots(self, day, deadline):
        """Read-only slot_availability for one day: {window: slot}, "closed_sunday" or "out_of_range" (404),
        or None when the check failed. Never books anything."""
        r = await self._request("GET", "/slot_availability", deadline, params={"date": day})
        try:
            if r is not None and r.status_code == 200:
                return {s["window"]: s for s in r.json()}
            if r is not None and r.status_code == 404:
                return "closed_sunday" if r.json().get("reason") == "closed_sunday" else "out_of_range"
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        return None

    async def create_ticket(self, body, key, deadline):
        """Returns (result, ticket): result is ok | full | unknown_slot | failed; ticket only when ok."""
        r = await self._request("POST", "/create_ticket", deadline, json=body,
                                headers={"Idempotency-Key": key})
        if r is None:
            return "failed", None
        if r.status_code == 200:
            return "ok", r.json()
        if r.status_code == 409:
            return "full", None
        if r.status_code == 404:
            return "unknown_slot", None
        return "failed", None
