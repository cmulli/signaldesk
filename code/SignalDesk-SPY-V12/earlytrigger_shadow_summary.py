"""AFTER-CLOSE, LOG-ONLY pricing of the EARLIER ENTRY TRIGGER shadow (added 2026-12-06, Cole OK 3:16 PM ET). Never trades, never calls the AI.

Input : webull_v12_data/earlytrigger-shadow-DATE.jsonl (written live by v12_early_trigger_shadow.py) + events-DATE.jsonl.
Method: same engine as chop_block_pricing.py / chase15_block_pricing.py. For every shadow trigger (one pretend 1-contract trade, the
        nearest-strike contract the shadow logged, entry = ask of the first logged option quote at/after trigger time + ENTRY_LATENCY_S
        (5.1 s = median signal-to-fill, Dec 1-4), exits = the LIVE exit rules replayed on the recorded bids and SPY: option trail,
        profit lock, SPY stop (proxy: entry SPY -/+ 0.50), -50% stop, 15:55 forced close):
  * burst_matched - the live momentum burst in the same direction woke the AI within FOLLOW_S (180 s) after the shadow trigger. Priced TWICE on the
                same contract: entering at the shadow time vs at the live trigger time. delta = shadow P/L - live-time P/L = what entering
                earlier would have changed, plus how many SPY points were already gone (spy_pts_given_up) and the lead time in seconds.
  * other_live  - no live burst, but another 'Setup forming' wake (M1 break, VWAP cross, level) came within FOLLOW_S. Priced the same way, reported apart.
  * REAL entries - for each trade the desk actually took (events 'buy' -> its AI request time), the earliest shadow trigger on that side in the 180 s before the
                request: lead seconds, SPY points already gone, and delta = pretend P/L entering at the shadow time minus pretend P/L entering at the request time
                (same method both ways, so grid noise cancels as far as it can). This is the headline number.
  * shadow-only - no live trigger followed inside FOLLOW_S. Sorted into  false_start (SPY never extended >= RAN_PTS and ended <= 0 after
                5 min), ran (SPY extended >= RAN_PTS: a move the live trigger never woke up for) or drift (neither). Priced as a pretend trade:
                its total is the EXTRA cost/gain of the earlier trigger. Upper bound: the real AI would decline some of these.
Also reports SPY points moved 5 and 15 minutes after each entry (the '+5/+15 minute' view).
Honest limits (same as the other pricers): option quotes are logged about every 31 s and SPY about every 10-23 s, so entries/exits sit on that grid;
entry at the ask, no reprice/fill delay/cancel; gross, 1 contract; assumes the AI would have said ENTER at the shadow time like it did at the
live time. One pretend trade per side at a time (rows inside an open pretend trade are ignored). Only one threshold is priced (default the smallest logged).

Usage (V12 folder, venv python):  python earlytrigger_shadow_summary.py [YYYY-MM-DD ...] [--thr 0.25] [--shadow-file PATH] [--folder DIR] [--no-write]
Writes webull_v12_data/earlytrigger-pricing-DATE.jsonl and .json (re-running overwrites)."""
import bisect, datetime as dt, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import chop_block_pricing as P
from v11_rules import ET

DATA = os.path.join(HERE, 'webull_v12_data')
ENTRY_LATENCY_S = 5.1
FOLLOW_S = 180.0
RAN_PTS = 0.40
FALSE_START_BEST_PTS = 0.25
HORIZONS = (300, 900)
DEDUPE_GAP_S = 180.0


def side_sign(side):
    return 1 if side == 'CALL' else -1


def load_shadow(path):
    rows, fups = [], {}
    if not os.path.exists(path):
        return rows, fups
    with open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get('event') == 'early_trigger_shadow':
                rows.append(e)
            elif e.get('event') == 'early_trigger_shadow_followup':
                fups[(e.get('episode'), e.get('threshold'))] = e
    rows.sort(key=lambda r: r['time'])
    return rows, fups


