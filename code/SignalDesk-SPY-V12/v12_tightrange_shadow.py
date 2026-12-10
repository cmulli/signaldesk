"""AFTERNOON TIGHT-RANGE ENTRY SHADOW (2026-12-07, SIG-14 replay; log only).
LOG ONLY: nothing here blocks, delays or changes a live entry, exit, trigger, filter or order, calls the AI, writes engine
state or requests quotes. It only reads the M1 bars the desk already holds in memory and the desk's own 'buy' / 'sell' events,
and appends rows to webull_v12_data/tightrange-shadow-YYYY-MM-DD.jsonl.

Rule (replay Dec 1-7, 0.40% threshold: +$89 Dec 2-7 = Dec 2 $0, Dec 3 +$37, Dec 4 -$20, Dec 7 +$72; Dec 1 +$84):
  From 12:00 ET, if the last 60 completed regular-session M1 bars' range (high - low) is < 0.40% of the last close,
  a NEW entry would need the last completed M1 CLOSE beyond the prior 60 bars' low (PUT) / high (CALL).
Each REAL entry is tagged would_block; at the sell the shadow P/L is $0 if it would have been blocked, else the real P/L.
Rows: tightrange_entry, tightrange_compare (real_pl, shadow_pl, delta_vs_live, plain gross dollars, 1 contract).
Score after the close:  python review_shadows_summary.py [YYYY-MM-DD ...]
Switch: v12_local_rules.SHADOW_TIGHT_RANGE_ENABLED (False = off at the next start).
"""
import datetime as dt, json, os, threading, time

LIVE_REACHABLE = False            # never True: there is no order, AI or decision path in this module
KIND = 'tightrange'
_LOCK = threading.Lock()


def _num(x): return isinstance(x, (int, float)) and not isinstance(x, bool)


def _et():
    from v11_rules import ET
    return ET


def et_day(ts): return dt.datetime.fromtimestamp(ts, _et()).date().isoformat()
def et_text(ts):
    try: return dt.datetime.fromtimestamp(ts, _et()).strftime('%H:%M:%S')
    except Exception: return str(ts)
def et_minute(ts):
    d = dt.datetime.fromtimestamp(ts, _et()); return d.hour * 60 + d.minute


def side_of(symbol):
    try: return {'C': 'CALL', 'P': 'PUT'}[str(symbol)[-9]]
    except (KeyError, IndexError): return None


def config():
    c = {'enabled': True, 'start_min': 720, 'range_pct': 0.40, 'bars': 60}
    try:
        import v12_local_rules as lr
        g = lambda n, d: getattr(lr, n, d)
        c.update(enabled=bool(g('SHADOW_TIGHT_RANGE_ENABLED', True)), start_min=int(g('SHADOW_TIGHT_RANGE_START_MIN', 720)),
                 range_pct=float(g('SHADOW_TIGHT_RANGE_PCT', 0.40)), bars=int(g('SHADOW_TIGHT_RANGE_BARS', 60)))
    except Exception:
        pass
    return c


def evaluate(side, bars, now, cfg=None):
    """Pure. Returns dict with would_block, tight, break_hold, range60_pct ... Never raises."""
    c = cfg or config(); n = c['bars']
    out = {'would_block': False, 'active': False, 'tight': False, 'break_hold': None, 'range60_pct': None, 'range_edge': None,
           'last_close': None, 'bars': 0, 'why': ''}
    try:
        import v12_local_rules as lr
        if side not in ('CALL', 'PUT'):
            out['why'] = 'no side'; return out
        rows = lr._chop_a_session(bars, now)
        out['bars'] = len(rows)
        if et_minute(now) < c['start_min']:
            out['why'] = 'before %02d:%02d ET' % divmod(c['start_min'], 60); return out
        if len(rows) < n + 1:
            out['why'] = 'not enough session bars (%d)' % len(rows); return out
        out['active'] = True
        w = rows[-n:]; px = rows[-1]['close']
        r60 = 100.0 * (max(r['high'] for r in w) - min(r['low'] for r in w)) / px if px else None
        prior = rows[-n - 1:-1]
        sg = 1 if side == 'CALL' else -1
        ext = max(r['high'] for r in prior) if sg > 0 else min(r['low'] for r in prior)
        brk = sg * (px - ext) > 0
        tight = _num(r60) and r60 < c['range_pct'] - 1e-12
        out.update(tight=bool(tight), break_hold=bool(brk), range60_pct=round(r60, 3) if _num(r60) else None,
                   range_edge=round(ext, 3), last_close=round(px, 3), would_block=bool(tight and not brk))
        out['why'] = ('tight afternoon range %.3f%% < %.2f%% and last M1 close %.2f not beyond the %d-bar %s %.2f' %
                      (r60, c['range_pct'], px, n, 'high' if sg > 0 else 'low', ext)) if out['would_block'] else \
                     ('tight afternoon range but break-and-hold' if tight else 'not a tight afternoon range')
    except Exception as exc:
        out['why'] = 'eval error %s' % type(exc).__name__
    return out


