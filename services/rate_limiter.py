"""
services/rate_limiter.py — Token-aware pacer for Groq's free tier.

Use ONLY in eval scripts, never in live server code.
The live UI (Phase 3.5) is single-query and won't come close to these ceilings.

Groq free-tier limits (gpt-oss-20b and gpt-oss-120b, confirmed Sept 2026):
  - Tokens Per Minute (TPM): 8,000
  - Requests Per Minute (RPM): 30
  - Tokens Per Day (TPD): 200,000 (per model alias, not per account)

Strategy:
  - Maintain a rolling 60-second window of (timestamp, tokens) pairs
  - Before each call, estimate the token cost and sleep until there's headroom
  - After each call, record the actual usage from the API response
  - If actual usage is unavailable (provider error), fall back to the estimate
  - Apply a 0.85 safety margin to stay off the published ceiling
"""
from __future__ import annotations

import collections
import logging
import time
from functools import wraps

logger = logging.getLogger(__name__)


class GroqRateLimiter:
    """
    Rolling-window token and request tracker.

    Usage:
        limiter = GroqRateLimiter()
        limiter.wait_if_needed(estimated_tokens=500)
        response = groq_client.chat.completions.create(...)
        actual = response.usage.total_tokens if response.usage else 500
        limiter.record(actual)
    """

    def __init__(
        self,
        tpm_limit: int = 8000,
        rpm_limit: int = 30,
        safety_margin: float = 0.85,
    ):
        self.tpm_limit = int(tpm_limit * safety_margin)   # 6800
        self.rpm_limit = int(rpm_limit * safety_margin)   # 25
        self._token_log: collections.deque = collections.deque()    # (ts, tokens)
        self._request_log: collections.deque = collections.deque()  # ts

    def _prune(self, window: int = 60) -> None:
        """Drop entries older than the rolling window."""
        cutoff = time.monotonic() - window
        while self._token_log and self._token_log[0][0] < cutoff:
            self._token_log.popleft()
        while self._request_log and self._request_log[0] < cutoff:
            self._request_log.popleft()

    def wait_if_needed(self, estimated_tokens: int) -> None:
        """
        Block until there is enough headroom for estimated_tokens.
        Sleeps in 1-second increments to avoid busy-waiting.
        """
        waited = 0
        while True:
            self._prune()
            used_tokens = sum(t for _, t in self._token_log)
            used_requests = len(self._request_log)

            token_ok = (used_tokens + estimated_tokens) <= self.tpm_limit
            request_ok = used_requests < self.rpm_limit

            if token_ok and request_ok:
                return

            reason = []
            if not token_ok:
                reason.append(
                    f"TPM: {used_tokens}/{self.tpm_limit} + {estimated_tokens} est."
                )
            if not request_ok:
                reason.append(f"RPM: {used_requests}/{self.rpm_limit}")

            if waited == 0:
                logger.debug("Rate limiter waiting: %s", " | ".join(reason))

            time.sleep(1.0)
            waited += 1

        if waited > 0:
            logger.debug("Rate limiter released after %ds", waited)

    def record(self, actual_tokens: int) -> None:
        """Record a completed request with actual token count."""
        now = time.monotonic()
        self._token_log.append((now, actual_tokens))
        self._request_log.append(now)

    @property
    def window_usage(self) -> dict:
        """Current rolling-window usage stats (useful for logging/debugging)."""
        self._prune()
        return {
            "tokens_used": sum(t for _, t in self._token_log),
            "tokens_limit": self.tpm_limit,
            "requests_used": len(self._request_log),
            "requests_limit": self.rpm_limit,
        }


# Module-level singleton used by llm.py when running in eval mode.
# Import this directly: from services.rate_limiter import groq_limiter
groq_limiter = GroqRateLimiter()
