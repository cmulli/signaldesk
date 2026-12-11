"""READ-ONLY replay of proposed gate changes for trend days (2026-11-25). Nothing here is live.

Variants vs the live gate-v1 (v12_local_ai.gate_v1):
  A  stretch filter measured from a short-term EMA (M1/M5 EMA9/EMA21, k M1-ATR) instead of VWAP
  B  200-period MA context (M1 or M5 SMA200): filter = block PUT above a rising MA / CALL below a
     falling MA; cont = filter + trend-aligned entries skip the VWAP stretch block but keep a
     3-ATR-from-M1-EMA21 blow-off guard
  X  combinations of the best A with B/C (one MA timeframe per combo)
  C  200-MA cross as a new setup TRIGGER (cross held n closes, n=1..3): CALL on cross up, PUT on
     cross down. Still has to pass the rest of gate-v1 AND local-AI agreement (conf >= 60).
Gate inputs mirror the live packet: only the last 90 completed M1 bars (today + prior day if early);
the 200-MA comes from the full multi-day M1 series (the patch adds it to the 500-bar feature series).
For every real trade: would the variant still pass at its decision time (else "blocked")?
For every minute 09:35-15:00 with no real or simulated position: variant passes where the live
gate did not -> ask the local model (same prompt as the desk; --no-ai = assume agree) -> simulate
the trade on recorded option quotes with host exits (structure stop, trail 20/15, lock 40/50,
-50% e-stop, 15:45 flat). AI exits are not simulated.
"""
import argparse, json, math, os, sys, time
import replay_common_20261125 as R
sys.path.insert(0, os.environ.get('SD_CODE') or R.HERE)
import v12_local_ai as LA

ENTRY_END = '15:00'


def window(chain, done, n=90):
    """(today, warm) exactly as the live desk sees them: the packet M1 frame holds only the last 90
    completed M1 bars (v11_ai_features: decorated[-90:]), split into today / prior day."""
    k = min(len(done), n)
    return done[len(done) - k:], (chain[-(n - k):] if k < n else [])


def sma(vals, n):
    out = [None] * len(vals); s = 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n: s -= vals[i - n]
        if i >= n - 1: out[i] = s / n
    return out


class DayCtx:
    def __init__(self, D, chain):
        self.D = D; self.bars = D['bars']
        self.chain = chain                      # prior-days bars (oldest first)
        allb = chain + self.bars
        self.n0 = len(chain)
        c1 = [b['close'] for b in allb]
        self.ma1 = sma(c1, 200)
        m5 = LA.agg(allb, 300); self.m5 = m5
        self.ma5 = sma([b['close'] for b in m5], 200)
        self.m5_ts = [b['ts'] for b in m5]

    def ma(self, tf, i):
        """MA value, slope sign (vs 10 periods ago) and series of (close, ma) for the last closes at bar i (today index)."""
        if tf == 'M1':
            j = self.n0 + i; m = self.ma1[j]; prev = self.ma1[j - 10] if j >= 10 else None
            hist = [(self.chain + self.bars)[k]['close'] if k < self.n0 else self.bars[k - self.n0]['close'] for k in range(max(0, j - 4), j + 1)]
            mh = [self.ma1[k] for k in range(max(0, j - 4), j + 1)]
            return m, (None if m is None or prev is None else m - prev), list(zip(hist, mh))
        # M5: only fully completed 5-minute buckets
        t_end = self.bars[i]['ts'] + 60
        k = max([x for x in range(len(self.m5_ts)) if self.m5_ts[x] + 300 <= t_end] or [-1])
        if k < 0: return None, None, []
        m = self.ma5[k]; prev = self.ma5[k - 10] if k >= 10 else None
        return m, (None if m is None or prev is None else m - prev), [(self.m5[x]['close'], self.ma5[x]) for x in range(max(0, k - 4), k + 1)]


def cross_trigger(series, n):
    """'up'/'down' if price crossed the MA exactly n closes ago and has held since."""
    s = [(c, m) for c, m in series if m is not None]
    if len(s) < n + 1: return None
    last = s[-(n + 1):]
    before, held = last[0], last[1:]
    if before[0] <= before[1] and all(c > m for c, m in held): return 'up'
    if before[0] >= before[1] and all(c < m for c, m in held): return 'down'
    return None


def ema_last(vals, n):
    e = LA.ema(vals, n); return e[-1] if e else None


