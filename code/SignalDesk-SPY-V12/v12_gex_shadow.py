"""GEX WALL ENTRY SHADOW (2026-12-08; log only).
LOG ONLY: nothing here blocks, delays or changes a live entry, exit, trigger, filter or order, calls the AI, writes engine state
or touches the desk's quote feed. A background daemon thread fetches the free Cboe delayed SPY option chain at startup and about
every 30 minutes (open interest + gamma), works out the dealer-gamma-exposure (GEX) walls, and caches them to
webull_v12_data/gex-levels-YYYY-MM-DD.json. observe() only reads that cache and the desk's own 'buy' / 'sell' events and appends
rows to webull_v12_data/gex-shadow-YYYY-MM-DD.jsonl. Network or parse failures are swallowed (logged once per kind as a row).

Per strike: GEX = gamma * open_interest * 100 * spot^2 * 0.01 (calls +, puts -).
  call wall = strike with the largest call GEX, put wall = strike with the largest |put GEX|,
  flip = strike where cumulative net GEX (low strike -> high) crosses zero, nearest spot.
Primary levels use today's (0DTE) expiry; the 7-day set (all expiries within 7 days) is logged next to them.
would_block = True when buying PUTS with SPY at/just above the put wall (0 <= price - put_wall <= 0.15% of price), or buying CALLS
with SPY at/just below the call wall (0 <= call_wall - price <= 0.15%).
Rows: gex_entry, gex_compare (real_pl, shadow_pl = 0 if flagged else real, delta_vs_live = -(P/L of flagged trades)), gex_levels, gex_error.
Score after the close:  python review_shadows_summary.py [YYYY-MM-DD ...]
Switch: v12_local_rules.SHADOW_GEX_ENABLED (missing = on; False = off at the next start). OFF since 2026-12-13: no entry rows; the
level fetch (gex_levels rows + gex-levels cache) keeps running only while the wall-bounce shadow is on.
"""
import datetime as dt, json, math, os, re, threading, time

LIVE_REACHABLE = False            # never True: there is no order, AI or decision path in this module
KIND = 'gex'
URL = 'https://cdn.cboe.com/api/global/delayed_quotes/options/SPY.json'
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
           'Accept': 'application/json,text/plain,*/*', 'Accept-Language': 'en-US,en;q=0.9',
           'Referer': 'https://www.cboe.com/', 'Origin': 'https://www.cboe.com'}
REFRESH_SECONDS = 1800
NEAR_PCT = 0.15
HORIZON_DAYS = 7
STRIKE_BAND = 0.08                # ignore strikes more than 8% from spot (zero gamma, only noise)
_LOCK = threading.Lock()
_SYM = re.compile(r'^SPY(\d{6})([CP])(\d{8})$')


def _num(x): return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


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
        return bool(getattr(lr, 'SHADOW_GEX_ENABLED', True))
    except Exception:
        return True


def parse_symbol(sym):
    """'SPY261208C00720000' -> (date(2026,12,8), 'CALL', 720.0); None for anything else (e.g. adjusted 'B1SPY...' roots)."""
    m = _SYM.match(str(sym or ''))
    if not m: return None
    try:
        d = dt.datetime.strptime(m.group(1), '%y%m%d').date()
    except ValueError:
        return None
    return d, ('CALL' if m.group(2) == 'C' else 'PUT'), int(m.group(3)) / 1000.0


def _ncdf_pdf(x): return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def bs_gamma(spot, strike, years, iv, rate=0.04):
    """Black-Scholes gamma (same for calls and puts). None if inputs are unusable."""
    try:
        if not (_num(spot) and _num(strike) and _num(years) and _num(iv)) or min(spot, strike, years, iv) <= 0: return None
        if iv > 5: iv = iv / 100.0
        d1 = (math.log(spot / strike) + (rate + 0.5 * iv * iv) * years) / (iv * math.sqrt(years))
        return _ncdf_pdf(d1) / (spot * iv * math.sqrt(years))
    except Exception:
        return None


