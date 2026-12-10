"""ENTRY-QUALITY SHADOWS (2026-12-09 evening; LOG ONLY). Four log-only checks from the Dec 9 post-close review.
LOG ONLY: nothing here blocks, delays or changes a live entry, exit, trigger, filter, order or the 3-second quote rule. It only
READS the desk's own events ('chop_day_break', 'order_intent', 'broker_result', 'buy', 'sell'), the M1 bars and quotes the desk
already holds in memory, and appends rows to webull_v12_data/<kind>-shadow-YYYY-MM-DD.jsonl. No AI call, no quote request,
no engine write, no order path.

1. chopreversal  Chop-filter reversal exemption (leg >= 1.5 SPY pts + last M1 close back through VWAP; needs more shadow days). For every live chop-day block (chop_day_break with block=true) log chopreversal_eval with the
                 reversal features and changed='allow' when the exemption would have let the entry through. Priced later by
                 chop_block_pricing.py (same as the fasttag/daytag 'allowed' rows; join on the row's time = the block event time).
2. qualitybar    (c) After 2 losing exits (the older one within 30 min of the new entry) the next entry needs the last completed M1 close
                 >= 0.20 SPY pt beyond VWAP on the trade side. NOT a cooldown or a cap: it only logs whether the bar would have blocked.
                 qualitybar_entry on each REAL buy, qualitybar_compare at the sell (real_pl, shadow_pl = 0 if would_block, delta_vs_live).
3. reentry       (b1) After a structure-stop or AI-reversal exit, the next same-side entry within 30 min must have SPY clear the PRIOR entry's
                 SPY price (calls above it, puts below it). reentry_entry / reentry_compare, same shape as qualitybar.
4. quoteage      Option quote age at the ACTUAL transmit of every buy place/replace (probe called by the trader's before_send, read-only):
                 quoteage_probe (ages, spy ages, limit, the live 3 s rule's verdict) and quoteage_result (joined by order id: sent / skipped,
                 error text, transmitted_at). Lets us price what a 4 s / 5 s limit would have admitted.
Histories use the REAL trades the desk took (the replay used the filtered sequence), so a would_block here is "this real entry would have
been refused", scored at its real P/L.
Score after the close with review_shadows_summary.py (add the three kinds, see scorecard notes) or by reading the jsonl directly.
Switch: v12_local_rules.SHADOW_ENTRYQ_ENABLED (False = off at the next start).
"""
import datetime as dt, json, os, threading, time

LIVE_REACHABLE = False            # never True: there is no order, AI or decision path in this module
KINDS = ('chopreversal', 'qualitybar', 'reentry', 'quoteage')
_LOCK = threading.Lock()
WINDOW_S = 1800.0                 # 30 min
QB_BAR = 0.20                     # SPY points beyond VWAP on the trade side
CHOP_LEG_PTS = 1.5
CHOP_LOOKBACK_MIN = 60
QUOTE_RULE_S = 3.0                # the live buy rule (v11_entries.buy_quote_reason limit=3); mirrored for the log only


def _num(x): return isinstance(x, (int, float)) and not isinstance(x, bool)


def _et():
    from v11_rules import ET
    return ET


def et_day(ts): return dt.datetime.fromtimestamp(ts, _et()).date().isoformat()
def et_text(ts):
    try: return dt.datetime.fromtimestamp(ts, _et()).strftime('%H:%M:%S')
    except Exception: return str(ts)


def side_of(symbol):
    try: return {'C': 'CALL', 'P': 'PUT'}[str(symbol)[-9]]
    except (KeyError, IndexError): return None


def enabled():
    try:
        import v12_local_rules as lr
        return bool(getattr(lr, 'SHADOW_ENTRYQ_ENABLED', True))
    except Exception:
        return True


def session_rows(bars, now):
    """Completed regular-session M1 rows of today with the desk's session VWAP in r['vw'] (same helper the live chop filter uses)."""
    import v12_local_rules as lr
    return lr._chop_a_session(bars, now)


def spy_mid(spy):
    try:
        if spy and _num(spy.get('bid')) and _num(spy.get('ask')) and spy['bid'] > 0 and spy['ask'] >= spy['bid']:
            return round((spy['bid'] + spy['ask']) / 2.0, 3)
    except Exception:
        pass
    return None


