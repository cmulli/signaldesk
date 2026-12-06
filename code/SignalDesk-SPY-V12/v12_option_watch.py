"""V12.6 option quote planner (2026-11-21, owner: "check 10 strikes out both ways").

Why: on Nov 20 the desk only priced the 4 strikes nearest SPY per (expiry, type). On the fast open every
one of them cost more than the $3.00 entry ceiling, so 12 AI-approved entries found no contract.
Now the desk also prices WIDE_STRIKES (10) 0DTE strikes below and above SPY for calls AND puts,
and keeps the nearest strikes whose ask is inside the entry band fresh on every poll, so the
unchanged $0.50-$3.00 / spread / freshness check can pick the nearest qualifying contract.

Webull snapshot requests take at most 20 symbols and the desk allows ~29 requests/min (2.08 s
apart). Every request is planned here as batches of <= BATCH symbols, so nothing is cut off.
  * fast slot (3 of every FAR_EVERY slots): held/pending + the 4 nearest strikes per
    (expiry, type) as before (0DTE and next-day) + up to FRONTIER_PER_TYPE nearest 0DTE strikes per
    type whose last known ask is in FRONTIER_ASK + watched symbols if room. If the required set
    ever exceeds 20 it is split into more requests (the request budget spaces them).
  * wide slot (1 of every FAR_EVERY slots): held/pending + frontier + the next chunk of the
    10-strikes-each-way 0DTE set, rotating, so the whole wide set is re-priced about every 25 s.
WIDE_ENABLED = False restores the old 4-nearest behaviour exactly.
"""
WIDE_ENABLED = True
WIDE_STRIKES = 10
NEAR_PER_GROUP = 4
FRONTIER_PER_TYPE = 2
FRONTIER_ASK = (0.50, 3.30)      # a little above the $3.00 ceiling so strikes drifting under it stay fresh
FRONTIER_MAX_AGE = 60.0
FAR_EVERY = 4
BATCH = 20

def _strike(c):
    try: return float(c.get('strike_price'))
    except (TypeError, ValueError): return None

def _uniq(seq):
    out = []
    for s in seq:
        if s and s not in out: out.append(s)
    return out

def near_symbols(contracts, spot, per_group=NEAR_PER_GROUP):
    """Old behaviour: the per_group strikes nearest spot for every (expiration, type)."""
    groups = {}
    for c in contracts:
        if _strike(c) is None: continue
        groups.setdefault((c['expiration_date'], c['option_type']), []).append(c)
    out = []
    for g in groups.values():
        out += [c['symbol'] for c in sorted(g, key=lambda x: abs(_strike(x) - spot))[:per_group]]
    return out

def wide_symbols(contracts, spot, day, n=WIDE_STRIKES):
    """0DTE: n strikes below and n at/above spot, calls and puts (nearest first)."""
    out = []
    for side in ('CALL', 'PUT'):
        g = [c for c in contracts if c.get('expiration_date') == day and c.get('option_type') == side and _strike(c) is not None]
        below = sorted((c for c in g if _strike(c) < spot), key=lambda c: -_strike(c))[:n]
        above = sorted((c for c in g if _strike(c) >= spot), key=lambda c: _strike(c))[:n]
        out += [c['symbol'] for c in sorted(below + above, key=lambda c: abs(_strike(c) - spot))]
    return out

def frontier_symbols(contracts, spot, day, options, now, exclude=()):
    """Per 0DTE type: nearest-to-spot strikes (within the wide set) whose last ask is in FRONTIER_ASK."""
    wide = set(wide_symbols(contracts, spot, day)); out = []
    for side in ('CALL', 'PUT'):
        g = [c for c in contracts if c.get('symbol') in wide and c.get('option_type') == side]
        picked = 0
        for c in sorted(g, key=lambda c: abs(_strike(c) - spot)):
            q = (options or {}).get(c['symbol']) or {}
            ask = q.get('ask'); t = q.get('received') or q.get('ts') or 0
            if isinstance(ask, (int, float)) and FRONTIER_ASK[0] <= ask <= FRONTIER_ASK[1] and now - t <= FRONTIER_MAX_AGE:
                if c['symbol'] not in exclude: out.append(c['symbol'])
                picked += 1
                if picked >= FRONTIER_PER_TYPE: break
    return out

def batches(symbols, size=BATCH):
    s = _uniq(symbols)
    return [s[i:i + size] for i in range(0, len(s), size)]

class Planner:
    def __init__(self):
        self.slot = 0; self.cursor = 0
    def plan(self, contracts, spot, day, required, watched, options, now):
        """Returns (kind, [batch, ...]); every batch <= BATCH symbols, required symbols never dropped."""
        required = _uniq(required); contracts = list(contracts or [])
        near = near_symbols(contracts, spot)
        if not WIDE_ENABLED:
            syms = _uniq(required + near)
            syms += [s for s in watched if s not in syms and len(syms) < BATCH]
            return 'near', batches(syms)
        self.slot += 1
        front = frontier_symbols(contracts, spot, day, options, now, exclude=set(required + near))
        wide = [s for s in wide_symbols(contracts, spot, day) if s not in required and s not in front]
        if wide and self.slot % FAR_EVERY == 0:
            base = _uniq(required + front)
            size = BATCH - len(base) if len(base) < BATCH else BATCH - len(base) % BATCH or BATCH
            if self.cursor >= len(wide): self.cursor = 0
            chunk = wide[self.cursor:self.cursor + size]; self.cursor += len(chunk)
            return 'wide', batches(base + chunk)
        syms = _uniq(required + near + front)
        room = (-len(syms)) % BATCH if syms else BATCH
        syms += [s for s in _uniq(watched) if s not in syms][:room]
        return 'fast', batches(syms)

import sys
from v12_fixed_flags import lock
lock(sys.modules[__name__], {
    'WIDE_ENABLED': True,
})