def _levels(by_strike, spot):
    """by_strike: {strike: [call_gex, put_gex]} (put_gex negative). Returns call/put wall + flip (or None)."""
    if not by_strike: return {'call_wall': None, 'put_wall': None, 'flip': None, 'strikes': 0}
    cw = max(by_strike.items(), key=lambda kv: kv[1][0]); pw = min(by_strike.items(), key=lambda kv: kv[1][1])
    cw_k = cw[0] if cw[1][0] > 0 else None; pw_k = pw[0] if pw[1][1] < 0 else None
    ks = sorted(by_strike); cum = 0.0; prev = None; crossings = []
    for k in ks:
        cum_before = cum; cum += by_strike[k][0] + by_strike[k][1]
        if prev is not None and cum_before != 0 and (cum_before < 0) != (cum < 0):
            crossings.append(prev + (k - prev) * (abs(cum_before) / (abs(cum_before) + abs(cum))) if (abs(cum_before) + abs(cum)) else k)
        prev = k
    flip = min(crossings, key=lambda x: abs(x - spot)) if crossings else None
    basis = 'cumulative' if flip is not None else None
    if flip is None:   # cumulative net GEX never crossed zero (one side dominates): fall back to the nearest per-strike net sign change
        nets = [(k, by_strike[k][0] + by_strike[k][1]) for k in ks if by_strike[k][0] + by_strike[k][1] != 0]
        sc = [(a + b) / 2.0 for (a, x), (b, y) in zip(nets, nets[1:]) if (x < 0) != (y < 0)]
        if sc: flip = min(sc, key=lambda v: abs(v - spot)); basis = 'strike'
    return {'call_wall': cw_k, 'put_wall': pw_k, 'flip': round(flip, 2) if flip is not None else None, 'flip_basis': basis, 'strikes': len(ks),
            'net_gex_total': round(sum(a + b for a, b in by_strike.values()), 0)}


def spot_flip(chain, today, spot, hours_left=None, band=0.03, step=0.25):
    """Spot-repricing gamma flip: the SPY price (within +/-3%) where total dealer GEX of the 0DTE..7-day chain, re-priced with
    Black-Scholes gamma at that price (Cboe iv), crosses zero; nearest spot. None if it never crosses. Never raises."""
    try:
        opts = []
        for o in ((chain or {}).get('data') or {}).get('options') or []:
            p = parse_symbol(o.get('option'))
            if not p: continue
            exp, side, k = p; days = (exp - today).days
            oi, iv = o.get('open_interest'), o.get('iv')
            if days < 0 or days > HORIZON_DAYS or abs(k - spot) > STRIKE_BAND * spot or not _num(oi) or oi <= 0 or not _num(iv) or iv <= 0: continue
            yrs = ((hours_left if (days == 0 and _num(hours_left)) else max(days, 0.25) * 24.0) / 24.0) / 365.0
            opts.append((k, 1 if side == 'CALL' else -1, oi, iv, max(yrs, 0.5 / 24 / 365)))
        if not opts: return None
        def total(s): return sum(sg * (bs_gamma(s, k, y, iv) or 0.0) * oi * 100.0 * s * s * 0.01 for k, sg, oi, iv, y in opts)
        n = int(band * spot / step); grid = [spot + i * step for i in range(-n, n + 1)]; vals = [total(s) for s in grid]
        xs = [a + (b - a) * (abs(va) / (abs(va) + abs(vb))) for (a, va), (b, vb) in zip(zip(grid, vals), zip(grid[1:], vals[1:])) if (va < 0) != (vb < 0) and (abs(va) + abs(vb))]
        return round(min(xs, key=lambda x: abs(x - spot)), 2) if xs else None
    except Exception:
        return None


