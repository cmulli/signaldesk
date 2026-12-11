"""AFTER-CLOSE, LOG-ONLY pricing of chop-day-filter blocks (added 2026-12-02, Cole OK t1218u). Never trades.

Question it answers in dollars: did the live chop-day breakout filter help or hurt today?

Every chop_day_break event with block=true names a contract and a time. For each distinct blocked
setup this prices a PRETEND 1-contract trade:
  * entry  = the ask of that contract in the first logged option_quotes row at/after the block
             (skipped and reported if no quote was recorded within MAX_ENTRY_LAG seconds)
  * exits  = the LIVE rules replayed on the recorded bids (imported from v12_local_rules, so any
             future change to the live numbers is picked up automatically):
               option trail   ARM 20% / GIVEBACK 15% off peak bid
               profit lock    ACTIVATE 40% / GIVEBACK 50% of the gain from peak
               SPY stop       the event's stop_spy (calls: SPY <= stop, puts: SPY >= stop). If SPY was already
                              past that level when the block was logged, the closest proxy is used:
                              entry SPY -/+ PROXY_STOP_DIST
               -50% stop      the broker emergency stop the desk places at entry (bid <= 50% of entry)
               forced close   last recorded bid at/before 15:55 ET
  * dedupe = blocks for the same side whose gaps are <= DEDUPE_GAP_S are ONE setup (first block is used);
             while a pretend position on that side is open, further blocks are ignored (one pretend
             trade at a time per side, like the desk).
Filter effect = minus the pretend P/L: positive means the filter SAVED that much, negative means it COST it.

Honest limits: the desk logs non-held contracts about every 31 s (held ones faster), SPY about every 23 s,
and SPY bars each minute, so exits are priced on that grid. Dips between quotes are missed, which can flatter
holding. Entry at the ask (no +0.01 reprice, no fill delay/cancel). Gross, 1 contract, no fees.

Usage (V12 folder, venv python):  python chop_block_pricing.py [YYYY-MM-DD ...]   (default: today ET)
Writes webull_v12_data/chop-block-pricing-DATE.jsonl (one row per setup + a daily_total row) and
webull_v12_data/chop-block-pricing-DATE.json (small summary the nightly scorecard reads). Re-running overwrites those
two files with the same result.
"""
import bisect, collections, datetime as dt, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import v12_local_rules as LR
from v11_rules import ET

DATA = os.path.join(HERE, 'webull_v12_data')
EVENT_NAME = 'chop_day_break'      # HNI-43: chase15_block_pricing.py overrides these four
FILE_PREFIX = 'chop-block-pricing'
LABEL = 'Chop filter'
REQUIRE_DECISIVE = False
DEDUPE_GAP_S = 180.0
MAX_ENTRY_LAG = 120.0
PROXY_STOP_DIST = 0.50
FORCE_CLOSE_HHMM = (15, 55)
ESTOP_FRACTION = 0.50
STALE_EXIT_QUOTE_S = 180.0


def today_et():
    return dt.datetime.now(ET).date().isoformat()


def hhmmss(t):
    return dt.datetime.fromtimestamp(t, ET).strftime('%H:%M:%S')


def force_close_ts(day):
    y, m, d = (int(x) for x in day.split('-'))
    return dt.datetime(y, m, d, FORCE_CLOSE_HHMM[0], FORCE_CLOSE_HHMM[1], tzinfo=ET).timestamp()