def identity():
    c = config()
    return {'tightrange': c['enabled'], 'start_et': '%02d:%02d' % divmod(c['start_min'], 60), 'range_pct': c['range_pct'],
            'bars': c['bars'], 'live_reachable': LIVE_REACHABLE, 'file': 'webull_v12_data/tightrange-shadow-YYYY-MM-DD.jsonl',
            'mode': 'shadow (log only; never blocks or changes a live entry)'}


class TightRangeShadow:
    def __init__(self, root, market=None, engine=None, clock=time.time, data_dir=None):
        self.root, self.market, self.engine, self.clock = root, market, engine, clock
        self.data_dir = data_dir or os.path.join(root, 'webull_v12_data')
        self.open = {}; self.errors = 0
        now = clock()
        if config()['enabled']:
            self.log({'event': 'tightrange_init', 'time': now, 'time_et': et_text(now), 'shadow': KIND, 'identity': identity()})

    def log(self, rec):
        try:
            p = os.path.join(self.data_dir, '%s-shadow-%s.jsonl' % (KIND, et_day(rec.get('time') or self.clock())))
            with _LOCK, open(p, 'a', encoding='utf-8') as f: f.write(json.dumps(rec, default=str) + '\n')
        except Exception:
            pass

    def observe(self, row):
        try:
            if not isinstance(row, dict): return None
            if not config()['enabled']: return None
            ev = row.get('event'); now = row.get('time') or self.clock()
            if ev == 'buy': self._on_buy(row, now)
            elif ev == 'sell': self._on_sell(row, now)
        except Exception:
            self.errors += 1
        return None

    def _on_buy(self, row, now):
        bid_id = row.get('buy_id')
        if not bid_id or bid_id in self.open: return
        side = row.get('side') or side_of(row.get('symbol'))
        bars = (self.market or {}).get('bars') or []
        ev = evaluate(side, bars, row.get('time') or now)
        self.open[bid_id] = ev
        self.log({'event': 'tightrange_entry', 'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'side': side,
                  'contract': row.get('symbol'), 'entry': row.get('entry'),
                  **{k: ev[k] for k in ('would_block', 'active', 'tight', 'break_hold', 'range60_pct', 'range_edge', 'last_close', 'bars', 'why')}})

    def _on_sell(self, row, now):
        bid_id = row.get('buy_id')
        if bid_id not in self.open: return
        ev = self.open.pop(bid_id)
        gross = row.get('gross')
        if not _num(gross) and _num(row.get('exit')) and _num(row.get('entry')):
            gross = round((row['exit'] - row['entry']) * 100 * (row.get('qty') or 1), 2)
        wb = bool(ev.get('would_block'))
        spl = (0.0 if wb else gross) if _num(gross) else None
        self.log({'event': 'tightrange_compare', 'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'side': row.get('side'),
                  'contract': row.get('symbol'), 'would_block': wb, 'real_pl': gross, 'shadow_pl': spl,
                  'delta_vs_live': round(spl - gross, 2) if _num(spl) and _num(gross) else None,
                  'real_reason': str(row.get('reason') or row.get('exit_reason') or ''), 'range60_pct': ev.get('range60_pct'),
                  'why': ev.get('why')})

import sys
from v12_fixed_flags import lock
lock(sys.modules[__name__], {
    'LIVE_REACHABLE': False,
})