def compute_levels(chain, today, spot=None, now=None):
    """Pure. chain = Cboe JSON ({'data': {'options': [...], 'current_price': ...}}). today = date. Never raises: returns dict with ok False on failure."""
    out = {'ok': False, 'spot': None, 'today': today.isoformat(), 'zero_dte': None, 'week': None, 'options_used': 0, 'gamma_bs': 0}
    try:
        data = (chain or {}).get('data') or {}
        sp = spot if _num(spot) else data.get('current_price')
        if not _num(sp): sp = data.get('close') if _num(data.get('close')) else data.get('prev_day_close')
        if not _num(sp) or sp <= 0:
            out['why'] = 'no underlying price'; return out
        out['spot'] = round(float(sp), 3)
        sets = {'zero': {}, 'week': {}}; used = bs = 0
        for o in data.get('options') or []:
            p = parse_symbol(o.get('option'))
            if not p: continue
            exp, side, k = p
            days = (exp - today).days
            if days < 0 or days > HORIZON_DAYS or abs(k - sp) > STRIKE_BAND * sp: continue
            oi = o.get('open_interest')
            if not _num(oi) or oi <= 0: continue
            g = o.get('gamma')
            if not _num(g) or g <= 0:
                years = max(days, 0.25) / 365.0
                g = bs_gamma(sp, k, years, o.get('iv'))
                if g is None: continue
                bs += 1
            gex = g * oi * 100.0 * sp * sp * 0.01 * (1 if side == 'CALL' else -1)
            used += 1
            for name in (('zero', 'week') if days == 0 else ('week',)):
                row = sets[name].setdefault(k, [0.0, 0.0]); row[0 if side == 'CALL' else 1] += gex
        out['options_used'] = used; out['gamma_bs'] = bs
        out['zero_dte'] = _levels(sets['zero'], sp); out['week'] = _levels(sets['week'], sp)
        out['iv30'] = data.get('iv30') if _num(data.get('iv30')) else None
        try:
            hl = None
            if _num(now):
                d = dt.datetime.fromtimestamp(now, _et()); hl = max(16 * 60 - (d.hour * 60 + d.minute), 30) / 60.0
            out['flip_spot'] = spot_flip(chain, today, sp, hl)
        except Exception:
            out['flip_spot'] = None
        out['ok'] = bool(used and (out['zero_dte']['call_wall'] is not None or out['week']['call_wall'] is not None))
        if not out['ok']: out['why'] = 'no usable open interest'
    except Exception as exc:
        out['why'] = 'compute error %s' % type(exc).__name__
    return out


def evaluate(side, price, levels, near_pct=NEAR_PCT):
    """Pure. Returns dict with would_block, walls, flip, dist_pct to the relevant wall. Never raises."""
    out = {'would_block': False, 'side': side, 'price': None, 'call_wall': None, 'put_wall': None, 'flip': None, 'wall': None,
           'dist_pct': None, 'basis': None, 'week_call_wall': None, 'week_put_wall': None, 'week_flip': None, 'would_block_week': False, 'why': ''}
    try:
        if side not in ('CALL', 'PUT'): out['why'] = 'no side'; return out
        if not _num(price) or price <= 0: out['why'] = 'no price'; return out
        if not levels or not levels.get('ok'): out['why'] = 'no levels'; return out
        out['price'] = round(price, 3)
        z = levels.get('zero_dte') or {}; w = levels.get('week') or {}
        prim = z if (z.get('call_wall') is not None or z.get('put_wall') is not None) else w
        out['basis'] = '0dte' if prim is z else '7d'
        out.update(call_wall=prim.get('call_wall'), put_wall=prim.get('put_wall'), flip=prim.get('flip'),
                   week_call_wall=w.get('call_wall'), week_put_wall=w.get('put_wall'), week_flip=w.get('flip'))

        def test(lv):
            if side == 'PUT':
                wall = lv.get('put_wall'); d = (price - wall) / price * 100.0 if _num(wall) else None
            else:
                wall = lv.get('call_wall'); d = (wall - price) / price * 100.0 if _num(wall) else None
            return wall, d, bool(_num(d) and -1e-12 <= d <= near_pct)
        wall, d, wb = test(prim); out.update(wall=wall, dist_pct=round(d, 4) if _num(d) else None, would_block=wb)
        out['would_block_week'] = test(w)[2]
        out['why'] = ('%s into %s wall %.2f (%.3f%% away)' % (side, 'put' if side == 'PUT' else 'call', wall, d)) if wb else \
                     ('wall %.2f is %.3f%% away' % (wall, d) if _num(d) else 'no wall')
    except Exception as exc:
        out['why'] = 'eval error %s' % type(exc).__name__
    return out


