"""Local scheduling only; no broker calls or signal changes.

Sandbox quotas verified 2026-10-28:
https://developer.webull.com/apis/docs/rate-limits/
30 requests / 60 seconds per trading endpoint and option-snapshot endpoint.
"""
from collections import defaultdict, deque

OPTION_POLL_SECONDS = 2.01  # start-to-start, not response-plus-sleep
BAR_POLL_SECONDS = 2.01


class RequestBudget:
    """Single worker owns this rolling window; skipped commands cost nothing."""
    def __init__(self, limit=30, window=60.1):
        self.limit, self.window = limit, window
        self.sent = defaultdict(deque)
        self.blocked_until = {}

    def delay(self, endpoint, now):
        history = self.sent[endpoint]
        while history and now-history[0] >= self.window:
            history.popleft()
        quota = max(0, history[0]+self.window-now) if len(history)>=self.limit else 0
        return max(quota, self.blocked_until.get(endpoint, 0)-now, 0)

    def record(self, endpoint, now):
        self.sent[endpoint].append(now)

    def backoff(self, endpoint, now):
        self.blocked_until[endpoint] = now+self.window


def poll_delay(started, finished, interval):
    return max(0, interval-(finished-started))