def gate(V, X, i, today, warm, price):
    """Variant gate. Returns (side|None, why). V=None -> live gate_v1."""
    if V is None:
        side, info = LA.gate_v1(today, warm, price); return side, info.get('why', '')
    if len(today) < 5: return None, 'warming up'
    sig = LA.signals(today, warm + today, price)
    up = any(k in sig for k in LA.UP); dn = any(k in sig for k in LA.DN)
    ma_tf = V.get('ma_tf', 'M1')
    m, slope, series = X.ma(ma_tf, i) if (V.get('ma') or V.get('cross')) else (None, None, [])
    if V.get('cross'):
        ct = cross_trigger(series, V['cross'])
        if ct == 'up': up = True
        if ct == 'down': dn = True
    if up == dn: return None, 'no/conflicting trigger'
    side = 'CALL' if up else 'PUT'
    a1 = LA.atr(warm + today)[-1] or 0.4
    aligned = m is not None and slope is not None and ((side == 'CALL' and price > m and slope > 0) or (side == 'PUT' and price < m and slope < 0))
    if V.get('stretch'):
        tf, n, k = V['stretch']
        if tf == 'M1': e = ema_last([b['close'] for b in warm + today], n)
        else: e = ema_last([b['close'] for b in LA.agg(warm + today, 300)], n)
        if e is not None and abs(price - e) / a1 >= k: return None, 'stretched %.1f ATR from %s EMA%d' % ((price - e) / a1, tf, n)
    elif V.get('ma') == 'cont' and aligned:
        e = ema_last([b['close'] for b in warm + today], 21)
        if e is not None and abs(price - e) / a1 >= 3: return None, 'blow-off >3 ATR from M1 EMA21'
    elif 'STRETCHED' in sig:
        return None, 'stretched >4 ATR from VWAP'
    if (side == 'PUT' and 'oversold' in sig) or (side == 'CALL' and 'overbought' in sig): return None, 'RSI extreme'
    ac = LA.anti_chase(today, warm, price, side, [price])
    if ac.get('block'): return None, 'anti-chase'
    m5, m15 = LA.tf_biases(today, warm)
    if LA.still_extended_veto(side, price, today[-1].get('vwap'), m5, m15): return None, 'still-extended veto'
    if V.get('ma') in ('filter', 'cont') and m is not None and slope is not None:
        if side == 'PUT' and price > m and slope > 0: return None, 'PUT above rising %s MA200' % ma_tf
        if side == 'CALL' and price < m and slope < 0: return None, 'CALL below falling %s MA200' % ma_tf
    return side, 'pass'


def added_veto(V, X, i, today, warm, price, side):
    """Only the blocking conditions a variant ADDS on top of the live gate (used for real trades,
    whose live trigger state cannot be rebuilt exactly from 1-minute bars). '' = not blocked."""
    a1 = LA.atr(warm + today)[-1] or 0.4
    m, slope, _ = X.ma(V.get('ma_tf', 'M1'), i) if V.get('ma') else (None, None, [])
    aligned = m is not None and slope is not None and ((side == 'CALL' and price > m and slope > 0) or (side == 'PUT' and price < m and slope < 0))
    if V.get('stretch'):
        tf, n, k = V['stretch']
        closes = [b['close'] for b in (warm + today if tf == 'M1' else LA.agg(warm + today, 300))]
        e = ema_last(closes, n)
        if e is not None and abs(price - e) / a1 >= k: return 'stretched %.1f ATR from %s EMA%d' % ((price - e) / a1, tf, n)
    if V.get('ma') == 'cont' and aligned:
        e = ema_last([b['close'] for b in warm + today], 21)
        if e is not None and abs(price - e) / a1 >= 3: return 'blow-off >3 ATR from M1 EMA21'
    if V.get('ma') in ('filter', 'cont') and m is not None and slope is not None:
        if side == 'PUT' and price > m and slope > 0: return 'PUT above rising MA200'
        if side == 'CALL' and price < m and slope < 0: return 'CALL below falling MA200'
    return ''


def variants():
    out = {}
    for tf, ks in (('M1', (2, 3, 4)), ('M5', (3, 4, 6))):
        for n in (9, 21):
            for k in ks:
                out['A_%s_EMA%d_%gATR' % (tf, n, k)] = {'stretch': (tf, n, k)}
    for tf in ('M1', 'M5'):
        out['B_filter_%s' % tf] = {'ma': 'filter', 'ma_tf': tf}
        out['B_cont_%s' % tf] = {'ma': 'cont', 'ma_tf': tf}
        for n in (1, 2, 3):
            out['C_cross%d_%s' % (n, tf)] = {'cross': n, 'ma_tf': tf}
    # combined: best A (M5 EMA21 3 ATR) with the best B / C of each MA timeframe
    out['X_A+C3_M1'] = {'stretch': ('M5', 21, 3), 'cross': 3, 'ma_tf': 'M1'}
    out['X_A+Bfilter_M5'] = {'stretch': ('M5', 21, 3), 'ma': 'filter', 'ma_tf': 'M5'}
    out['X_A+Bfilter_M5+C2_M5'] = {'stretch': ('M5', 21, 3), 'ma': 'filter', 'cross': 2, 'ma_tf': 'M5'}
    out['X_Bcont_M5+C2_M5'] = {'ma': 'cont', 'cross': 2, 'ma_tf': 'M5'}
    return out