def fetch_chain(url=URL, timeout=30):
    import urllib.request
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def levels_for_wallbounce():
    """2026-12-13: keep fetching the walls (no gex_entry/gex_compare rows) while the wall-bounce shadow is on, since it reads them."""
    try:
        import v12_local_rules as lr
        return bool(getattr(lr, 'SHADOW_WALLBOUNCE_ENABLED', True))
    except Exception:
        return False


def identity():
    return {'gex': enabled(), 'levels_for_wallbounce': levels_for_wallbounce(), 'source': 'Cboe delayed SPY chain (open interest + gamma)', 'refresh_seconds': REFRESH_SECONDS, 'near_pct': NEAR_PCT,
            'horizon_days': HORIZON_DAYS, 'live_reachable': LIVE_REACHABLE,
            'file': 'webull_v12_data/gex-shadow-YYYY-MM-DD.jsonl', 'levels_file': 'webull_v12_data/gex-levels-YYYY-MM-DD.json',
            'mode': 'shadow (log only; never blocks or changes a live entry)'}


def spot_of(market):
    """Live SPY mid from the desk's in-memory quote, else the last M1 close. Read only."""
    try:
        q = (market or {}).get('spy')
        if isinstance(q, dict):
            b, a = q.get('bid'), q.get('ask')
            if _num(b) and _num(a) and b > 0 and a > 0: return (b + a) / 2.0
            for k in ('mid', 'last', 'price', 'close'):
                if _num(q.get(k)) and q[k] > 0: return float(q[k])
        bars = (market or {}).get('bars') or []
        if bars:
            c = bars[-1].get('close') if isinstance(bars[-1], dict) else None
            if _num(c): return float(c)
    except Exception:
        pass
    return None