def reversal_eval(side, rows, now, leg_pts=CHOP_LEG_PTS, lookback_min=CHOP_LOOKBACK_MIN):
    """Pure. The exemption replayed in the review (choprev.reversal_features): for a PUT the prior up-leg (lowest low before the highest
    high of the last 60 min) must be >= leg_pts and the last completed M1 close must be back BELOW VWAP; CALL mirrored. Never raises."""
    out = {'would_allow': False, 'leg': None, 'vwap_cross': None, 'pullback_struct': None, 'retrace': None, 'last_close': None,
           'vwap': None, 'bars_since_ext': None, 'bars': len(rows or []), 'why': ''}
    try:
        if side not in ('CALL', 'PUT'):
            out['why'] = 'no side'; return out
        if not rows or len(rows) < 10:
            out['why'] = 'fewer than 10 session bars'; return out
        lb = [b for b in rows if b['ts'] >= now - lookback_min * 60 - 60] or rows[-1:]
        vw = rows[-1].get('vw'); lc = rows[-1]['close']
        if not _num(vw):
            out['why'] = 'no vwap'; return out
        if side == 'PUT':
            ih = max(range(len(lb)), key=lambda i: lb[i]['high'])
            leg = lb[ih]['high'] - min(b['low'] for b in lb[:ih + 1])
            after = lb[ih + 1:]
            lh = (max(b['high'] for b in after) < lb[ih]['high']) if after else False
            vwx = lc < vw; retr = lb[ih]['high'] - lc; ext_i = ih
        else:
            il = min(range(len(lb)), key=lambda i: lb[i]['low'])
            leg = max(b['high'] for b in lb[:il + 1]) - lb[il]['low']
            after = lb[il + 1:]
            lh = (min(b['low'] for b in after) > lb[il]['low']) if after else False
            vwx = lc > vw; retr = lc - lb[il]['low']; ext_i = il
        out.update(leg=round(leg, 2), vwap_cross=bool(vwx), pullback_struct=bool(lh), retrace=round(retr, 2), last_close=round(lc, 3),
                   vwap=round(vw, 3), bars_since_ext=len(lb) - 1 - ext_i, would_allow=bool(leg >= leg_pts - 1e-9 and vwx))
        out['why'] = ('reversal exemption: %.2f pt leg and last M1 close %.2f back through VWAP %.2f' % (leg, lc, vw)) if out['would_allow'] else \
                     ('no exemption: leg %.2f pt (need %.1f), close %s VWAP' % (leg, leg_pts, 'through' if vwx else 'not through'))
    except Exception as exc:
        out['why'] = 'eval error %s' % type(exc).__name__
    return out


def quality_eval(side, hist, rows, now, bar=QB_BAR, window=WINDOW_S):
    """Pure. (c) quality bar. hist = this ET day's closed real trades [{'exit_time','gross',...}] oldest first."""
    out = {'applies': False, 'would_block': False, 'dir_close_vs_vwap': None, 'bar': bar, 'last_close': None, 'vwap': None, 'why': ''}
    try:
        sg = 1 if side == 'CALL' else -1 if side == 'PUT' else 0
        if len(hist) >= 2 and sg:
            a, b = hist[-2], hist[-1]
            out['prior_exits'] = [{'exit_et': et_text(x['exit_time']), 'gross': x['gross'], 'reason': x.get('reason')} for x in (a, b)]
            if _num(a.get('gross')) and _num(b.get('gross')) and a['gross'] < 0 and b['gross'] < 0 and 0 <= now - a['exit_time'] <= window:
                out['applies'] = True
        if rows and _num(rows[-1].get('vw')) and sg:
            lc = rows[-1]['close']; vw = rows[-1]['vw']
            out.update(last_close=round(lc, 3), vwap=round(vw, 3), dir_close_vs_vwap=round(sg * (lc - vw), 3))
        if out['applies']:
            if out['dir_close_vs_vwap'] is None:
                out['why'] = '2 losing exits in 30 min; VWAP/bars unavailable (fails open)'
            else:
                out['would_block'] = bool(out['dir_close_vs_vwap'] < bar - 1e-9)
                out['why'] = '2 losing exits in 30 min; last M1 close %.2f vs VWAP %.2f = %+.2f on the trade side (bar %+.2f)' % (
                    out['last_close'], out['vwap'], out['dir_close_vs_vwap'], bar)
        else:
            out['why'] = 'not 2 losing exits within 30 min'
    except Exception as exc:
        out['why'] = 'eval error %s' % type(exc).__name__
    return out