def pick(D, side, mid, t):
    yymmdd = D['day'][2:4] + D['day'][5:7] + D['day'][8:10]; best = None
    for sym in D['quotes']:
        if sym[3:9] != yymmdd or sym[9] != side[0]: continue
        q = R.quote_at(D, sym, t)
        if not q or q[2] <= 0: continue
        key = (abs(int(sym[-8:]) / 1000 - mid), q[2])
        if best is None or key < best[0]: best = (key, sym, q)
    return best


def structure_stop(today, warm, side, mid):
    a1 = LA.atr(warm + today)[-1] or 0.4; cands = []
    for b in today[-20:]:
        lvl = (b['low'] - .05) if side == 'CALL' else (b['high'] + .05)
        dist = (mid - .08 - lvl) if side == 'CALL' else (lvl - (mid + .08))
        if 0.02 < dist <= 3 * a1: cands.append((dist < 0.5 * a1, dist, lvl))
    if not cands: return None
    cands.sort(); return cands[0][2]


def simulate(D, sym, side, t0, entry, stop):
    """Host exits on recorded quotes. Returns (exit_price, exit_time, reason)."""
    qs = [q for q in D['quotes'].get(sym, []) if q[0] > t0]
    peak = entry; lock = trail = False
    close_t = R.dt.datetime.fromtimestamp(t0, R.ET).replace(hour=15, minute=45, second=0).timestamp()
    for t, bid, ask in qs:
        spy = R.spy_at(D, t)
        if t >= close_t: return bid, t, 'session 15:45'
        if stop is not None and spy is not None and ((side == 'CALL' and spy <= stop) or (side == 'PUT' and spy >= stop)):
            return bid, t, 'structure stop'
        if bid <= entry * 0.5: return bid, t, 'e-stop -50%'
        peak = max(peak, bid)
        if peak >= entry * 1.2 and bid <= peak * 0.85: return bid, t, 'trail 20/15'
        if peak >= entry * 1.4 and bid <= peak - 0.5 * (peak - entry): return bid, t, 'lock 40/50'
    if qs: return qs[-1][1], qs[-1][0], 'last quote'
    return None, None, 'no quotes'


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--no-ai', action='store_true'); ap.add_argument('--out', default=None)
    ap.add_argument('--days', default=''); a = ap.parse_args()
    out_path = a.out or os.path.join(R.HERE, 'replay-results', 'trend-200ma-replay-20261125.json')
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    cache_path = os.path.splitext(out_path)[0] + '-ai-cache.json'
    cache = json.load(open(cache_path)) if os.path.exists(cache_path) and not a.no_ai else {}
    V = variants(); chain = []; res = {'note': __doc__.strip(), 'ai': 'assumed agree (no-ai)' if a.no_ai else 'live local model ' + LA.MODEL,
                                       'days': {}, 'exit_sim_check': [], 'variants': {}}
    ai_calls = 0
    for day in R.days():
        D = R.load_day(day)
        if not D['bars']: continue
        if a.days and day not in a.days.split(','):
            chain += D['bars']; continue
        X = DayCtx(D, chain[-2000:]); bars = D['bars']
        actual = D['trades']
        def actual_open(t): return any(tr['in'] - 30 <= t <= (tr['out'] or tr['in']) + 60 for tr in actual)
        # exit-sim fidelity on real trades
        for tr in actual:
            done = R.completed(D, tr['decided']); mid = R.spy_at(D, tr['decided'])
            if not done or mid is None: continue
            today, warm = window(chain, done)
            st = structure_stop(today, warm, tr['side'], mid)
            px, tx, why = simulate(D, tr['symbol'], tr['side'], tr['in'], tr['entry'], tr['stop_spy'] or st)
            res['exit_sim_check'].append({'day': day, 'time': R.et(tr['in']), 'actual': tr['gross'], 'sim': round((px - tr['entry']) * 100) if px is not None else None, 'sim_exit': why, 'actual_exit': (tr['reason'] or '')[:40]})
        dayres = {'blocked': {}, 'added': {}, 'baseline_repro': 0, 'actual_trades': len(actual)}
        # blocked real trades
        for tr in actual:
            t = tr['decided']; done = R.completed(D, t); price = R.spy_at(D, t)
            if len(done) < 5 or price is None: continue
            i = len(done) - 1; today, warm = window(chain, done)
            base, _ = gate(None, X, i, today, warm, price)
            dayres['baseline_repro'] += int(base == tr['side'])
            for name, v in V.items():
                why = added_veto(v, X, i, today, warm, price, tr['side'])
                if why:
                    dayres['blocked'].setdefault(name, []).append({'time': R.et(tr['in']), 'side': tr['side'], 'pl': tr['gross'], 'why': why})
        # added trades, minute by minute
        sim_until = {name: 0 for name in V}
        for i in range(4, len(bars) - 1):
            t = bars[i]['ts'] + 62
            if not ('09:35' <= R.et(t) < ENTRY_END): continue
            if actual_open(t): continue
            today, warm = window(chain, bars[:i + 1]); price = R.spy_at(D, t) or bars[i]['close']
            base, _ = gate(None, X, i, today, warm, price)
            for name, v in V.items():
                if t < sim_until[name]: continue
                s, why = gate(v, X, i, today, warm, price)
                if not s or s == base: continue
                key = '%s %s %s' % (day, R.et(t, '%H:%M'), s)
                if key not in cache:
                    if a.no_ai: cache[key] = {'action': 'ENTER_' + s, 'confidence': 99, 'assumed': True}
                    else:
                        try:
                            call, ok, lat, *_ = LA.ask_model(LA.MODEL, LA.build_prompt(today, warm, t, price, price - .01, price + .01, None, None), timeout=90)
                            cache[key] = {'action': call.get('action'), 'confidence': call.get('confidence'), 'reason': str(call.get('reason', ''))[:120], 'ok': ok}
                        except Exception as ex:
                            cache[key] = {'action': 'ERROR', 'error': type(ex).__name__}
                        ai_calls += 1
                ai = cache[key]
                agree = ai.get('action') == 'ENTER_' + s and isinstance(ai.get('confidence'), (int, float)) and ai['confidence'] >= LA.MIN_CONF
                rec = {'time': R.et(t), 'side': s, 'spy': round(price, 2), 'ai': ai.get('action'), 'conf': ai.get('confidence'), 'agree': agree}
                if agree:
                    pk = pick(D, s, price, t); st = structure_stop(today, warm, s, price)
                    if not pk or st is None:
                        rec['note'] = 'no contract quote' if not pk else 'no structure level'
                    else:
                        sym, q = pk[1], pk[2]; px, tx, why = simulate(D, sym, s, t, q[2], st)
                        rec.update(symbol=sym, entry=q[2], exit=px, exit_time=R.et(tx) if tx else None, exit_reason=why,
                                   est_pl=round((px - q[2]) * 100) if px is not None else None)
                        sim_until[name] = (tx or t) + 60
                dayres['added'].setdefault(name, []).append(rec)
        res['days'][day] = dayres
        chain += bars
        if not a.no_ai: json.dump(cache, open(cache_path, 'w'))
    # summary per variant
    for name in V:
        tot_b = tot_bpl = 0; tot_a = tot_apl = 0; per = {}
        for day, d in res['days'].items():
            bl = d['blocked'].get(name, []); ad = [x for x in d['added'].get(name, []) if x.get('est_pl') is not None]
            bpl = sum(x['pl'] or 0 for x in bl); apl = sum(x['est_pl'] for x in ad)
            per[day] = {'blocked': len(bl), 'blocked_pl': bpl, 'added': len(ad), 'added_est_pl': apl, 'net_vs_actual': apl - bpl}
            tot_b += len(bl); tot_bpl += bpl; tot_a += len(ad); tot_apl += apl
        res['variants'][name] = {'blocked': tot_b, 'blocked_pl': tot_bpl, 'added': tot_a, 'added_est_pl': tot_apl,
                                 'net_vs_actual': tot_apl - tot_bpl, 'per_day': per}
    res['ai_calls_made'] = ai_calls
    json.dump(res, open(out_path, 'w'), indent=1)
    if not a.no_ai: json.dump(cache, open(cache_path, 'w'))
    ex = [e for e in res['exit_sim_check'] if e['sim'] is not None]
    print('exit-sim fidelity on %d real trades: actual %+d vs sim %+d' % (len(ex), sum(e['actual'] or 0 for e in ex), sum(e['sim'] for e in ex)))
    print('baseline reproduced at real decision times: %d/%d' % (sum(d['baseline_repro'] for d in res['days'].values()), sum(d['actual_trades'] for d in res['days'].values())))
    for name, v in sorted(res['variants'].items(), key=lambda kv: -kv[1]['net_vs_actual']):
        print('%-22s blocked %2d (%+5d)  added %2d (est %+5d)  net vs actual %+5d' % (name, v['blocked'], v['blocked_pl'], v['added'], v['added_est_pl'], v['net_vs_actual']))
    print('ai calls made:', ai_calls, '->', out_path)


if __name__ == '__main__':
    main()
