"""V12 LOCAL AI decision bridge (2026-11-20, owner: free local AI only, no paid calls).

LocalWorker has the same interface as v11_ai_worker.Worker (submit/poll/close/active/
blocked_until/held/transport_failures) but asks local Ollama (qwen3:4b-instruct) and
returns a V11-AI-PAPER-4 decision that v11_ai_policy.validate accepts.

Flat:  ENTER only when gate-v1 (code triggers, no conflict, not stretched, no RSI extreme)
       AND the 0.8 M1-ATR anti-chase gate AND the local model (same side, conf>=60) agree.
       Gate says no -> WAIT with no model call. Ollama down/invalid -> no entry.
Held:  HOLD by default (host exits manage: broker estop, structure/session, trail 20/15,
       profit lock). The model is only asked when a reversal signal is present, and a
       local EXIT is honoured only then.
Prompt/indicator code below is copied verbatim from SignalDesk-Local-Shadow-V12/shadow.py.
Never calls OpenAI; the only network target is OLLAMA (127.0.0.1).
"""
import copy, datetime as dt, json, os, queue, re, statistics, threading, time, urllib.request
from v12_ai_provider import OLLAMA_URL as OLLAMA, LOCAL_MODEL as MODEL

KEEP_ALIVE = "8h"
OLLAMA_TIMEOUT = 13.0      # 2026-12-10 (was 11.0): CPU-only PCs take 9-13 s per reply. The engine still discards replies older than 15 s after capture, so 13 s is the practical maximum.
MIN_CONF = 60
REV_PULL_ATR = 1.0         # local EXIT needs >= 1.0 M1-ATR pullback off the best since entry ...
REV_FLAGS = ('live_spy_through_m1_ema9_against', 'last_m1_bar_closed_beyond_prior_bar_against')  # ... plus one of these
UP = ("NEW DAY HIGH", "breaking 15-min high", "momentum burst UP", "CLOSED above VWAP", "crossing above VWAP")
DN = ("NEW DAY LOW", "breaking 15-min low", "momentum burst DOWN", "CLOSED below VWAP", "crossing below VWAP")
LANES = ('0DTE', 'NEXT')
_LOG_LOCK = threading.Lock()

def hm(ts): return dt.datetime.fromtimestamp(ts).strftime("%H:%M")

# ---- copied from shadow.py: indicators, signals, prompt, ask_model, anti_chase ----
def ema(vals, n):
    k = 2 / (n + 1); out = []; e = None
    for v in vals:
        e = v if e is None else v * k + e * (1 - k); out.append(e)
    return out

def rsi(closes, n=14):
    if len(closes) < n + 1: return [None] * len(closes)
    out = [None] * len(closes); g = l = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]; g += max(d, 0); l += max(-d, 0)
    g /= n; l /= n
    out[n] = 100 - 100 / (1 + g / l) if l else 100.0
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        g = (g * (n - 1) + max(d, 0)) / n; l = (l * (n - 1) + max(-d, 0)) / n
        out[i] = 100 - 100 / (1 + g / l) if l else 100.0
    return out

def atr(bars, n=14):
    trs = []
    for i, b in enumerate(bars):
        pc = bars[i - 1]["close"] if i else b["close"]
        trs.append(max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc)))
    a = None; out = []
    for i, t in enumerate(trs):
        a = t if a is None else (a * (n - 1) + t) / n; out.append(a)
    return out

def macd_hist(closes):
    m = [a - b for a, b in zip(ema(closes, 12), ema(closes, 26))]
    s = ema(m, 9)
    return [a - b for a, b in zip(m, s)]

