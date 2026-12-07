"""V12.2 AI exit evidence (added 2026-11-18; OFF unless v12_local_rules.AI_EXIT_EVIDENCE_ENABLED).

owner: "I want the AI to decide when to sell. Not based off hard set numbers. Every trade is
different. Use the indicators."  Nothing here sells anything. It only:
  1. adds `exit_evidence` to each held lane's management_evidence in the AI packet: plain
     numbers about how the move has behaved SINCE ENTRY (best SPY price, pullback from it in
     M1 ATR, M1 RSI/MACD-histogram fade, EMA9/VWAP position, reversal / failed-extreme bars,
     volume) all signed so positive = in the trade's favour;
  2. supplies the momentum-turn wake-ups used by v12_triggers.held_reason (the AI decides).
The fingerprinted AI files (policy/prompt, client, wire, features, chart) are untouched; the
prompt already says "HOLD needs an intact thesis, not merely an unbroken stop. EXIT
deterioration at any P/L". This module only makes the deterioration visible.
"""


EXIT_OBJECTIVE = ('Owner management objective for open winners (0DTE, fast moves): bank the gain when the move '
                  'stalls or turns near its extreme - pullback off the best price since entry, fading M1 momentum '
                  '(MACD histogram, RSI divergence), live SPY back through M1 EMA9, a rejection or reversal bar - '
                  'instead of waiting for the structure stop. Lower highs/lows below EMAs alone do not make a '
                  'winner that is giving back an intact thesis. Judge each trade on its own evidence; no fixed target.')


def _ema(values, n):
    out = [None] * len(values)
    if len(values) < n:
        return out
    x = sum(values[:n]) / n; out[n - 1] = x; a = 2 / (n + 1)
    for i in range(n, len(values)):
        x += a * (values[i] - x); out[i] = x
    return out


def _rsi(closes, n=14):
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    ch = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    g = sum(max(0, x) for x in ch[:n]) / n; l = sum(max(0, -x) for x in ch[:n]) / n
    def val(g, l):
        return 50.0 if g == l == 0 else 100.0 if l == 0 else 100 - 100 / (1 + g / l)
    out[n] = val(g, l)
    for i in range(n, len(ch)):
        g = (g * (n - 1) + max(0, ch[i])) / n; l = (l * (n - 1) + max(0, -ch[i])) / n
        out[i + 1] = val(g, l)
    return out


def _macd_hist(closes):
    e12, e26 = _ema(closes, 12), _ema(closes, 26)
    m = [a - b if a is not None and b is not None else None for a, b in zip(e12, e26)]
    idx = [i for i, x in enumerate(m) if x is not None]
    sig = _ema([m[i] for i in idx], 9)
    out = [None] * len(closes)
    for k, i in enumerate(idx):
        if sig[k] is not None:
            out[i] = m[i] - sig[k]
    return out


def track(position, mid, now):
    """Every trusted SPY tick: best SPY price since entry (in the trade's favour) and when."""
    if not isinstance(mid, (int, float)) or mid <= 0 or not position:
        return
    sign = 1 if position.get('side') == 'CALL' else -1
    best = position.get('mx_best_spy')
    if not isinstance(best, (int, float)) or sign * (mid - best) > 0:
        position['mx_best_spy'] = mid; position['mx_best_at'] = now


def _r(x, n=4):
    return round(x, n) if isinstance(x, (int, float)) else None