def load(path):
    spy, bars, oq, blocks, buys, sells = [], {}, collections.defaultdict(list), [], [], []
    with open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            k = e.get('event')
            if k == 'telemetry' or k == 'SPY_rest_quote':
                s = e.get('spy') if k == 'telemetry' else e.get('quote')
                if isinstance(s, dict) and s.get('bid') and s.get('ask'):
                    spy.append((e['time'], (s['bid'] + s['ask']) / 2.0))
            elif k == 'SPY_bars':
                for b in e.get('bars') or []:
                    bars[b['ts']] = b
            elif k == 'option_quotes':
                for q in e.get('quotes') or []:
                    if q.get('received') and q.get('symbol'):
                        oq[q['symbol']].append(q)
            elif k == EVENT_NAME and e.get('block') and (e.get('decisive') or not REQUIRE_DECISIVE):
                blocks.append(e)
            elif k == 'buy':
                buys.append(e)
            elif k == 'sell':
                sells.append(e)
    spy.sort()
    for s in oq:
        oq[s].sort(key=lambda q: q['received'])
    blocks.sort(key=lambda e: e['time'])
    real = []
    sells.sort(key=lambda e: e['time'])
    for b in sorted(buys, key=lambda e: e['time']):
        s_ = next((x for x in sells if x['time'] > b['time'] and x.get('buy_id') == b.get('buy_id')), None)
        real.append({'side': b.get('side'), 'symbol': b.get('symbol'), 't0': b.get('entry_time') or b['time'],
                     'entry': b.get('entry'), 'gross': (s_ or {}).get('gross')})
    return {'spy': spy, 'bars': [bars[k] for k in sorted(bars)], 'oq': oq, 'blocks': blocks, 'real': real}


def eligible_bid(q):
    """Same filter the live peak/trail uses: fresh (delay 0), size >= 1, bid > 0."""
    b = q.get('bid')
    if not isinstance(b, (int, float)) or b <= 0:
        return None
    if (q.get('delay') or 0) > 0:
        return None
    if q.get('bid_size') is not None and q['bid_size'] < 1:
        return None
    return b


def spy_at(D, t):
    ts = [x[0] for x in D['spy']]
    i = bisect.bisect_right(ts, t) - 1
    return D['spy'][i][1] if i >= 0 else None


def cluster_blocks(blocks, gap=DEDUPE_GAP_S):
    """Same-side blocks chained by gaps <= gap seconds are one setup."""
    out, last = [], {}
    for b in blocks:
        side = b.get('side')
        cur = last.get(side)
        if cur is not None and b['time'] - cur['last_t'] <= gap:
            cur['last_t'] = b['time']; cur['members'].append(b)
        else:
            cur = {'side': side, 'first': b, 'last_t': b['time'], 'members': [b]}
            last[side] = cur; out.append(cur)
    return out