def reentry_eval(side, hist, spy_now, now, window=WINDOW_S):
    """Pure. (b1) after a structure-stop / AI-reversal exit the next same-side entry within 30 min must clear the prior entry's SPY price."""
    out = {'applies': False, 'would_block': False, 'cleared': None, 'ref_spy': None, 'spy': spy_now, 'why': ''}
    try:
        sg = 1 if side == 'CALL' else -1 if side == 'PUT' else 0
        if not hist or not sg:
            out['why'] = 'no prior trade today'; return out
        p = hist[-1]; r = str(p.get('reason') or '')
        kind = 'structure stop' if 'structure stop' in r else ('AI reversal exit' if r.startswith('AI exit') else None)
        out.update(prior_side=p.get('side'), prior_exit_et=et_text(p['exit_time']), prior_reason=kind or r[:40])
        if not kind or p.get('side') != side or not 0 <= now - p['exit_time'] <= window:
            out['why'] = 'prior exit not a same-side structure-stop/AI-reversal within 30 min'; return out
        out['applies'] = True; ref = p.get('entry_spy'); out['ref_spy'] = ref
        if not (_num(ref) and _num(spy_now)):
            out['why'] = 'prior entry SPY or current SPY unavailable (fails open)'; return out
        out['cleared'] = bool(sg * (spy_now - ref) > 0); out['would_block'] = not out['cleared']
        out['why'] = 'SPY %.2f %s prior entry SPY %.2f (%s side)' % (spy_now, 'cleared' if out['cleared'] else 'did not clear', ref, side)
    except Exception as exc:
        out['why'] = 'eval error %s' % type(exc).__name__
    return out


def identity():
    return {'entryq': enabled(), 'kinds': list(KINDS), 'chop_leg_pts': CHOP_LEG_PTS, 'quality_bar_pts': QB_BAR, 'window_s': WINDOW_S,
            'live_reachable': LIVE_REACHABLE, 'files': ['webull_v12_data/%s-shadow-YYYY-MM-DD.jsonl' % k for k in KINDS],
            'mode': 'shadow (log only; never blocks, delays or changes an entry, exit or order)'}