def exit_evidence(position, context, spy, quote, now, objective=True):
    """Numbers only. trade_direction values: positive = in the held trade's favour."""
    if not position:
        return None
    sign = 1 if position.get('side') == 'CALL' else -1
    m1 = ((context or {}).get('frames') or {}).get('M1') or {}
    m5 = ((context or {}).get('frames') or {}).get('M5') or {}
    bars = [b for b in (m1.get('bars') or []) if isinstance(b.get('close'), (int, float))]
    mid = (spy['bid'] + spy['ask']) / 2 if spy and spy.get('bid') and spy.get('ask') else None
    t0 = position.get('time', now)
    atr = (m1.get('indicators') or {}).get('atr14')
    best = position.get('mx_best_spy')
    after = [b for b in bars if b['ts'] + 60 > t0]           # completed bars that overlap the trade
    # best since entry also from completed bar extremes (covers a restart or a missed tick)
    for b in after:
        x = b['high'] if sign > 0 else b['low']
        if not isinstance(best, (int, float)) or sign * (x - best) > 0:
            best = x
    if isinstance(mid, (int, float)) and (not isinstance(best, (int, float)) or sign * (mid - best) > 0):
        best = mid
    out = {'meaning': ('Local observations of the held move since entry; trade_direction numbers are '
                       'positive in the trade\'s favour, negative against it. Descriptors, not a forced exit.')}
    if objective:
        out['owner_management_objective'] = EXIT_OBJECTIVE
    pull = sign * (best - mid) if isinstance(best, (int, float)) and isinstance(mid, (int, float)) else None
    out.update(spy_best_since_entry=_r(best), spy_pullback_from_best=_r(pull),
               pullback_in_m1_atr=_r(pull / atr, 3) if pull is not None and atr else None,
               m1_atr14=_r(atr), seconds_since_best=_r(now - position['mx_best_at'], 1)
               if isinstance(position.get('mx_best_at'), (int, float)) and position.get('mx_best_spy') == best else None)
    if after and isinstance(best, (int, float)):
        k = max(i for i, b in enumerate(bars) if b['ts'] + 60 > t0 and (b['high'] if sign > 0 else b['low']) == best) \
            if any((b['high'] if sign > 0 else b['low']) == best for b in after) else None
        out['completed_m1_bars_since_best_bar'] = (len(bars) - 1 - k) if k is not None else None
    closes = [b['close'] for b in bars]
    rsi = _rsi(closes); hist = _macd_hist(closes)
    if bars:
        last = bars[-1]
        e9 = last.get('ema9'); vw = last.get('vwap')
        out['live_vs_m1_ema9_trade_direction'] = _r(sign * (mid - e9)) if e9 and mid else None
        out['live_vs_vwap_trade_direction'] = _r(sign * (mid - vw)) if vw and mid else None
        out['m1_closes_against_ema9_last3'] = sum(1 for b in bars[-3:] if b.get('ema9') and sign * (b['close'] - b['ema9']) < 0)
        out['m1_macd_hist_last4_trade_direction'] = [_r(sign * h, 4) if h is not None else None for h in hist[-4:]]
        h = [sign * x for x in hist[-3:] if x is not None]
        out['m1_macd_hist_fading'] = len(h) == 3 and h[2] < h[1] < h[0]
        out['m1_macd_hist_against'] = bool(h) and h[-1] < 0
        out['m1_rsi14_last'] = _r(rsi[-1], 2)
        ins = [i for i, b in enumerate(bars) if b['ts'] + 60 > t0]
        if ins and rsi[-1] is not None:
            # trade-direction RSI extreme since entry vs where price made its extreme
            r_best = max(ins, key=lambda i: sign * (rsi[i] if rsi[i] is not None else (-1e9 * sign)))
            p_best = max(ins, key=lambda i: sign * (bars[i]['high'] if sign > 0 else bars[i]['low']))
            out['m1_rsi14_best_since_entry'] = _r(rsi[r_best], 2)
            out['m1_rsi_divergence'] = p_best > r_best and rsi[p_best] is not None and sign * (rsi[p_best] - rsi[r_best]) < 0
        if len(bars) >= 2:
            prev = bars[-2]
            out['last_m1_bar_closed_beyond_prior_bar_against'] = (sign > 0 and last['close'] < prev['low']) or (sign < 0 and last['close'] > prev['high'])
            rng = last['high'] - last['low']
            ext = last['high'] if sign > 0 else last['low']
            near = 0.15 * atr if atr else 1e-9   # bar reached (or nearly reached) the best price since entry
            made_best = isinstance(best, (int, float)) and sign * (best - ext) <= near and last['ts'] + 60 > t0
            pos_in_rng = ((last['close'] - last['low']) / rng if sign > 0 else (last['high'] - last['close']) / rng) if rng > 0 else 0.5
            out['last_m1_bar_close_position_trade_direction'] = _r(pos_in_rng, 3)   # 1 = closed at the favourable end
            out['last_m1_bar_rejected_at_best'] = bool(made_best and pos_in_rng < 0.35)
        vols = [b.get('volume') or 0 for b in bars[-21:-1]]
        out['m1_last_volume_ratio20'] = _r(last.get('volume', 0) / (sum(vols) / len(vols)), 3) if vols and sum(vols) > 0 else None
    b5 = [b for b in (m5.get('bars') or []) if isinstance(b.get('close'), (int, float))]
    if len(b5) >= 40:
        h5 = _macd_hist([b['close'] for b in b5])
        out['m5_macd_hist_last3_trade_direction'] = [_r(sign * x, 4) if x is not None else None for x in h5[-3:]]
    flags = [k for k in ('m1_macd_hist_fading', 'm1_macd_hist_against', 'm1_rsi_divergence',
                         'last_m1_bar_closed_beyond_prior_bar_against', 'last_m1_bar_rejected_at_best') if out.get(k)]
    if isinstance(out.get('live_vs_m1_ema9_trade_direction'), (int, float)) and out['live_vs_m1_ema9_trade_direction'] < 0:
        flags.append('live_spy_through_m1_ema9_against')
    out['momentum_fade_flags'] = flags
    return out