def price_setup(D, first, day):
    sym, side, t0 = first['symbol'], first['side'], first['time']
    row = {'type': 'setup', 'day': day, 'side': side, 'symbol': sym, 'block_time': hhmmss(t0),
           'block_ts': t0, 'stop_spy_event': first.get('stop_spy'), 'range_edge': first.get('range_edge'),
           'last_close': first.get('last_close')}
    qs = D['oq'].get(sym) or []
    if not qs:
        return dict(row, status='skipped', note='no option quotes recorded for %s' % sym)
    rts = [q['received'] for q in qs]
    i = bisect.bisect_left(rts, t0)
    entry_q = None
    while i < len(qs):
        a = qs[i].get('ask')
        if isinstance(a, (int, float)) and a > 0 and (qs[i].get('delay') or 0) <= 0:
            entry_q = qs[i]; break
        i += 1
    if entry_q is None or entry_q['received'] - t0 > MAX_ENTRY_LAG:
        return dict(row, status='skipped', note='no option quote for %s within %ds after the block' % (sym, MAX_ENTRY_LAG))
    te, entry = entry_q['received'], float(entry_q['ask'])
    spy_e = spy_at(D, te)
    stop, stop_src = first.get('stop_spy'), 'event'
    sign = 1 if side == 'CALL' else -1          # calls lose when SPY falls to the stop, puts when it rises
    spy_b = spy_at(D, t0)
    if not isinstance(stop, (int, float)) or spy_b is None or sign * (spy_b - stop) <= 0:
        stop_src = 'proxy'
        stop = (spy_e if spy_e is not None else (spy_b or 0)) - sign * PROXY_STOP_DIST
    tf = force_close_ts(day)
    row.update(entry_time=hhmmss(te), entry_ask=entry, entry_lag_s=round(te - t0, 1), spy_at_entry=spy_e,
               stop_spy_used=round(stop, 4), stop_source=stop_src)
    if te >= tf:
        return dict(row, status='skipped', note='block after the 3:55 PM forced close')
    ev = [(q['received'], 0, q) for q in qs if q['received'] > te and q['received'] <= tf]
    ev += [(t, 1, p) for t, p in D['spy'] if te < t <= tf]
    ev += [(b['ts'] + 60, 2, b) for b in D['bars'] if te <= b['ts'] and b['ts'] + 60 <= tf]   # only bars that start after entry
    ev.sort(key=lambda x: (x[0], x[1]))
    pos = {'entry': entry, 'peak_bid': 0}
    last_bid, last_bid_t = eligible_bid(entry_q), entry_q['received']
    if last_bid:
        pos['peak_bid'] = last_bid
    exit_bid = exit_t = reason = None
    for t, kind, x in ev:
        if kind == 0:
            b = eligible_bid(x)
            if b is None:
                continue
            last_bid, last_bid_t = b, t
            why = LR.profit_lock_reason(pos, b) or LR.option_trail_reason(pos, b)
            pos['peak_bid'] = max(pos['peak_bid'], b)
            if why:
                exit_bid, exit_t, reason = b, t, why; break
            if b <= entry * ESTOP_FRACTION:
                exit_bid, exit_t, reason = b, t, 'Emergency stop -50%%: bid %.2f' % b; break
        elif kind == 1:
            if last_bid and sign * (x - stop) <= 0:
                exit_bid, exit_t, reason = last_bid, t, 'SPY stop: SPY %.2f through %.2f' % (x, stop); break
        else:
            hit = x['low'] <= stop if side == 'CALL' else x['high'] >= stop
            if last_bid and hit:
                exit_bid, exit_t, reason = last_bid, t, 'SPY stop: 1m bar %s through %.2f' % (hhmmss(x['ts']), stop); break
    if exit_bid is None:
        if not last_bid:
            return dict(row, status='skipped', note='no usable bid recorded after entry')
        exit_bid, exit_t, reason = last_bid, tf, 'Forced close 15:55 ET at last recorded bid'
    stale = exit_t - last_bid_t if reason.startswith(('SPY stop', 'Forced')) else 0
    pnl = round((exit_bid - entry) * 100, 2)
    held = [te] + [q['received'] for q in qs if te < q['received'] <= exit_t] + [exit_t]
    max_gap = max(b - a for a, b in zip(held, held[1:]))
    return dict(row, status='priced', exit_time=hhmmss(exit_t), exit_ts=exit_t, exit_bid=exit_bid, exit_reason=reason,
                peak_bid=pos['peak_bid'], pretend_pnl=pnl, filter_effect=-pnl,
                exit_quote_age_s=round(stale, 1), max_quote_gap_s=round(max_gap, 1), stale_exit_quote=stale > STALE_EXIT_QUOTE_S)