def load_events_extra(events_path):
    """From the events log: 'Setup forming' AI requests [(time, trigger, spy_mid)], every AI request by snapshot id, real buys and sell P/L."""
    asks, req, buys, sells = [], {}, [], {}
    with open(events_path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            if 'ai_request_summary' in line:
                try: e = json.loads(line)
                except ValueError: continue
                if e.get('event') != 'ai_request_summary': continue
                b, a = e.get('spy_bid'), e.get('spy_ask')
                mid = (b + a) / 2 if isinstance(b, (int, float)) and isinstance(a, (int, float)) else None
                t, trig = e.get('captured_at') or e['time'], str(e.get('trigger') or '')
                req[e.get('snapshot_id')] = (t, trig, mid)
                if trig.startswith('Setup forming'): asks.append((t, trig, mid))
            elif '"event": "buy"' in line or '"event": "sell"' in line:
                try: e = json.loads(line)
                except ValueError: continue
                if e.get('event') == 'buy': buys.append(e)
                elif e.get('event') == 'sell': sells[e.get('buy_id')] = e.get('gross')
    asks.sort()
    return asks, req, buys, sells


def live_kind(trigger, side):
    """'burst' = the live momentum burst in the trade direction; 'opposite' = momentum the other way; 'other' = M1/M5 break, VWAP cross, level."""
    t = trigger or ''
    if 'momentum_up' in t: return 'burst' if side == 'CALL' else 'opposite'
    if 'momentum_down' in t: return 'burst' if side == 'PUT' else 'opposite'
    return 'other'


def nearest_symbol(D, side, day, spy_px):
    """Nearest-strike 0DTE contract on this side among symbols the desk logged quotes for."""
    ymd = day[2:].replace('-', '')
    best = None
    for s in D['oq']:
        try:
            if s[3:9] != ymd or s[-9] != side[0]:
                continue
            k = int(s[-8:]) / 1000.0
        except (ValueError, IndexError):
            continue
        key = (abs(k - spy_px), k)
        if best is None or key < best[0]:
            best = (key, s)
    return best[1] if best else None


def spy_move(D, sign, t_entry, spy_e, horizon):
    s2 = P.spy_at(D, t_entry + horizon)
    if s2 is None or spy_e is None or t_entry + horizon > D['spy'][-1][0] + 60:
        return None
    return round(sign * (s2 - spy_e), 3)


def price_entry(D, day, symbol, side, t_entry):
    r = P.price_setup(D, {'symbol': symbol, 'side': side, 'time': t_entry, 'stop_spy': None}, day)
    return r


def run_day(day, folder=DATA, shadow_file=None, thr=None, write=True, entry_latency=ENTRY_LATENCY_S):
    ev_path = os.path.join(folder, 'events-%s.jsonl' % day)
    sh_path = shadow_file or os.path.join(folder, 'earlytrigger-shadow-%s.jsonl' % day)
    if not os.path.exists(ev_path):
        return None
    rows, fups = load_shadow(sh_path)
    thr_all = sorted({r.get('threshold') for r in rows if isinstance(r.get('threshold'), (int, float))})
    if thr is None and thr_all:
        thr = thr_all[0]
    base = [r for r in rows if r.get('threshold') == thr]
    D = P.load(ev_path)
    asks, req, buys, sells = load_events_extra(ev_path)
    ask_t = [a[0] for a in asks]
    out, open_until = [], {}
    for r in base:
        side, t_sh, sign = r['side'], r['time'], side_sign(r['side'])
        row = {'type': 'trigger', 'day': day, 'side': side, 'time': P.hhmmss(t_sh), 'ts': t_sh, 'threshold': thr, 'burst_pts': r.get('burst_pts'),
               'day_tag': r.get('day_tag'), 'live_need_pts': r.get('live_need_pts'), 'spy': r.get('spy'), 'vwap_dist': r.get('vwap_dist')}
        if t_sh < open_until.get(side, 0):
            out.append(dict(row, status='ignored', note='inside an open pretend trade on this side')); continue
        live, other = None, None
        for j in range(bisect.bisect_right(ask_t, t_sh), len(asks)):
            if asks[j][0] - t_sh > FOLLOW_S: break
            k = live_kind(asks[j][1], side)
            if k == 'burst': live = asks[j]; break
            if k == 'other' and other is None: other = asks[j]
        sym = r.get('option_symbol') or nearest_symbol(D, side, day, r.get('spy') or P.spy_at(D, t_sh) or 0)
        if not sym:
            out.append(dict(row, status='skipped', note='no option contract/quotes for this side')); continue
        t_e = t_sh + entry_latency
        a = price_entry(D, day, sym, side, t_e)
        row.update(symbol=sym, live_followed=live is not None)
        spy_e = P.spy_at(D, t_e)
        row['spy_at_entry'] = spy_e
        for h in HORIZONS:
            row['spy_pts_%dm' % (h // 60)] = spy_move(D, sign, t_e, spy_e, h)
        path = [sign * (p - r['spy']) for t, p in D['spy'] if t_sh < t <= t_sh + 300 and r.get('spy')]
        row['best_pts_5m'] = round(max(path), 3) if path else None
        row['spy_pts_5m_end'] = round(path[-1], 3) if path else None
        if a['status'] != 'priced':
            out.append(dict(row, status='skipped', note=a.get('note'))); continue
        row.update(entry_time=a['entry_time'], entry_ask=a['entry_ask'], exit_time=a['exit_time'], exit_reason=a['exit_reason'], pnl_shadow=a['pretend_pnl'])
        open_until[side] = a['exit_ts']
        lv = live or other
        if lv is not None:
            tl, trig, lmid = lv
            row.update(kind='burst_matched' if live else 'other_live', live_trigger=trig, lead_s=round(tl - t_sh, 1),
                       spy_pts_given_up=round(sign * (lmid - r['spy']), 3) if lmid is not None and r.get('spy') else None)
            bb = price_entry(D, day, sym, side, tl + entry_latency)
            if bb['status'] == 'priced':
                row.update(pnl_live_timing=bb['pretend_pnl'], delta=round(a['pretend_pnl'] - bb['pretend_pnl'], 2))
        else:
            best, end = row['best_pts_5m'], row['spy_pts_5m_end']
            if best is not None and best >= RAN_PTS: kind = 'ran'
            elif best is not None and best < FALSE_START_BEST_PTS and end is not None and end <= 0: kind = 'false_start'
            else: kind = 'drift'
            row.update(kind='shadow_only_' + kind)
        row['status'] = 'priced'
        out.append(row)
    # REAL entries: how much earlier would the shadow trigger have woken the AI, and what would entering then have done (same method both ways)
    real_rows = []
    for bu in sorted(buys, key=lambda e: e['time']):
        side, sym, snap = bu.get('side'), bu.get('symbol'), bu.get('ai_snapshot_id')
        rq = req.get(snap)
        if not rq or side not in ('CALL', 'PUT') or not sym: continue
        t_req, trig, mid_req = rq; sign = side_sign(side)
        cand = [r for r in base if r['side'] == side and t_req - FOLLOW_S <= r['time'] < t_req]
        rr = {'type': 'real_entry', 'day': day, 'side': side, 'symbol': sym, 'request_time': P.hhmmss(t_req), 'live_trigger': trig, 'real_entry': bu.get('entry'),
              'real_gross': sells.get(bu.get('buy_id')), 'has_earlier_shadow': bool(cand)}
        if cand:
            r0 = cand[0]; t_sh = r0['time']
            rr.update(shadow_time=P.hhmmss(t_sh), lead_s=round(t_req - t_sh, 1), burst_pts=r0.get('burst_pts'), day_tag=r0.get('day_tag'),
                      spy_pts_given_up=round(sign * (mid_req - r0['spy']), 3) if mid_req is not None and r0.get('spy') else None)
            x = price_entry(D, day, sym, side, t_sh + entry_latency); y = price_entry(D, day, sym, side, t_req + entry_latency)
            if x['status'] == 'priced' and y['status'] == 'priced':
                rr.update(pnl_if_shadow_time=x['pretend_pnl'], pnl_at_live_time=y['pretend_pnl'], delta=round(x['pretend_pnl'] - y['pretend_pnl'], 2), status='priced')
            else:
                rr['status'] = 'skipped'
        else:
            rr['status'] = 'no_earlier_shadow'
        if 'early_momentum' in (trig or ''):   # 2026-12-13 LIVE early trigger woke this entry: price it against the OLD burst time
            fs = [f for (ep, th), f in fups.items() if th == thr and f.get('side') == side and isinstance(f.get('shadow_time'), (int, float))
                  and t_req - 30 <= f['shadow_time'] <= t_req + 5]
            f = min(fs, key=lambda f: abs(f['shadow_time'] - t_req)) if fs else None
            rr['early_live'] = True
            if f and f.get('live_burst_fired') and isinstance(f.get('live_burst_after_s'), (int, float)):
                t_old = f['shadow_time'] + f['live_burst_after_s']
                x = price_entry(D, day, sym, side, t_req + entry_latency); y = price_entry(D, day, sym, side, t_old + entry_latency)
                rr['old_trigger_after_s'] = round(t_old - t_req, 1)
                if x['status'] == 'priced' and y['status'] == 'priced':
                    rr.update(pnl_live_early=x['pretend_pnl'], pnl_old_timing=y['pretend_pnl'], live_vs_old_delta=round(x['pretend_pnl'] - y['pretend_pnl'], 2))
            elif f:
                rr['old_trigger_never'] = True   # the old burst never fired inside FOLLOW_S: an entry only the early trigger made
        real_rows.append(rr)
    out += real_rows
    trig = [r for r in out if r['type'] == 'trigger']
    priced = [r for r in trig if r['status'] == 'priced']
    bm = [r for r in priced if r['kind'] == 'burst_matched']
    ol = [r for r in priced if r['kind'] == 'other_live']
    only = [r for r in priced if r['kind'].startswith('shadow_only')]
    pairs = [r for r in bm if 'delta' in r]
    rp = [r for r in real_rows if r['status'] == 'priced']
    def s_(xs, k): return round(sum(x[k] for x in xs), 2)
    def med(xs): xs = sorted(xs); return xs[len(xs) // 2] if xs else None
    by_kind = {}
    for r in only:
        k = by_kind.setdefault(r['kind'], {'n': 0, 'pnl': 0.0}); k['n'] += 1; k['pnl'] = round(k['pnl'] + r['pnl_shadow'], 2)
    real_delta = s_(rp, 'delta') if rp else 0.0
    only_pnl = s_(only, 'pnl_shadow') if only else 0.0
    summary = {'type': 'daily_total', 'day': day, 'threshold': thr, 'thresholds_logged': thr_all, 'shadow_rows_total': len(rows), 'shadow_rows_at_threshold': len(base),
               'triggers_priced': len(priced), 'ignored_open_trade': sum(r['status'] == 'ignored' for r in trig), 'skipped_no_quotes': sum(r['status'] == 'skipped' for r in trig),
               'burst_matched': len(bm), 'median_lead_s': med([r['lead_s'] for r in bm]),
               'median_spy_pts_given_up': med([r['spy_pts_given_up'] for r in bm if r.get('spy_pts_given_up') is not None]),
               'burst_matched_delta_earlier_entry': s_(pairs, 'delta') if pairs else 0.0, 'other_live_trigger': len(ol), 'shadow_only': len(only),
               'shadow_only_by_kind': by_kind, 'shadow_only_pnl': only_pnl, 'false_starts': by_kind.get('shadow_only_false_start', {}).get('n', 0),
               'real_entries': len(real_rows), 'real_entries_with_earlier_shadow': sum(r['has_earlier_shadow'] for r in real_rows), 'real_entries_priced': len(rp),
               'real_median_lead_s': med([r['lead_s'] for r in rp]), 'real_median_spy_pts_given_up': med([r['spy_pts_given_up'] for r in rp if r.get('spy_pts_given_up') is not None]),
               'real_delta_earlier_entry': real_delta, 'real_gross_of_those': round(sum((r.get('real_gross') or 0) for r in rp), 2),
               'net_estimate': round(real_delta + only_pnl, 2),
               'net_meaning': 'earlier entry on the desk\'s REAL entries (shadow-time vs live-time pretend P/L, same method) + pretend P/L of every shadow-only trigger (upper-bound cost: the real AI would decline some)',
               'rules': {'entry_latency_s': entry_latency, 'follow_s': FOLLOW_S, 'ran_pts': RAN_PTS, 'false_start_best_pts': FALSE_START_BEST_PTS,
                         'stop': 'proxy SPY +/-0.50', 'exits': 'live trail/lock/-50%/forced close 15:55 on logged quotes'}}
    verb = 'gained' if summary['net_estimate'] > 0 else ('lost' if summary['net_estimate'] < 0 else 'was flat')
    summary['scorecard_line'] = ('Earlier trigger (%.2f pt, shadow) %s about $%.0f on %s: on %d of %d real entries it would have woken the AI a median %s s sooner (%s pt of move already gone), '
                                 'earlier entry %+.0f$; %d shadow-only triggers (%d false starts) %+.0f$; %d triggers skipped for missing quotes.'
                                 % (thr or 0, verb, abs(summary['net_estimate']), day, len(rp), len(real_rows), summary['real_median_lead_s'], summary['real_median_spy_pts_given_up'],
                                    real_delta, len(only), summary['false_starts'], only_pnl, summary['skipped_no_quotes']))
    el = [r for r in real_rows if r.get('early_live')]
    if el:
        paired = [r for r in el if 'live_vs_old_delta' in r]; only_e = [r for r in el if r.get('old_trigger_never')]
        summary.update(early_live_entries=len(el), early_live_paired=len(paired), early_live_vs_old_delta=round(sum(r['live_vs_old_delta'] for r in paired), 2),
                       early_only_entries=len(only_e), early_only_real_gross=round(sum((r.get('real_gross') or 0) for r in only_e), 2))
        summary['scorecard_line'] += (' LIVE early trigger: %d entries woken early; %d paired with the old trigger time %+.0f$; %d the old trigger never woke for, real %+.0f$.'
                                      % (len(el), len(paired), summary['early_live_vs_old_delta'], len(only_e), summary['early_only_real_gross']))
    if write:
        base_p = os.path.join(folder, 'earlytrigger-pricing-%s' % day)
        for ext, payload in (('.jsonl', '\n'.join(json.dumps(r) for r in out + [summary]) + '\n'), ('.json', json.dumps(summary, indent=1) + '\n')):
            with open(base_p + ext + '.tmp', 'w', encoding='utf-8') as fh:
                fh.write(payload)
            os.replace(base_p + ext + '.tmp', base_p + ext)
    return out, summary


def main(argv):
    days, thr, folder, sf, write = [], None, DATA, None, True
    it = iter(argv)
    for a in it:
        if a == '--thr': thr = float(next(it))
        elif a == '--folder': folder = next(it)
        elif a == '--shadow-file': sf = next(it)
        elif a == '--no-write': write = False
        else: days.append(a)
    for day in days or [P.today_et()]:
        res = run_day(day, folder, sf, thr, write)
        if res is None:
            print('%s: no events log' % day); continue
        rows, s = res
        for r in rows:
            if r['type'] == 'real_entry':
                if r['status'] == 'priced':
                    print('%s REAL %-4s %s req %s (%s) shadow %s lead %5.1fs gone %+.2f pt  shadow-time %+7.2f vs live-time %+7.2f  delta %+7.2f  [real gross %s]' % (
                        day, r['side'], r['symbol'][-9:], r['request_time'], (r['live_trigger'] or '')[16:40], r['shadow_time'], r['lead_s'], r.get('spy_pts_given_up') or 0,
                        r['pnl_if_shadow_time'], r['pnl_at_live_time'], r['delta'], r.get('real_gross')))
                else:
                    print('%s REAL %-4s %s req %s (%s): %s' % (day, r['side'], r['symbol'][-9:], r['request_time'], (r['live_trigger'] or '')[16:40], r['status']))
                continue
            if r['status'] != 'priced':
                print('%s %-4s %s %s: %s' % (day, r['side'], r['time'], r['status'].upper(), r.get('note'))); continue
            extra = ('%s lead %5.1fs gone %+.2f pt  shadow %+7.2f vs live-timing %s' % (r['kind'], r['lead_s'], r.get('spy_pts_given_up') or 0, r['pnl_shadow'], r.get('pnl_live_timing'))
                     if r['kind'] in ('burst_matched', 'other_live') else '%s shadow %+7.2f' % (r['kind'], r['pnl_shadow']))
            print('%s %-4s %s %s burst %.2f [%s]  %s' % (day, r['side'], r['time'], r['symbol'][-9:], r['burst_pts'] or 0, r.get('day_tag'), extra))
        print(s['scorecard_line'])
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