def agg(bars, sec):
    out = {}
    for b in bars:
        k = int(b["ts"] // sec * sec)
        if k not in out: out[k] = dict(ts=k, open=b["open"], high=b["high"], low=b["low"], close=b["close"], volume=b["volume"])
        else:
            o = out[k]; o["high"] = max(o["high"], b["high"]); o["low"] = min(o["low"], b["low"]); o["close"] = b["close"]; o["volume"] += b["volume"]
    return [out[k] for k in sorted(out)]

def tf_block(name, bars, nshow):
    c = [b["close"] for b in bars]
    if len(c) < 30: return f"{name}: warming up ({len(c)} bars)"
    e9, e21, r, mh, a = ema(c, 9)[-1], ema(c, 21)[-1], rsi(c)[-1], macd_hist(c), atr(bars)[-1]
    vol = [b["volume"] for b in bars]; vavg = statistics.mean(vol[-21:-1]) or 1
    rows = " | ".join(f"{hm(b['ts'])} {b['open']:.2f}/{b['high']:.2f}/{b['low']:.2f}/{b['close']:.2f} v{b['volume']/vavg:.1f}x" for b in bars[-nshow:])
    return (f"{name}: EMA9 {e9:.2f} EMA21 {e21:.2f} RSI {r:.0f} ATR {a:.2f} MACDhist last4 "
            + ",".join(f"{x:+.3f}" for x in mh[-4:]) + f"\n{name} bars (time O/H/L/C vol-vs-avg, oldest->newest): {rows}")

SYSTEM = (
"You are a fast SPY 0DTE options scalper watching the live chart for <OWNER_NAME>. Style: catch fast moves EARLY in either "
"direction and get out when they stall. Best entries: a decisive break or reclaim of VWAP, the day high/low, or the "
"opening range, or a sharp 1-minute momentum burst with rising volume, especially a reversal off VWAP or the day "
"high/low confirmed on the 1-minute chart. Use the indicators (EMA9/EMA21, RSI, MACD histogram slope, ATR, volume). "
"Do NOT chase a move that is already stretched: e.g. buying puts right at a fresh session low after a big drop "
"(RSI<30, far below VWAP, several ATR extended) or calls at a stretched high usually gets stopped on the snap-back; "
"in that case WAIT or consider the reversal side only if the reversal is confirmed. In chop with no level being "
"broken, WAIT. If a position is held, answer EXIT when momentum stalls or turns against it (bank the gain), else WAIT "
"(= hold). Levels: entry_spy = SPY price to enter at, stop_spy = SPY level that proves you wrong (beyond the "
"broken level/last swing), target_spy = realistic next level. Use 0 for levels when action is WAIT. "
"Reply with JSON only, keys in this order: reason (under 20 words, cite the exact level/indicator numbers given; "
"do not invent levels), action, confidence (1-100, how strong the setup is), entry_spy, stop_spy, target_spy. For ENTER_CALL the "
"stop must be below price and target above; for ENTER_PUT the reverse."
)
SCHEMA = {"type": "object", "properties": {
    "reason": {"type": "string"},
    "action": {"type": "string", "enum": ["ENTER_CALL", "ENTER_PUT", "WAIT", "EXIT"]},
    "confidence": {"type": "integer", "minimum": 1, "maximum": 100},
    "entry_spy": {"type": "number"}, "stop_spy": {"type": "number"}, "target_spy": {"type": "number"}},
    "required": ["reason", "action", "confidence", "entry_spy", "stop_spy", "target_spy"]}

STRETCH_ATR = 4.0           # STRETCHED = |price - VWAP| >= 4 x yardstick ...
STRETCH_MIN_POINTS = 3.0    # HNI-45: ... where yardstick = max(M1 ATR, M5 ATR, STRETCH_MIN_POINTS / STRETCH_ATR) (was M1 ATR only:
                            # ~1.1-1.3 pts on Dec 3, so every trend leg read STRETCHED)
BREAKOUT_STANDDOWN = True   # HNI-45: STRETCHED / RSI-extreme vetoes stand down on a TRUE session high (CALL) / low (PUT) break
                            # with momentum (burst >= 1.5 M1-ATR over ~3 min, or M5 EMA9/21 aligned) - the runner case.

def stretch_yard(allm1):
    a1 = atr(allm1)[-1] if allm1 else None
    m5 = agg(allm1, 300) if allm1 else []
    a5 = atr(m5)[-1] if len(m5) >= 15 else None
    return max([x for x in (a1, a5, STRETCH_MIN_POINTS / STRETCH_ATR) if _num(x)] or [0.3])

def session_extremes(packet):
    """TRUE session high/low from the packet's session levels (all completed RTH M1 bars), else (None, None)."""
    lv = ((packet or {}).get('context') or {}).get('levels') or {}
    hi = (lv.get('session:high') or {}).get('price'); lo = (lv.get('session:low') or {}).get('price')
    return (float(hi) if _num(hi) else None, float(lo) if _num(lo) else None)

def signals(today, allm1, price, sess=None):
    """Code-computed facts so the small model doesn't have to derive them (it still decides).
    sess = (true session high, true session low) of COMPLETED bars; when given, NEW DAY HIGH/LOW use it (HNI-45:
    the packet's M1 frame is only the last 90 bars, so 'day' used to mean '90-minute')."""
    c = [b["close"] for b in allm1]; a1 = atr(allm1)[-1] or 0.3
    e9, e21 = ema(c, 9), ema(c, 21); r = rsi(c)[-1] or 50; mh = macd_hist(c)
    last, prev = today[-1], today[-2] if len(today) > 1 else today[-1]
    vwap = last.get("vwap") or price; S = []
    side = lambda x: "above" if x > vwap else "below"
    if side(prev["close"]) != side(last["close"]): S.append(f"last 1m bar CLOSED {side(last['close'])} VWAP (fresh cross)")
    if side(price) != side(last["close"]): S.append(f"price crossing {side(price)} VWAP right now")
    hi_prior = max(b["high"] for b in today[:-1]) if len(today) > 1 else last["high"]
    lo_prior = min(b["low"] for b in today[:-1]) if len(today) > 1 else last["low"]
    # True session extremes before the last completed bar: if the session high/low is above/below the last bar it came from
    # an earlier bar (maybe older than the 90-bar frame); if the last bar set it, the frame's prior extreme stands.
    if sess and _num(sess[0]) and sess[0] > last["high"] + 1e-9: hi_prior = max(hi_prior, sess[0])
    if sess and _num(sess[1]) and sess[1] < last["low"] - 1e-9: lo_prior = min(lo_prior, sess[1])
    if price > hi_prior: S.append("NEW DAY HIGH being made now")
    if price < lo_prior: S.append("NEW DAY LOW being made now")
    w = today[-16:-1] if len(today) > 16 else today[:-1]
    if w:
        h15, l15 = max(b["high"] for b in w), min(b["low"] for b in w)
        if price > h15: S.append(f"breaking 15-min high {h15:.2f}")
        if price < l15: S.append(f"breaking 15-min low {l15:.2f}")
    m3 = (price - today[-3]["close"]) / a1 if len(today) >= 3 else 0
    if abs(m3) >= 1.5: S.append(f"momentum burst {'UP' if m3>0 else 'DOWN'} {m3:+.1f} ATR over ~3 min")
    yard = stretch_yard(allm1) if sess is not None else a1     # sess given = HNI-45 live path; None = legacy/replay shape
    vx = (price - vwap) / yard
    if abs(vx) >= STRETCH_ATR: S.append(f"STRETCHED {vx:+.1f} ATR from VWAP")
    if r >= 75: S.append(f"M1 RSI {r:.0f} overbought")
    if r <= 25: S.append(f"M1 RSI {r:.0f} oversold")
    if (e9[-1] > e21[-1]) != (e9[-4] > e21[-4]): S.append(f"M1 EMA9 crossed {'above' if e9[-1]>e21[-1] else 'below'} EMA21 in last 3 bars")
    if mh[-1] * mh[-3] < 0: S.append(f"M1 MACD histogram flipped {'positive' if mh[-1]>0 else 'negative'}")
    rec = today[-10:]
    lo10 = min(b["low"] for b in rec); hi10 = max(b["high"] for b in rec)
    dlo = min(b["low"] for b in today); dhi = max(b["high"] for b in today)
    if sess and _num(sess[1]): dlo = min(dlo, sess[1])
    if sess and _num(sess[0]): dhi = max(dhi, sess[0])
    if lo10 <= dlo + 0.01 and (price - lo10) / a1 >= 1.5: S.append(f"bouncing {price-lo10:+.2f} off the day low {lo10:.2f} set in last 10 min")
    if hi10 >= dhi - 0.01 and (hi10 - price) / a1 >= 1.5: S.append(f"pulling back {price-hi10:+.2f} off the day high {hi10:.2f} set in last 10 min")
    return "; ".join(S) if S else "none (no level being broken, no burst)"


def pos_text(symbol, entry_px, entry_spy, entry_ts, price, opt_bid=None, side=None):
    if side not in ("PUT", "CALL"):
        side = "PUT" if symbol and len(symbol) >= 9 and symbol[-9] == "P" else "CALL"
    good = "falls" if side == "PUT" else "rises"
    bad = "rises" if side == "PUT" else "falls"
    mv = price - entry_spy if entry_spy else 0
    fav = -mv if side == "PUT" else mv
    t = (f"HOLDING LONG {side} {symbol} (profits when SPY {good}; loses when SPY {bad}), "
         f"bought ${entry_px} at {hm(entry_ts) if entry_ts else '?'} with SPY {entry_spy:.2f}; "
         f"SPY now {price:.2f} = {fav:+.2f} in the trade's favor.")
    if opt_bid is not None and _num(opt_bid) and _num(entry_px):
        vs = "IN PROFIT" if opt_bid >= entry_px else "AT A LOSS (bid is below entry — do not say profit is realized)"
        t += f" Option bid now ${opt_bid:.2f} vs entry ${float(entry_px):.2f} — {vs}."
    elif opt_bid:
        t += f" Option bid now ${opt_bid}."
    if side == "PUT":
        t += (" RULES FOR THIS LONG PUT: bearish continuation (SPY falling, below VWAP, EMA9 below EMA21, "
              "low RSI) is IN YOUR FAVOR — answer WAIT (hold). Answer EXIT only when SPY has genuinely "
              "turned UP against the put (bounce/reclaim of a low, live SPY back up through EMA9 or VWAP, "
              "or a clear upward reversal). Never say 'profit realized' when the option bid is below the entry price.")
    else:
        t += (" RULES FOR THIS LONG CALL: bullish continuation (SPY rising, above VWAP, EMA9 above EMA21, "
              "firm RSI) is IN YOUR FAVOR — answer WAIT (hold). Answer EXIT only when SPY has genuinely "
              "turned DOWN against the call (rejection/fade of a high, live SPY back down through EMA9 or VWAP, "
              "or a clear downward reversal). Never say 'profit realized' when the option bid is below the entry price.")
    return t + " Decide EXIT or WAIT (= keep holding). Do not answer ENTER."

# ---------------- snapshot ----------------
def build_prompt(today, warm, now_ts, price, bid, ask, forming, pos, sess=None):
    """today: completed M1 bars today (with vwap); warm: prior-day bars for indicator warmup.
    sess: (true session high, low) - the frame holds only the last 90 M1 bars (HNI-45)."""
    allm1 = warm + today
    last = today[-1]; vwap = last.get("vwap") or price
    a1 = atr(allm1)[-1]
    hi = max(b["high"] for b in today); lo = min(b["low"] for b in today)
    hi_t = hm(max(today, key=lambda b: b["high"])["ts"]); lo_t = hm(min(today, key=lambda b: b["low"])["ts"])
    if sess and _num(sess[0]) and sess[0] > hi + 1e-9: hi, hi_t = sess[0], "earlier"
    if sess and _num(sess[1]) and sess[1] < lo - 1e-9: lo, lo_t = sess[1], "earlier"
    orb = [b for b in today if b["ts"] < today[0]["ts"] + 900]
    orh, orl = max(b["high"] for b in orb), min(b["low"] for b in orb)
    def chg(n):
        return price - today[-n]["close"] if len(today) >= n else price - today[0]["open"]
    lines = [
        f"TIME {dt.datetime.fromtimestamp(now_ts).strftime('%H:%M:%S')} ET. SPY {price:.2f} (bid {bid:.2f} ask {ask:.2f}).",
        f"VWAP {vwap:.2f} (price {price-vwap:+.2f}, {((price-vwap)/a1 if a1 else 0):+.1f} M1-ATR). Day high {hi:.2f} @{hi_t} (price {price-hi:+.2f}), day low {lo:.2f} @{lo_t} (price {price-lo:+.2f}). " + (f"Open {today[0]['open']:.2f}. Opening range {orl:.2f}-{orh:.2f}." if dt.datetime.fromtimestamp(today[0]["ts"]).strftime("%H:%M") == "09:30" else f"Chart window starts {hm(today[0]['ts'])}."),
    ]
    if warm: lines.append(f"Prior day close {warm[-1]['close']:.2f}.")
    lines.append(f"Change to now: 1m {chg(1):+.2f}, 3m {chg(3):+.2f}, 5m {chg(5):+.2f}, 15m {chg(15):+.2f}, 30m {chg(30):+.2f}.")
    lines.append("SIGNALS: " + signals(today, allm1, price, sess))
    if forming: lines.append(f"Current minute so far (live quotes): open {forming[0]:.2f} high {forming[1]:.2f} low {forming[2]:.2f} now {price:.2f}.")
    lines.append(tf_block("M1", allm1, 6))
    m5 = agg(allm1, 300)
    lines.append(tf_block("M5", m5, 6))
    lines.append("POSITION: " + (pos if pos else "flat (decide ENTER_CALL, ENTER_PUT or WAIT)."))
    return "\n".join(lines)

def ask_model(model, prompt, timeout=150):
    body = {"model": model, "stream": False, "think": False, "format": SCHEMA, "keep_alive": KEEP_ALIVE,
            "options": {"temperature": 0.2, "num_ctx": 3072, "num_predict": 220},
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]}
    req = urllib.request.Request(OLLAMA + "/api/chat", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r: res = json.loads(r.read())
    lat = time.time() - t0
    txt = res.get("message", {}).get("content", "")
    try: out = json.loads(txt); ok = out.get("action") in SCHEMA["properties"]["action"]["enum"]
    except Exception: out, ok = {"raw": txt[:300]}, False
    return out, ok, lat, res.get("prompt_eval_count"), res.get("eval_count")

def anti_chase(today, warm, price, side, recent_quotes=()):
    """Log-only anti-chase gate: block a PUT if SPY already bounced >= 0.8 M1-ATR off the 15-min low
    (CALL: pulled back >= 0.8 ATR off the 15-min high)."""
    if len(today) < 3: return {"block": False, "why": "warming up"}
    a1 = atr(warm + today)[-1] or 0.4; w = today[-15:]
    qs = [q for q in recent_quotes]
    if side == "PUT":
        lo = min([b["low"] for b in w] + qs + [price]); d = (price - lo) / a1
        return {"block": d >= 0.8, "dist_atr": round(d, 2), "ext15": round(lo, 2), "atr": round(a1, 2), "side": side}
    hi = max([b["high"] for b in w] + qs + [price]); d = (hi - price) / a1
    return {"block": d >= 0.8, "dist_atr": round(d, 2), "ext15": round(hi, 2), "atr": round(a1, 2), "side": side}


# ---------------- V12 bridge ----------------
def _num(x): return isinstance(x, (int, float)) and not isinstance(x, bool)

_PROFIT_CLAIM = re.compile(r"profit realized|lock profit|taking profit|bank(?:ing)? the (?:gain|profit)", re.I)
_NO_REVERSAL = re.compile(r"reversal not confirmed|\bno reversal\b|no reversal signal", re.I)
_PUT_ADVERSE = re.compile(r"\bbounc|\breclaim|\brebound|\bturned up\b|\bturning up\b|\bclosed above\b|\bcrossed above\b|\bthrough m1 ema9\b|\brejected at\b|\breversal confirmed\b|\bagainst the put\b|\bprice now\b", re.I)
_PUT_BEARISH = re.compile(r"ema9 crossed below|ema9 below ema21|momentum burst down|vwap.{0,24}broken|bearish continuation|price below vwap", re.I)
_CALL_ADVERSE = re.compile(r"\bbounc|\breject|\bfad(?:e|ed|ing)\b|\bturned down\b|\bturning down\b|\bclosed below\b|\bcrossed below\b|\bthrough m1 ema9\b|\breversal confirmed\b|\bagainst the call\b|\bmomentum burst down\b", re.I)
_CALL_BULLISH = re.compile(r"ema9 crossed above|ema9 above ema21|momentum burst up|breaking (?:day |15-min )?high|bullish continuation|price above vwap", re.I)

def honor_local_exit(side, reason, bid, entry):
    """Return (ok, why). ok=False means keep HOLD despite a model EXIT."""
    text = str(reason or "")
    red = _num(bid) and _num(entry) and bid < entry - 1e-9
    if _NO_REVERSAL.search(text):
        return False, "model said reversal not confirmed"
    if red and _PROFIT_CLAIM.search(text):
        return False, "claimed profit while bid below entry"
    if side == "PUT" and red and _PUT_BEARISH.search(text) and not _PUT_ADVERSE.search(text):
        return False, "bearish continuation cited on a red PUT"
    if side == "CALL" and red and _CALL_BULLISH.search(text) and not _CALL_ADVERSE.search(text):
        return False, "bullish continuation cited on a red CALL"
    return True, ""

def tf_bias(bars):
    """EMA9/EMA21 trend + RSI for a completed bar series, or None if not ready."""
    closes = [b["close"] for b in (bars or []) if _num((b or {}).get("close"))]
    if len(closes) < 21:
        return None
    e9, e21 = ema(closes, 9)[-1], ema(closes, 21)[-1]
    r = rsi(closes)[-1]
    if not _num(e9) or not _num(e21):
        return None
    trend = "bull" if e9 > e21 else "bear" if e9 < e21 else "flat"
    return {"trend": trend, "ema9": e9, "ema21": e21, "rsi": r}

def tf_biases(today, warm):
    allm1 = list(warm or []) + list(today or [])
    return tf_bias(agg(allm1, 300)), tf_bias(agg(allm1, 900))

def still_extended_veto(side, price, vwap, m5, m15):
    """Block a fade only when the higher timeframes are still extended. Missing data -> allow."""
    if side not in ("PUT", "CALL") or not _num(price) or not _num(vwap):
        return ""
    if not m5 or not m15 or m5.get("trend") not in ("bull", "bear") or m15.get("trend") not in ("bull", "bear"):
        return ""
    if not _num(m5.get("rsi")):
        return ""
    if side == "PUT" and m5["trend"] == "bull" and m15["trend"] == "bull" and price > vwap and m5["rsi"] >= 65:
        return "counter-trend: PUT vs still-extended bullish M5/M15 (price above VWAP, M5 RSI %.0f)" % m5["rsi"]
    if side == "CALL" and m5["trend"] == "bear" and m15["trend"] == "bear" and price < vwap and m5["rsi"] <= 35:
        return "counter-trend: CALL vs still-extended bearish M5/M15 (price below VWAP, M5 RSI %.0f)" % m5["rsi"]
    return ""


def packet_bars(packet):
    """(today, warm) M1 bars from the packet's completed M1 frame, in shadow.py's shape."""
    day = packet['session']['day']; vw = (packet.get('vwap') or {}).get('value')
    rows = []
    for b in ((packet.get('context') or {}).get('frames') or {}).get('M1', {}).get('bars') or []:
        if not all(_num(b.get(k)) for k in ('ts', 'open', 'high', 'low', 'close')): continue
        r = {k: float(b[k]) for k in ('ts', 'open', 'high', 'low', 'close')}; r['volume'] = float(b.get('volume') or 0)
        if _num(b.get('vwap')): r['vwap'] = float(b['vwap'])
        rows.append(r)
    rows.sort(key=lambda r: r['ts'])
    today = [r for r in rows if dt.datetime.fromtimestamp(r['ts']).date().isoformat() == day]
    warm = [r for r in rows if dt.datetime.fromtimestamp(r['ts']).date().isoformat() < day]
    if today and _num(vw) and 'vwap' not in today[-1]: today[-1]['vwap'] = float(vw)
    return today, warm

def breakout_momentum(sig, side, m5):
    """HNI-45: TRUE session high (CALL) / low (PUT) being broken now, with momentum the same way."""
    if side == 'CALL' and 'NEW DAY HIGH' in sig:
        return 'momentum burst UP' in sig or bool(m5 and m5.get('trend') == 'bull')
    if side == 'PUT' and 'NEW DAY LOW' in sig:
        return 'momentum burst DOWN' in sig or bool(m5 and m5.get('trend') == 'bear')
    return False

def counter_trend_reason(side, sig, price, vwap, day):
    """HNI-45: on a TREND day a fade needs a TRUE session break its way or SPY already on its side of VWAP."""
    if not day or day.get('day_type') != 'trend' or day.get('trend_dir') not in ('up', 'down') or not _num(vwap):
        return ''
    if side == 'PUT' and day['trend_dir'] == 'up' and price >= vwap and 'NEW DAY LOW' not in sig:
        return 'counter-trend PUT on an up-trend day: needs a true day-low break or SPY below VWAP %.2f' % vwap
    if side == 'CALL' and day['trend_dir'] == 'down' and price <= vwap and 'NEW DAY HIGH' not in sig:
        return 'counter-trend CALL on a down-trend day: needs a true day-high break or SPY above VWAP %.2f' % vwap
    return ''

def gate_v1(today, warm, price, sess=None, day=None):
    """locallab/entrylab.py gate (GATE='v1') incl. the 0.8 ATR anti-chase gate. (side|None, info).
    sess=(true session high, low) and day=v12_local_rules.day_state() switch on the HNI-45 behaviour; both None = legacy."""
    if len(today) < 5: return None, {'why': 'warming up (%d M1 bars today)' % len(today)}
    sig = signals(today, warm + today, price, sess)
    up = any(k in sig for k in UP); dn = any(k in sig for k in DN)
    if up == dn: return None, {'sig': sig, 'why': 'no/conflicting trigger'}
    side = 'CALL' if up else 'PUT'
    live = sess is not None
    m5 = m15 = None
    if live: m5, m15 = tf_biases(today, warm)
    stand = bool(live and BREAKOUT_STANDDOWN and breakout_momentum(sig, side, m5))
    if 'STRETCHED' in sig and not stand: return None, {'sig': sig, 'why': 'stretched >%g ATR from VWAP' % STRETCH_ATR}
    if ((side == 'PUT' and 'oversold' in sig) or (side == 'CALL' and 'overbought' in sig)) and not stand: return None, {'sig': sig, 'why': 'RSI extreme in trade direction'}
    if live:
        try:
            import v12_local_rules as _LR
            guard = getattr(_LR, 'COUNTER_TREND_GUARD_ENABLED', False)
        except Exception:
            guard = False
        ct = counter_trend_reason(side, sig, price, today[-1].get('vwap'), day) if guard else ''
        if ct: return None, {'sig': sig, 'why': ct, 'day': day}
    ac = anti_chase(today, warm, price, side, [price])
    if ac.get('block'): return None, {'sig': sig, 'why': 'anti-chase %s ATR off 15-min extreme' % ac.get('dist_atr'), 'ac': ac}
    vw = today[-1].get('vwap') if today else None
    if m5 is None and m15 is None: m5, m15 = tf_biases(today, warm)
    filt = still_extended_veto(side, price, vw, m5, m15)
    if filt:
        return None, {'sig': sig, 'why': filt, 'ac': ac, 'filter': filt, 'm5': m5, 'm15': m15}
    out = {'sig': sig, 'ac': ac, 'filter': '', 'm5': m5, 'm15': m15}
    if stand: out['standdown'] = 'stretch/RSI vetoes stood down: true session %s break with momentum' % ('high' if side == 'CALL' else 'low')
    return side, out

def reversal_backed(evidence):
    ev = evidence or {}; flags = ev.get('momentum_fade_flags') or []
    pull = ev.get('pullback_in_m1_atr')
    return _num(pull) and pull >= REV_PULL_ATR and any(f in flags for f in REV_FLAGS)

def _row(lane, action='WAIT', reason='No qualifying setup', **kw):
    r = {'lane': lane, 'action': action, 'symbol': '', 'position_id': '', 'structure_id': '', 'stop_level_id': '',
         'stop_spy': 0, 'entry_low': 0, 'entry_high': 0, 'reason': (reason or action)[:80]}
    r.update(kw); return r

def _hold(lane, p, reason='Host-managed hold'):
    return _row(lane, 'HOLD', reason, symbol=p['symbol'], position_id=p['buy_id'])

def pick_contract(packet, side, mid):
    best = None
    for sym, c in (packet.get('candidates') or {}).items():
        k = c.get('contract') or {}; q = c.get('quote') or {}
        if c.get('lane') != '0DTE' or k.get('option_type') != side or not _num(q.get('ask')) or q['ask'] <= 0: continue
        try: strike = float(k.get('strike_price'))
        except (TypeError, ValueError): continue
        key = (abs(strike - mid), q['ask'])
        if best is None or key < best[0]: best = (key, sym)
    return best[1] if best else None

def pick_stop(packet, side, entry_low, entry_high, a1):
    """Supplied structure level on the loss side; stop = level -/+ .05 (validator rule).
    Prefer the nearest level at least 0.5 M1-ATR away, within 3 ATR."""
    kind = 'low' if side == 'CALL' else 'high'; sign = 1 if side == 'CALL' else -1
    boundary = entry_low if side == 'CALL' else entry_high; cands = []
    for lid, lv in ((packet.get('context') or {}).get('levels') or {}).items():
        if lv.get('kind') != kind or not _num(lv.get('price')): continue
        stop = lv['price'] + (-.05 if side == 'CALL' else .05)
        dist = sign * (boundary - stop)
        if dist <= 0.02 or dist > 3 * a1: continue
        cands.append((dist < 0.5 * a1, dist, lid, stop))
    if not cands: return None
    cands.sort(); _, _, lid, stop = cands[0]
    return lid, stop

def decide(packet, ask=None, now=time.time):
    """Returns (decision, meta). Raises only for Ollama failures on a flat gate-pass (=> no entry)."""
    ask = ask or ask_model
    sid = packet['snapshot_id']; spy = packet['spy']; mid = (spy['bid'] + spy['ask']) / 2
    lanes = packet['lanes']; rows = {n: _row(n) for n in LANES}; meta = {'provider': 'local', 'model': MODEL, 'mid': round(mid, 3)}
    today, warm = packet_bars(packet)
    held = [n for n in LANES if (lanes.get(n) or {}).get('position')]
    if held:
        meta['mode'] = 'held'
        for n in held: rows[n] = _hold(n, lanes[n]['position'])
        for n in held:
            p = lanes[n]['position']; ev = ((lanes[n].get('management_evidence') or {}).get('exit_evidence')) or {}
            if not reversal_backed(ev): meta.setdefault('lanes', {})[n] = 'hold (no reversal signal; host exits manage)'; continue
            if not today: continue
            q = lanes[n].get('quote') or {}
            side = p.get('side') if p.get('side') in ('PUT', 'CALL') else ('PUT' if str(p.get('symbol') or '')[-9:-8] == 'P' else 'CALL')
            pos = pos_text(p['symbol'], p.get('entry'), _entry_spy(p, mid, today), p.get('entry_time') or p.get('time'), mid, q.get('bid'), side=side)
            try:
                call, ok, lat, *_ = ask(MODEL, build_prompt(today, warm, now(), mid, spy['bid'], spy['ask'], None, pos, session_extremes(packet)), timeout=OLLAMA_TIMEOUT)
            except Exception as ex:
                meta.setdefault('lanes', {})[n] = 'hold (local AI unavailable: %s)' % type(ex).__name__; continue
            meta['latency'] = round(lat or 0, 2); meta['model_out'] = call
            if ok and call.get('action') == 'EXIT':
                allow, reject = honor_local_exit(side, call.get('reason'), q.get('bid'), p.get('entry'))
                if allow:
                    rows[n] = _row(n, 'EXIT', 'Local EXIT + reversal: ' + str(call.get('reason') or '')[:50], symbol=p['symbol'], position_id=p['buy_id'])
                    meta.setdefault('lanes', {})[n] = 'EXIT honoured (reversal %s ATR, %s)' % (ev.get('pullback_in_m1_atr'), ev.get('momentum_fade_flags'))
                else:
                    meta.setdefault('lanes', {})[n] = 'hold (EXIT rejected: %s)' % reject
                    meta['exit_rejected'] = reject
            else: meta.setdefault('lanes', {})[n] = 'hold (reversal present, model said %s)' % call.get('action')
        return _decision(sid, rows), meta
    meta['mode'] = 'flat'
    if any((lanes.get(n) or {}).get('pending') for n in LANES): meta['why'] = 'pending order'; return _decision(sid, rows), meta
    sess = session_extremes(packet)
    try:
        import v12_local_rules as _LR; day = _LR.day_state(now())
    except Exception:
        day = {}
    side, info = gate_v1(today, warm, mid, sess, day); meta['gate'] = info
    if not side: meta['why'] = 'gate-v1: ' + info.get('why', ''); return _decision(sid, rows), meta
    call, ok, lat, *_ = ask(MODEL, build_prompt(today, warm, now(), mid, spy['bid'], spy['ask'], None, None, sess), timeout=OLLAMA_TIMEOUT)
    meta['latency'] = round(lat or 0, 2); meta['model_out'] = call; meta['gate_side'] = side
    if not ok: raise ValueError('Local model output invalid')
    if call.get('action') != 'ENTER_' + side or not _num(call.get('confidence')) or call['confidence'] < MIN_CONF:
        meta['why'] = 'gate %s but local said %s (conf %s)' % (side, call.get('action'), call.get('confidence')); return _decision(sid, rows), meta
    a1 = atr(warm + today)[-1] or 0.4
    lo, hi = round(mid - .08, 2), round(mid + .08, 2)
    sym = pick_contract(packet, side, mid); st = pick_stop(packet, side, lo, hi, a1)
    if not sym or not st: meta['why'] = 'agree %s but no %s' % (side, 'contract' if not sym else 'loss-side structure level'); return _decision(sid, rows), meta
    lid, stop = st
    rows['0DTE'] = _row('0DTE', 'ENTER', 'Local+gate %s: %s' % (side, str(call.get('reason') or '')[:55]), symbol=sym, structure_id=lid,
                        stop_level_id=lid, stop_spy=round(stop, 6), entry_low=lo, entry_high=hi)
    meta['why'] = 'ENTER %s %s stop %.2f (%s)' % (side, sym, stop, lid)
    return _decision(sid, rows), meta

def _entry_spy(p, mid, today=()):
    for k in ('entry_spy', 'spy_entry', 'underlying_entry'):
        if _num(p.get(k)): return p[k]
    t = p.get('entry_time') or p.get('time')
    if _num(t):
        for b in today:
            if b['ts'] <= t < b['ts'] + 60: return b['close']
    return mid

def _decision(sid, rows):
    return {'snapshot_id': sid, 'regime': 'UNCERTAIN', 'decisions': [rows[n] for n in LANES]}

def _safe_default(packet):
    rows = {n: (_hold(n, l['position']) if (l := packet['lanes'].get(n) or {}).get('position') else _row(n)) for n in LANES}
    return _decision(packet['snapshot_id'], rows)

def log_line(root, rec):
    if not root: return
    try:
        p = os.path.join(root, 'webull_v12_data', 'local-ai-%s.jsonl' % dt.date.today().isoformat())
        with _LOG_LOCK, open(p, 'a', encoding='utf-8') as f: f.write(json.dumps(rec, default=str) + '\n')
    except OSError: pass

def decide_result(packet, ask=None, root=None):
    t0 = time.monotonic(); sid = packet['snapshot_id']
    from v11_ai_policy import validate
    try:
        decision, meta = decide(packet, ask)
    except Exception as ex:
        r = {'ok': False, 'snapshot_id': sid, 'error': 'Local AI unavailable (%s): no entry' % type(ex).__name__,
             'backoff': 5, 'retryable_transport': False, 'latency_seconds': time.monotonic() - t0, 'usage': None}
        log_line(root, {'event': 'local_ai', 'time': time.time(), 'snapshot_id': sid, 'ok': False, 'error': r['error'], 'trigger': packet.get('review_trigger')})
        return r
    try: validate(copy.deepcopy(decision), packet)
    except Exception as ex:
        meta['invalid'] = str(ex)[:120]; decision = _safe_default(packet)
    lat = time.monotonic() - t0
    remember_review(packet, decision, meta)
    log_line(root, {'event': 'local_ai', 'time': time.time(), 'snapshot_id': sid, 'ok': True, 'latency_s': round(lat, 2),
                    'actions': [d['action'] for d in decision['decisions']], 'trigger': packet.get('review_trigger'), **meta})
    return {'ok': True, 'snapshot_id': sid, 'decision': decision, 'latency_seconds': lat, 'usage': {}, 'provider': 'local',
            'stage': 'complete', 'local': meta}

def ollama_ready(timeout=2.0):
    try:
        with urllib.request.urlopen(OLLAMA + '/api/tags', timeout=timeout) as r: return MODEL in r.read().decode('utf-8', 'replace')
    except Exception: return False

def warm(timeout=240):
    # 2026-11-25: same num_ctx as ask_model so the warm load is the one decisions use (no reload); 240 s for a cold load
    body = {'model': MODEL, 'stream': False, 'keep_alive': KEEP_ALIVE, 'think': False, 'options': {'num_predict': 1, 'num_ctx': 3072},
            'messages': [{'role': 'user', 'content': 'ok'}]}
    req = urllib.request.Request(OLLAMA + '/api/chat', data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r: r.read()
    return True


_LAST_REVIEW = {}

def _fmt_px(x, n=2):
    return ('%%.%df' % n) % x if _num(x) else '—'

def _bias_word(ind):
    if not ind or not _num(ind.get('ema9')) or not _num(ind.get('ema21')):
        return '—'
    if ind['ema9'] > ind['ema21']:
        return 'Bull'
    if ind['ema9'] < ind['ema21']:
        return 'Bear'
    return 'Flat'

def _candidate_rows(packet, chosen, side, why):
    rows = []
    for sym, c in (packet.get('candidates') or {}).items():
        k = c.get('contract') or {}; q = c.get('quote') or {}
        typ = k.get('option_type') or ''
        try:
            strike = float(k.get('strike_price'))
        except (TypeError, ValueError):
            strike = None
        if typ == side and sym == chosen:
            status, note = 'chosen', (why or 'Nearest qualifying contract')
        elif typ == side:
            status, note = 'passed over', 'Same side, not the closest strike'
        else:
            status, note = 'other side', 'Opposite direction'
        rows.append({'symbol': sym, 'side': typ or '—', 'strike': strike,
                     'bid': q.get('bid'), 'ask': q.get('ask'), 'status': status, 'why': note})
    rows.sort(key=lambda r: (0 if r['status'] == 'chosen' else 1 if r['status'] == 'passed over' else 2, abs((r['strike'] or 0))))
    return rows[:8]

def remember_review(packet, decision, meta, now=None):
    """Keep a compact last-review snapshot for the Overview thinking box."""
    global _LAST_REVIEW
    meta = meta or {}
    packet = packet or {}
    info = meta.get('gate') or {}
    ac = info.get('ac') or {}
    side = meta.get('gate_side')
    why = meta.get('why') or ''
    mode = meta.get('mode') or ''
    if info.get('filter'):
        gate_text = 'Blocked — ' + info['filter']
        filter_text = info['filter']
    elif why.startswith('gate-v1:'):
        gate_text = 'Blocked — ' + why[8:].strip()
        filter_text = 'Clear' if 'counter-trend' not in why else why
    elif side and why.startswith('ENTER'):
        gate_text = 'Passed — ENTER ' + side
        filter_text = 'Clear'
    elif side and 'but local said' in why:
        gate_text = 'Passed gate (%s) but local did not agree' % side
        filter_text = 'Clear'
    elif mode == 'held':
        gate_text = 'Managing open position'
        filter_text = '—'
    else:
        gate_text = 'No qualifying setup' if not side else 'Gate ' + side
        filter_text = 'Clear'
    if ac.get('block'):
        ac_text = 'Blocked — %s ATR off 15-min extreme' % ac.get('dist_atr', '—')
    elif _num(ac.get('dist_atr')):
        ac_text = 'Clear — %.2f ATR off 15-min extreme' % ac['dist_atr']
    else:
        ac_text = '—'
    chosen = ''
    action = 'WAIT'
    reason = ''
    for d in (decision or {}).get('decisions') or []:
        if d.get('lane') == '0DTE':
            action = d.get('action') or action
            reason = d.get('reason') or reason
            chosen = d.get('symbol') or chosen
            break
    ts = time.time() if now is None else now
    try:
        time_et = dt.datetime.fromtimestamp(ts).strftime('%H:%M:%S ET')
    except (OSError, OverflowError, ValueError):
        time_et = ''
    _LAST_REVIEW = {
        'time': ts, 'time_et': time_et, 'action': action, 'reason': reason, 'lane': '0DTE',
        'gate_text': gate_text, 'anti_chase_text': ac_text, 'filter_text': filter_text,
        'candidates': _candidate_rows(packet, chosen, side, why), 'trigger': packet.get('review_trigger') or '',
    }

def last_review():
    return dict(_LAST_REVIEW)

def desk_thinking(state, market, now=None):
    """Live, display-ready thinking snapshot for desk.json. Never emits raw nulls."""
    state = state or {}; market = market or {}; ai = state.get('ai') or {}
    frames = ((market.get('ai_context') or {}).get('frames') or {})
    spy = market.get('spy') or state.get('spy') or {}
    mid = None
    if _num(spy.get('bid')) and _num(spy.get('ask')):
        mid = (spy['bid'] + spy['ask']) / 2
    elif _num(spy.get('bid')):
        mid = spy['bid']
    vwap = (state.get('vwap') or {}).get('value')
    if not _num(vwap):
        bars = market.get('bars') or state.get('bars') or []
        if bars and _num((bars[-1] or {}).get('vwap')):
            vwap = bars[-1]['vwap']
    if _num(mid) and _num(vwap):
        d = mid - vwap
        vs_vwap = ('+' if d >= 0 else '') + ('%.2f' % d) + (' above' if d >= 0 else ' below') + ' VWAP'
    elif not _num(vwap):
        vs_vwap = 'VWAP waiting'
    else:
        vs_vwap = '—'
    rng = state.get('range') or {}
    last = _LAST_REVIEW
    primary = None
    for r in ai.get('last_model_requests') or []:
        if r.get('lane') == '0DTE':
            primary = r; break
    if not primary and (ai.get('last_model_requests') or []):
        primary = ai['last_model_requests'][0]
    action = (primary or {}).get('action') or last.get('action') or '—'
    reason = (primary or {}).get('reason') or last.get('reason') or 'Waiting for the first review'
    watching = ai.get('next_trigger_note') or 'Waiting for the next review'
    lanes = state.get('lanes') or {}
    flat = not any((lanes.get(n) or {}).get('position') for n in ('0DTE', 'NEXT'))
    status = str(state.get('status') or '')
    if flat and ('Entries paused' in status or 'session close' in status.lower() or 'flat by' in status.lower()):
        if 'held-position' in watching.lower() or '15s heartbeat' in watching.lower():
            watching = 'Session is closed. Waiting for the next entry window.'
    return {
        'bias': {
            'm1': _bias_word((frames.get('M1') or {}).get('indicators')),
            'm5': _bias_word((frames.get('M5') or {}).get('indicators')),
            'm15': _bias_word((frames.get('M15') or {}).get('indicators')),
            'spy': _fmt_px(mid), 'vwap': _fmt_px(vwap), 'vs_vwap': vs_vwap,
        },
        'decision': {
            'action': action,
            'reason': str(reason)[:200],
            'lane': (primary or {}).get('lane') or last.get('lane') or '0DTE',
        },
        'watching': watching,
        'details': {
            'vwap': _fmt_px(vwap),
            'or_high': _fmt_px(rng.get('high')),
            'or_low': _fmt_px(rng.get('low')),
            'gate': last.get('gate_text') or 'Waiting — no review yet',
            'anti_chase': last.get('anti_chase_text') or '—',
            'filter': last.get('filter_text') or '—',
            'candidates': last.get('candidates') or [],
            'as_of': last.get('time_et') or '',
        },
    }

class LocalWorker:
    """Drop-in for v11_ai_worker.Worker (thread, not a process: the work is an HTTP call to 127.0.0.1)."""
    def __init__(self, root=None, ask=None, process_seconds=None):
        from v11_ai_limits import PROCESS_SECONDS
        self.root = root; self.ask = ask; self.limit = process_seconds or PROCESS_SECONDS
        self.active = None; self.started = 0; self.blocked_until = 0; self.held = False; self.transport_failures = 0; self._q = None
        if ask is None: threading.Thread(target=self._warm, daemon=True).start()
    def _warm(self):
        try: warm(); log_line(self.root, {'event': 'local_ai_warm', 'time': time.time(), 'ok': True, 'model': MODEL})
        except Exception as ex: log_line(self.root, {'event': 'local_ai_warm', 'time': time.time(), 'ok': False, 'error': type(ex).__name__})
    def submit(self, packet):
        if self.active or time.monotonic() < self.blocked_until: return False
        q = queue.Queue(maxsize=1); self._q = q
        self.active = packet['snapshot_id']; self.held = any(l.get('position') for l in packet.get('lanes', {}).values()); self.started = time.monotonic()
        threading.Thread(target=lambda: q.put(decide_result(packet, self.ask, self.root)), daemon=True).start()
        return True
    def poll(self):
        if not self.active: return None
        try: result = self._q.get_nowait()
        except queue.Empty:
            if time.monotonic() - self.started < self.limit: return None
            result = {'ok': False, 'snapshot_id': self.active, 'error': 'Local AI timeout: no entry', 'backoff': 5}
        self.active = None; self._q = None
        if result['ok']: self.transport_failures = 0
        else:
            self.transport_failures += 1; delay = result.get('backoff', 5)
            self.blocked_until = time.monotonic() + delay; result['scheduled_backoff'] = delay
        result['transport_failure_streak'] = self.transport_failures
        return result
    def close(self):
        self.active = None; self._q = None

import sys
from v12_fixed_flags import lock
lock(sys.modules[__name__], {
    'BREAKOUT_STANDDOWN': True,
})