def run_day(day, folder=DATA, write=True):
    path = os.path.join(folder, 'events-%s.jsonl' % day)
    if not os.path.exists(path):
        return None
    D = load(path)
    rows, open_until, merged_open = [], {}, 0
    clusters = cluster_blocks(D['blocks'])
    for c in clusters:
        side, first = c['side'], c['first']
        if first['time'] < open_until.get(side, 0):
            merged_open += 1
            continue
        r = price_setup(D, first, day)
        r['blocks_merged'] = len(c['members'])
        r['block_times'] = [hhmmss(m['time']) for m in c['members']]
        r['symbols_in_cluster'] = sorted({m['symbol'] for m in c['members']})
        if r['status'] == 'priced':
            open_until[side] = r['exit_ts']
            ov = [t for t in D['real'] if t['side'] == side and first['time'] <= t['t0'] <= r['exit_ts'] and t.get('gross') is not None]
            if ov:
                # the desk later took a same-side trade inside this pretend trade's life: without the filter it would have had
                # the pretend trade INSTEAD (one position at a time), so the filter's effect is real P/L minus pretend P/L
                rt = ov[0]
                r['real_same_side_trade'] = {'symbol': rt['symbol'], 'time': hhmmss(rt['t0']), 'entry': rt['entry'], 'gross': rt['gross']}
                r['filter_effect_net_of_real'] = round(rt['gross'] - r['pretend_pnl'], 2)
            else:
                r['filter_effect_net_of_real'] = r['filter_effect']
        rows.append(r)
    priced = [r for r in rows if r['status'] == 'priced']
    skipped = [r for r in rows if r['status'] != 'priced']
    total = round(sum(r['pretend_pnl'] for r in priced), 2)
    effect = round(-total, 2)
    effect_net = round(sum(r['filter_effect_net_of_real'] for r in priced), 2)
    wins, losses = [r for r in priced if r['pretend_pnl'] > 0], [r for r in priced if r['pretend_pnl'] < 0]
    verb = 'saved' if effect > 0 else ('cost' if effect < 0 else 'was a wash at')
    line = ('%s %s $%.0f on %s: %d blocked setups priced (%d pretend winners +$%.0f, %d losers -$%.0f), '
            '%d skipped for missing quotes; %d raw block events.%s'
            % (LABEL, verb, abs(effect), day, len(priced), len(wins), sum(r['pretend_pnl'] for r in wins),
               len(losses), -sum(r['pretend_pnl'] for r in losses), len(skipped), len(D['blocks']),
               '' if effect_net == effect else ' Net of the desk\'s own later same-side trade the effect is $%+.0f.' % effect_net))
    summary = {'type': 'daily_total', 'day': day, 'raw_block_events': len(D['blocks']), 'setups_after_dedupe': len(clusters),
               'ignored_while_pretend_open': merged_open, 'priced': len(priced), 'skipped_no_quotes': len(skipped),
               'pretend_total_pnl': total, 'filter_effect': effect, 'filter_effect_net_of_real_overlap': effect_net,
               'filter_effect_meaning': 'positive = the filter saved this much (blocked trades would have lost); negative = it cost this much',
               'pretend_winners': len(wins), 'pretend_losers': len(losses), 'scorecard_line': line,
               'rules': {'trail': [LR.OPTION_TRAIL_ARM, LR.OPTION_TRAIL_GIVEBACK], 'lock': [LR.PROFIT_LOCK_ACTIVATE, LR.PROFIT_LOCK_GIVEBACK],
                         'force_close': '15:55 ET', 'estop_fraction': ESTOP_FRACTION, 'proxy_stop_dist': PROXY_STOP_DIST,
                         'dedupe_gap_s': DEDUPE_GAP_S, 'entry': 'ask of next logged quote'},
               'generated_at_et': dt.datetime.now(ET).strftime('%Y-%m-%d %H:%M:%S'),
               'detail_file': FILE_PREFIX + '-%s.jsonl' % day}
    if write:
        base = os.path.join(folder, FILE_PREFIX + '-%s' % day)
        for ext, payload in (('.jsonl', '\n'.join(json.dumps(r) for r in rows + [summary]) + '\n'),
                             ('.json', json.dumps(summary, indent=1) + '\n')):
            tmp = base + ext + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as fh:
                fh.write(payload)
            os.replace(tmp, base + ext)
    return rows, summary


def main(argv):
    days = argv or [today_et()]
    for day in days:
        res = run_day(day)
        if res is None:
            print('%s: no events log' % day); continue
        rows, s = res
        for r in rows:
            if r['status'] == 'priced':
                print('%s %-4s %s blk %s (x%d) in %s @%.2f out %s @%.2f  %+7.2f  [%s; stop %s %s]' % (
                    day, r['side'], r['symbol'][-9:], r['block_time'], r['blocks_merged'], r['entry_time'], r['entry_ask'],
                    r['exit_time'], r['exit_bid'], r['pretend_pnl'], r['exit_reason'][:44], r['stop_source'], r['stop_spy_used']))
            else:
                print('%s %-4s %s blk %s SKIPPED: %s' % (day, r['side'], r['symbol'][-9:], r['block_time'], r['note']))
        print(s['scorecard_line'])
        for r in rows:
            if r.get('real_same_side_trade'): print('  overlap: %s %s real %s' % (r['block_time'], r['symbol'][-9:], r['real_same_side_trade']))
        print('pretend total %+.2f  | filter effect %+.2f | setups %d (ignored while pretend open: %d)' % (
            s['pretend_total_pnl'], s['filter_effect'], s['setups_after_dedupe'], s['ignored_while_pretend_open']))


if __name__ == '__main__':
    main(sys.argv[1:])