class EntryQShadow:
    def __init__(self, root, market=None, engine=None, clock=time.time, data_dir=None):
        self.root, self.market, self.engine, self.clock = root, market, engine, clock
        self.data_dir = data_dir or os.path.join(root, 'webull_v12_data')
        self.open = {}; self.hist = []; self.hist_day = None; self.intents = {}; self.pending_rows = []; self.errors = 0
        if enabled():
            now = clock()
            self.log('qualitybar', {'event': 'entryq_init', 'time': now, 'time_et': et_text(now), 'identity': identity()})

    def log(self, kind, rec):
        try:
            p = os.path.join(self.data_dir, '%s-shadow-%s.jsonl' % (kind, et_day(rec.get('time') or self.clock())))
            with _LOCK, open(p, 'a', encoding='utf-8') as f: f.write(json.dumps(rec, default=str) + '\n')
        except Exception:
            pass

    # ---- trader tap: called synchronously from record_event; must stay cheap and must never raise
    def observe(self, row):
        try:
            if not isinstance(row, dict) or not enabled(): return None
            self.flush()
            ev = row.get('event'); now = row.get('time') or self.clock()
            if ev == 'chop_day_break': self._on_chop(row, now)
            elif ev == 'order_intent': self._on_intent(row, now)
            elif ev == 'broker_result': self._on_result(row, now)
            elif ev == 'buy': self._on_buy(row, now)
            elif ev == 'sell': self._on_sell(row, now)
        except Exception:
            self.errors += 1
        return None

    # ---- before_send probe: pure reads + a list append (no file I/O in the order thread); rows are written by the next observe()
    def probe_transmit(self, command, now, market=None):
        try:
            if not enabled() or not isinstance(command, dict): return None
            if command.get('kind') != 'buy' or command.get('op') not in ('place', 'replace'): return None
            mk = market if market is not None else self.market or {}
            it = self.intents.get(command.get('id')) or {}
            sym = it.get('symbol'); q = (mk.get('options') or {}).get(sym) or {}; sp = mk.get('spy') or {}
            age = lambda t: round(now - t, 3) if _num(t) else None
            ts_age, rc_age = age(q.get('ts')), age(q.get('received'))
            rule_ok = bool(q and _num(q.get('bid')) and _num(q.get('ask')) and 0 < q['bid'] <= q['ask'] and ts_age is not None and rc_age is not None
                           and -1 <= ts_age <= QUOTE_RULE_S and 0 <= rc_age <= QUOTE_RULE_S)
            self.pending_rows.append({'event': 'quoteage_probe', 'time': now, 'time_et': et_text(now), 'id': command.get('id'), 'op': command.get('op'),
                'symbol': sym, 'limit': it.get('limit'), 'option_ts_age': ts_age, 'option_received_age': rc_age,
                'option_bid': q.get('bid'), 'option_ask': q.get('ask'), 'option_delay': q.get('delay'),
                'spy_ts_age': age(sp.get('ts')), 'spy_received_age': age(sp.get('received')),
                'intent_to_transmit_s': round(now - it['time'], 3) if _num(it.get('time')) else None,
                'passes_3s_rule': rule_ok,
                'age_bucket': None if ts_age is None else ('<=3' if ts_age <= 3 else '3-4' if ts_age <= 4 else '4-5' if ts_age <= 5 else '>5')})
        except Exception:
            self.errors += 1
        return None

    def flush(self):
        try:
            rows, self.pending_rows = self.pending_rows, []
            for r in rows: self.log('quoteage', r)
        except Exception:
            self.errors += 1

    def _day_reset(self, now):
        d = et_day(now)
        if self.hist_day != d: self.hist_day = d; self.hist = []; self.open = {}

    def _on_chop(self, row, now):
        if row.get('block') is not True: return
        side = row.get('side') or side_of(row.get('symbol'))
        rows = session_rows((self.market or {}).get('bars'), now)
        ev = reversal_eval(side, rows, now)
        q = ((self.market or {}).get('options') or {}).get(row.get('symbol')) or {}
        self.log('chopreversal', {'event': 'chopreversal_eval', 'time': now, 'time_et': et_text(now), 'side': side, 'symbol': row.get('symbol'),
                'snapshot_id': row.get('snapshot_id'), 'live_block': True, 'live_day_type': row.get('day_type'), 'stop_spy': row.get('stop_spy'),
                'changed': 'allow' if ev['would_allow'] else None, 'shadow_allow': ev['would_allow'], 'leg': ev['leg'], 'vwap_cross': ev['vwap_cross'],
                'pullback_struct': ev['pullback_struct'], 'retrace': ev['retrace'], 'last_close': ev['last_close'], 'vwap': ev['vwap'],
                'bars_since_ext': ev['bars_since_ext'], 'bars': ev['bars'], 'option_bid': q.get('bid'), 'option_ask': q.get('ask'),
                'live_why': row.get('why'), 'why': ev['why']})

    def _on_intent(self, row, now):
        if row.get('kind') == 'buy' and row.get('id'):
            self.intents[row['id']] = {'symbol': row.get('symbol'), 'limit': row.get('limit'), 'time': now}
            if len(self.intents) > 200: self.intents.pop(next(iter(self.intents)))

    def _on_result(self, row, now):
        i = row.get('id'); it = self.intents.get(i)
        if it is not None and row.get('op') in ('place', 'replace'):   # buy placements/amendments only (not detail/cancel/sell)
            self.log('quoteage', {'event': 'quoteage_result', 'time': now, 'time_et': et_text(now), 'id': i, 'op': row.get('op'), 'symbol': it.get('symbol'),
                    'limit': it.get('limit'), 'sent': row.get('transmitted_at') is not None and bool(row.get('ok')), 'skipped': bool(row.get('skipped')),
                    'transmitted_at': row.get('transmitted_at'), 'error': row.get('error')})

    def _on_buy(self, row, now):
        self._day_reset(now)
        bid_id = row.get('buy_id')
        if not bid_id or bid_id in self.open: return
        side = row.get('side') or side_of(row.get('symbol'))
        mk = self.market or {}
        rows = session_rows(mk.get('bars'), now); spy = spy_mid(mk.get('spy'))
        qb = quality_eval(side, self.hist, rows, now)
        re_ = reentry_eval(side, self.hist, spy, now)
        self.open[bid_id] = {'qb': qb, 're': re_, 'entry_spy': spy, 'side': side, 'time': now, 'symbol': row.get('symbol')}
        base = {'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'side': side, 'contract': row.get('symbol'), 'entry': row.get('entry'), 'spy': spy}
        self.log('qualitybar', {'event': 'qualitybar_entry', **base, **qb})
        self.log('reentry', {'event': 'reentry_entry', **base, **re_})

    def _on_sell(self, row, now):
        self._day_reset(now)
        bid_id = row.get('buy_id'); o = self.open.pop(bid_id, None)
        gross = row.get('gross')
        if not _num(gross) and _num(row.get('exit')) and _num(row.get('entry')):
            gross = round((row['exit'] - row['entry']) * 100 * (row.get('qty') or 1), 2)
        if o is not None:
            for kind, ev in (('qualitybar', o['qb']), ('reentry', o['re'])):
                wb = bool(ev.get('would_block')); spl = (0.0 if wb else gross) if _num(gross) else None
                self.log(kind, {'event': kind + '_compare', 'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'side': o['side'], 'contract': o['symbol'],
                        'applies': ev.get('applies'), 'would_block': wb, 'real_pl': gross, 'shadow_pl': spl,
                        'delta_vs_live': round(spl - gross, 2) if _num(spl) and _num(gross) else None, 'entry_et': et_text(o['time']),
                        'real_reason': str(row.get('reason') or ''), 'why': ev.get('why')})
        xt = row.get('exit_time') if _num(row.get('exit_time')) else now
        self.hist.append({'exit_time': xt, 'gross': gross, 'reason': row.get('reason'), 'side': row.get('side') or (o or {}).get('side') or side_of(row.get('symbol')),
                          'entry_spy': (o or {}).get('entry_spy')})
        self.hist = self.hist[-20:]

import sys
from v12_fixed_flags import lock
lock(sys.modules[__name__], {
    'LIVE_REACHABLE': False,
})
