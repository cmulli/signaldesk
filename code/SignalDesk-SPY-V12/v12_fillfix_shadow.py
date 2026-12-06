"""HNI-39 LOG-ONLY shadow of the entry-fill fix. Never places, replaces or cancels anything and never writes to engine state.

Watches working entry (buy) orders. Per order it keeps the option ask samples seen from send time. If the live engine cancels
the order for 'AI entry decision expired' or 'chart changed', it replays the order as if it had been allowed to rest up to
FILL_FIX_SHADOW_WINDOW_SECONDS after send and been repriced once (after FILL_FIX_SHADOW_REPRICE_SECONDS) to ask+0.01, but
only within the order's existing entry_price_cap. A marketable limit (limit >= ask) fills at that ask.
Result -> webull_v12_data/fillfix-shadow-YYYY-MM-DD.jsonl (one row per cancelled order). observe() fails open."""
import json
import os
import threading
from datetime import datetime
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parent / 'webull_v12_data'
TARGET_REASONS = ('AI entry decision expired', 'Completed chart changed after AI decision')
MAX_TRACKS = 20
_LOCK = threading.Lock()
_TRACKS = {}      # order id -> track dict (module-private; engine state is never touched)


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _cfg():
    import v12_local_rules as LR
    return (float(getattr(LR, 'FILL_FIX_SHADOW_WINDOW_SECONDS', 8.0)), float(getattr(LR, 'FILL_FIX_SHADOW_REPRICE_SECONDS', 3.0)))


def simulate(track, window, reprice_after):
    """Pure replay. track: sent_at, limit, cap, samples [(t, ask)]. Returns result dict."""
    sent = track['sent_at']; end = sent + window
    limit = track.get('limit'); cap = track.get('cap'); repriced = None
    samples = sorted((t, a) for t, a in track['samples'] if _num(t) and _num(a) and a > 0 and sent <= t <= end)
    res = {'would_fill': False, 'would_fill_price': None, 'would_fill_at_s': None, 'repriced': False, 'reprice_limit': None,
           'reprice_blocked_by_cap': False, 'samples_used': len(samples), 'start_limit': limit}
    for t, ask in samples:
        if repriced is None and t - sent >= reprice_after:
            new = round(ask + .01, 2)
            if _num(limit) and new > limit + 1e-9:
                if _num(cap) and new > cap + 1e-9:
                    res['reprice_blocked_by_cap'] = True
                else:
                    limit = new; res.update(repriced=True, reprice_limit=new)
            repriced = t
        if _num(limit) and ask <= limit + 1e-9:
            res.update(would_fill=True, would_fill_price=round(ask, 2), would_fill_at_s=round(t - sent, 2), final_limit=limit)
            return res
    res['final_limit'] = limit
    return res


def _write(rec):
    day = datetime.fromtimestamp(rec['time']).date().isoformat() if _num(rec.get('time')) else 'unknown'
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with _LOCK, open(LOG_DIR / ('fillfix-shadow-%s.jsonl' % day), 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, default=str) + '\n')


def observe(engine, now, quotes):
    """Called once per engine step. Read-only on the engine; any error is swallowed."""
    try:
        window, reprice_after = _cfg()
        live = set()
        for lane_name, lane in (engine.s.get('lanes') or {}).items():
            p = lane.get('pending') if isinstance(lane, dict) else None
            if not isinstance(p, dict) or p.get('kind') != 'buy' or not p.get('id') or not _num(p.get('sent_at')):
                continue
            oid = p['id']; live.add(oid)
            sym = (p.get('contract') or {}).get('symbol')
            q = (quotes or {}).get(sym) or {}
            tr = _TRACKS.get(oid)
            if tr is None:
                if len(_TRACKS) >= MAX_TRACKS:
                    continue
                tr = _TRACKS[oid] = {'id': oid, 'lane': lane_name, 'symbol': sym, 'sent_at': p['sent_at'], 'samples': [],
                                      'cap': p.get('entry_price_cap'), 'limit': None, 'done': False}
            if tr['limit'] is None and _num(p.get('confirmed_limit')):
                tr['limit'] = p['confirmed_limit']
            if tr['limit'] is None and _num(p.get('desired_limit')):
                tr['limit'] = p['desired_limit']
            if _num(p.get('entry_price_cap')):
                tr['cap'] = p['entry_price_cap']
            why = str(p.get('cancel_reason') or '')
            if why and tr.get('cancel_reason') is None:
                tr.update(cancel_reason=why, cancel_at=p.get('cancel_at') or now,
                          attempt=p.get('attempt', 1), signal_id=p.get('signal_id'))
            tr['ack_at'] = p.get('ack_at')
        for oid, tr in list(_TRACKS.items()):
            q = (quotes or {}).get(tr.get('symbol')) or {}      # keep sampling the quote even after the live order is gone
            if (not tr.get('done') and _num(q.get('ask')) and q['ask'] > 0 and now <= tr['sent_at'] + window
                    and (not tr['samples'] or tr['samples'][-1][0] != now)):
                tr['samples'].append((now, float(q['ask'])))
            if tr.get('done'):
                if oid not in live and now > tr['sent_at'] + 120:
                    _TRACKS.pop(oid, None)
                continue
            target = tr.get('cancel_reason') and any(tr['cancel_reason'].startswith(r) for r in TARGET_REASONS)
            if not target:
                if oid not in live:     # filled or cancelled for another reason: nothing to shadow
                    _TRACKS.pop(oid, None)
                continue
            if now < tr['sent_at'] + window:
                continue                # still inside the shadow window: keep sampling
            res = simulate(tr, window, reprice_after)
            rec = {'event': 'fillfix_shadow', 'time': now, 'order_id': oid, 'lane': tr['lane'], 'symbol': tr['symbol'],
                   'signal_id': tr.get('signal_id'), 'attempt': tr.get('attempt'), 'live_cancel_reason': tr['cancel_reason'],
                   'live_cancel_after_s': round(tr['cancel_at'] - tr['sent_at'], 2) if _num(tr.get('cancel_at')) else None,
                   'entry_price_cap': tr.get('cap'), 'window_s': window, 'reprice_after_s': reprice_after,
                   'live_outcome': 'cancelled_by_engine', **res}
            tr['done'] = True
            _write(rec)
    except Exception:
        return