class GexShadow:
    def __init__(self, root, market=None, engine=None, clock=time.time, data_dir=None, fetcher=None, autostart=True):
        self.root, self.market, self.engine, self.clock = root, market, engine, clock
        self.data_dir = data_dir or os.path.join(root, 'webull_v12_data')
        self.fetcher = fetcher or fetch_chain
        self.open = {}; self.errors = 0; self.levels = None; self.levels_at = None; self._err_seen = set(); self._stop = threading.Event()
        self.thread = None
        if not enabled() and not levels_for_wallbounce(): return   # 2026-12-13: entry shadow off; levels still fetched for the wall-bounce shadow
        now = clock()
        self.log({'event': 'gex_init', 'time': now, 'time_et': et_text(now), 'shadow': KIND, 'identity': identity()})
        self._load_cache()
        if autostart:
            try:
                self.thread = threading.Thread(target=self._loop, name='gex-shadow', daemon=True); self.thread.start()
            except Exception:
                self.thread = None

    # ---- logging -------------------------------------------------------------
    def log(self, rec):
        try:
            p = os.path.join(self.data_dir, '%s-shadow-%s.jsonl' % (KIND, et_day(rec.get('time') or self.clock())))
            with _LOCK, open(p, 'a', encoding='utf-8') as f: f.write(json.dumps(rec, default=str) + '\n')
        except Exception:
            pass

    def _error(self, kind, detail=''):
        self.errors += 1
        if kind in self._err_seen: return
        self._err_seen.add(kind)
        now = self.clock()
        self.log({'event': 'gex_error', 'time': now, 'time_et': et_text(now), 'kind': kind, 'detail': str(detail)[:200]})
        try:
            with _LOCK, open(os.path.join(self.data_dir, 'errors.log'), 'a', encoding='utf-8') as f:
                f.write('%s gex_shadow %s %s\n' % (dt.datetime.fromtimestamp(now, _et()).isoformat(timespec='seconds'), kind, str(detail)[:200]))
        except Exception:
            pass

    # ---- levels (background thread only) ---------------------------------------
    def _cache_path(self, day): return os.path.join(self.data_dir, 'gex-levels-%s.json' % day)

    def _load_cache(self):
        try:
            now = self.clock()
            with open(self._cache_path(et_day(now)), encoding='utf-8') as f: c = json.load(f)
            if c.get('levels', {}).get('ok') and _num(c.get('fetched_at')) and 0 <= now - c['fetched_at'] < REFRESH_SECONDS:
                self.levels, self.levels_at = c['levels'], c['fetched_at']
        except Exception:
            pass

    def refresh(self):
        """One fetch + compute + cache. Returns True on success. Never raises."""
        try:
            now = self.clock(); day = et_day(now)
            chain = self.fetcher()
            lv = compute_levels(chain, dt.date.fromisoformat(day), now=now)
            if not lv.get('ok'):
                self._error('compute', lv.get('why')); return False
            self.levels, self.levels_at = lv, now
            self._err_seen.discard('fetch'); self._err_seen.discard('compute')
            try:
                with open(self._cache_path(day), 'w', encoding='utf-8') as f:
                    json.dump({'fetched_at': now, 'fetched_et': et_text(now), 'cboe_timestamp': (chain or {}).get('timestamp'), 'levels': lv}, f, indent=1, default=str)
            except Exception as exc:
                self._error('cache_write', type(exc).__name__)
            self.log({'event': 'gex_levels', 'time': now, 'time_et': et_text(now), 'cboe_timestamp': (chain or {}).get('timestamp'),
                      'spot': lv['spot'], 'zero_dte': lv['zero_dte'], 'week': lv['week'], 'options_used': lv['options_used'], 'gamma_bs': lv['gamma_bs'],
                      'iv30': lv.get('iv30'), 'flip_spot': lv.get('flip_spot')})
            return True
        except Exception as exc:
            self._error('fetch', '%s %s' % (type(exc).__name__, exc))
            return False

    def _loop(self):
        try:
            if self.levels is None: self.refresh()
            while not self._stop.wait(REFRESH_SECONDS if self.levels is not None else 300):
                self.refresh()
        except Exception:
            pass

    def stop(self): self._stop.set()

    # ---- the tap -----------------------------------------------------------------
    def observe(self, row):
        try:
            if not isinstance(row, dict): return None
            if not enabled(): return None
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
        price = spot_of(self.market)
        lv = self.levels
        ev = evaluate(side, price, lv)
        self.open[bid_id] = ev
        age = round(now - self.levels_at, 0) if _num(self.levels_at) else None
        self.log({'event': 'gex_entry', 'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'side': side, 'contract': row.get('symbol'),
                  'entry': row.get('entry'), 'spy': ev['price'], 'call_wall': ev['call_wall'], 'put_wall': ev['put_wall'], 'flip': ev['flip'],
                  'wall': ev['wall'], 'dist_to_wall_pct': ev['dist_pct'], 'would_block': ev['would_block'], 'basis': ev['basis'],
                  'week_call_wall': ev['week_call_wall'], 'week_put_wall': ev['week_put_wall'], 'week_flip': ev['week_flip'],
                  'would_block_week': ev['would_block_week'], 'levels_age_s': age, 'why': ev['why']})

    def _on_sell(self, row, now):
        bid_id = row.get('buy_id')
        if bid_id not in self.open: return
        ev = self.open.pop(bid_id)
        gross = row.get('gross')
        if not _num(gross) and _num(row.get('exit')) and _num(row.get('entry')):
            gross = round((row['exit'] - row['entry']) * 100 * (row.get('qty') or 1), 2)
        wb = bool(ev.get('would_block'))
        spl = (0.0 if wb else gross) if _num(gross) else None
        self.log({'event': 'gex_compare', 'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'side': row.get('side'),
                  'contract': row.get('symbol'), 'would_block': wb, 'real_pl': gross, 'shadow_pl': spl,
                  'delta_vs_live': round(spl - gross, 2) if _num(spl) and _num(gross) else None,
                  'real_reason': str(row.get('reason') or row.get('exit_reason') or ''), 'wall': ev.get('wall'),
                  'dist_to_wall_pct': ev.get('dist_pct'), 'why': ev.get('why')})