def momentum_turn(position, context, mid, now, last_seen):
    """Wake-up reason (or None) when the held move shows a fresh turn against it.
    last_seen: dict the scheduler keeps per position so each event wakes the AI once."""
    if not position or not isinstance(mid, (int, float)):
        return None
    sign = 1 if position.get('side') == 'CALL' else -1
    m1 = ((context or {}).get('frames') or {}).get('M1') or {}
    bars = m1.get('bars') or []
    atr = (m1.get('indicators') or {}).get('atr14')
    best = position.get('mx_best_spy')
    if isinstance(best, (int, float)) and atr:
        pull = sign * (best - mid)
        step = int(pull / (0.5 * atr)) if pull > 0 else 0      # each new half-ATR of pullback off the best
        key = ('pull', best)
        if step >= 1 and step > last_seen.get(key, 0):
            last_seen[key] = step
            return 'Momentum turn: SPY %.2f off the best %.2f (%.1fx M1 ATR)' % (pull, best, pull / atr)
    if bars:
        last = bars[-1]; e9 = last.get('ema9')
        side_now = (sign * (mid - e9) >= 0) if e9 else None
        if side_now is False and last_seen.get('ema9_side', True):
            last_seen['ema9_side'] = False
            return 'Momentum turn: live SPY crossed M1 EMA9 against the trade'
        if side_now:
            last_seen['ema9_side'] = True
        if last.get('ts') != last_seen.get('bar') and last['ts'] + 60 > position.get('time', now):
            last_seen['bar'] = last.get('ts')
            if len(bars) >= 2:
                prev = bars[-2]
                if (sign > 0 and last['close'] < prev['low']) or (sign < 0 and last['close'] > prev['high']):
                    return 'Momentum turn: M1 bar closed beyond the prior bar against the trade'
            h = _macd_hist([b['close'] for b in bars])[-3:]
            if len(h) == 3 and None not in h:
                h0, h1, h2 = (sign * x for x in h)
                if h1 > h0 and h2 < h1 and h1 > 0:
                    return 'Momentum turn: M1 MACD histogram rolled over against the trade'
    return None
