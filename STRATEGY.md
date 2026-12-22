# SignalDesk SPY V12: Strategy (exactly as the code implements it)

All values come from the code in `code/SignalDesk-SPY-V12/`. Times are US Eastern (ET).

## 1. Instrument and lanes
- **Underlying:** SPY. **Instruments:** standard SPY options only (root SPY, multiplier 100), long calls or long puts. No selling or spreads.
- **Size:** **1 contract per lane**. Never averages down, never holds a call and a put at the same time, no pyramiding.
- **Lanes:** the engine has two lanes, `0DTE` (expires today) and `NEXT` (next listed expiry). Each lane can hold one position.
- **In practice only 0DTE trades.** NEXT never fills, for three reasons:
  1. The local AI bridge (`v12_local_ai.pick_contract`) only picks contracts from the `0DTE` lane.
  2. Every offered contract must have an **ask between $0.50 and $3.00** (`v11_entries.buy_quote_reason`). Next-day near-the-money SPY options usually cost about $5.50–$7.30, so they're filtered out.
  3. The quote planner's in-band "frontier" (`v12_option_watch.FRONTIER_ASK = (0.50, 3.30)`) only tracks 0DTE strikes. NEXT gets just the 4 nearest strikes per type.
- **Contract quality filter:** quote no older than 5 s when offered (3 s at send), delay 0, bid and ask size ≥ 1, spread ≤ min($0.10, 5% of ask).
- **Quotes polled:** 0DTE gets 10 strikes below and 10 at or above SPY for calls and puts, rotated. Held, pending and nearest strikes are refreshed every slot, plus up to 2 in-band 0DTE strikes per type. Batches are ≤ 20 symbols at about 29 requests/min (one poll every ~2.08 s).

## 2. Market data
- SPY comes from the Webull MQTT push stream (QUOTE, SNAPSHOT, TICK). It's built locally into 1/5/15-minute bars, session VWAP (HLC3 × volume) and EMAs on every tick.
- REST is used for history at start and reconnect, a 1-minute bar reconcile each minute, and REST depth when the stream is more than 5 s stale.
- Options use REST snapshots only, because Webull's stream has no options.
- **SPY health for entries:** quote ≤ 3 s old, spread ≤ $0.10, from the stream or validated REST depth, plus a **60 s health warmup** that restarts only if the quote stays bad for 5 s or more.
- A source timestamp more than 60 s old during live hours is treated as **delayed**. If the stream is silent for 120 s, it restarts.

## 3. When the AI is asked (`v12_triggers.py`)
A free local watcher checks every SPY tick (about 5 per second). The AI is only asked when something happens.

**Flat (no position), during the entry window:**
| Trigger | Rule |
|---|---|
| Momentum burst | SPY mid moves ≥ max($0.40, 0.8 × M1 ATR14) within 60 s. 180 s cooldown per direction. |
| M1 break | A completed M1 bar closes beyond the prior 5 bars' high or low. |
| M5 breakout / VWAP cross | Latched for 30 s until the AI can be asked. |
| Major level | SPY within $0.12 of VWAP, opening-range high or low, session high or low, or prior-day high, low or close. 300 s cooldown per level. |
| Setup forming | Any of the above while a setup is building. Setup triggers are at least 15 s apart. |
| Safety check | Every **600 s** even if nothing triggered. |
| Outside entry window | One quiet look every 1200 s. |

- **Bar settle:** flat wake-ups in seconds 0–4 of a minute wait for Webull's corrected M1 bar. The wait ends the moment that bar lands (usually 3–4 s after the minute), and never later than :05.
- Chop guard and its trigger skip are **off**.

**Held (position open):**
- Heartbeat every **15 s**. Extra triggers fire on a SPY move ≥ $0.20, SPY within $0.10 of the AI stop, an option premium move ≥ 12%, or a new completed M5 bar. Never more often than every 15 s.
- **Fast reviews are ON** (`AI_FAST_REVIEWS_ENABLED`). While the option bid is above entry, the heartbeat drops to **10 s**. Momentum turns against the trade can wake the AI 5 s after the last review: a half-ATR pullback step, live SPY crossing M1 EMA9, a reversal bar, or a MACD histogram roll-over.
- Only one AI request is in flight at a time. The AI reply deadline is 15 s (Ollama timeout 11 s). A slow or failed reply means **HOLD** or no entry, never a forced exit.

## 4. Entry logic (all must pass)
1. **Session:** entries from 9:30 ET to 1 hour before close (normally **3:00 PM**, noon on early-close days). Weekdays only, excluding exchange holidays. The calendar covers 2026–2027.
2. **Engine gates** (`v11_ai_engine.eligible_gate`):
   - 200 bars of M1, M5 and M15 history warmed, and current session VWAP ready
   - SPY healthy (section 2) and broker snapshots fresh (≤ 30 s)
   - no exit in progress, and no held lane without an AI review in the last 150 s
   - storage OK and no stop-when-flat request
3. **Re-entry:** after a close, a new entry waits for broker balance, position and order snapshots taken after the close, and broker-confirmed closure.
4. **gate-v1** (`v12_local_ai.gate_v1`), which is code, not AI:
   - at least 5 completed M1 bars today
   - exactly one direction signalled:
     - CALL: new day high, breaking the 15-min high, momentum burst UP (≥ 1.5 ATR over ~3 min), M1 close above VWAP, or price crossing above VWAP
     - PUT: the mirror image of those
   - **not stretched:** price within 4 M1-ATR of VWAP
   - **no RSI extreme in the trade direction:** no PUT when M1 RSI ≤ 25, no CALL when RSI ≥ 75
   - **chop-day breakout rule** (`v12_local_rules.chop_day_break_eval`): before 10:00 ET the day type is Pending and nothing is blocked. Since 2026-12-08 the Chop limits scale to the day's **expected move (EM)**: EM = the 0DTE at-the-money straddle mid (median 09:31-09:34 ET) as a percent of the 09:30 open. From 10:00 the day is Chop if the 09:30-09:59 range is under 1.0 x EM (checked 10:00-10:29), and from 10:30 if the 09:30-10:29 range is under 0.8 x EM. If EM cannot be computed the old fixed 0.6% / 1.0% limits are used. On a Chop day a new entry needs a break-and-hold: the last completed M1 close beyond the prior 60 bars' high (call) or low (put). Trend days are never touched. The old fixed-limit tag keeps running beside it as a log-only shadow.
   - **chop-to-trend upgrade:** a Chop day becomes Trend once the session range is at least 1.6 x EM (1.0% of price when EM is missing), or SPY holds one side of VWAP for 60 bars with a 0.5% move from the open.
   - **counter-trend guard:** on a Trend day a fade needs a true day-low (put) or day-high (call) break, or SPY on the right side of VWAP.
   - **chase filter:** no new entry if SPY already moved at least 2.0 points in the trade's direction over the last 15 completed M1 bars, unless it already pulled back at least 0.5 point off that extreme.
   - **breakout stand-down:** the stretched and RSI-extreme vetoes stand aside on a true new session high (call) or low (put) with momentum.
   - **anti-chase:** no PUT if SPY already bounced ≥ 0.8 M1-ATR off the 15-min low (no CALL if it pulled back ≥ 0.8 ATR off the 15-min high)
5. **Local AI must agree.** `qwen3:4b-instruct` gets a text snapshot: price, VWAP, day high/low, opening range, prior close, 1/3/5/15/30-min changes, the code-computed SIGNALS line, and M1 and M5 EMA9/21, RSI, ATR, MACD histogram and the last 6 bars. It must answer `ENTER_CALL` or `ENTER_PUT` matching the gate's side, with **confidence ≥ 60**. Settings: JSON schema output, temperature 0.2, no thinking mode.
6. **Contract:** the in-band 0DTE contract of that type with the strike nearest SPY mid.
7. **Stop:** the nearest supplied structure level on the loss side. For a CALL that's a swing low − $0.05; for a PUT, a swing high + $0.05. It prefers levels at least 0.5 M1-ATR away and never more than 3 ATR. No valid level means no trade.
8. **Entry zone:** SPY mid ± $0.08. The price may run up to **$0.30 past the zone in the trade direction** (or $0.05 the other way), and the price cap rises with that favorable move. The stop must stay strictly on the loss side of the live price.
9. **Validation:** the decision is checked against the AI policy schema (`v11_ai_policy.validate`). It's rejected if the chart changed during inference, the decision expired, or the stop was breached.
10. **Cash:** contract cost + $1 must be ≤ available settled cash. This is a cash account, so same-day sale proceeds are not reused.
11. **Order:** LIMIT DAY buy at **live ask + $0.01**, repriced to the new ask at 3 s (inside the price cap), up to 2 replaces and 2 placements. A sent order gets 8 s to fill and is not cancelled just because the decision expired or the chart changed (fill fix). The entry lives for 20 s, and the buy is abandoned if the ask passes the cap. Timing from AI decision to order is about 4 s, and about 3 s more to fill.

## 5. Exits (the first one to fire wins; checked on every fresh option bid)
| Exit | Rule | State |
|---|---|---|
| **Broker emergency stop** | A Webull STOP_LOSS at **−50%** of the fill premium, placed after every fill. It stays at Webull even if the PC or trader stops, and is cancelled and confirmed before any V12 sell. | ON |
| **Structure stop** | SPY crosses the AI stop level (CALL: mid ≤ stop; PUT: mid ≥ stop). | ON |
| **Option trail 30/15** | Arms once the peak bid reaches **entry × 1.30** (`TRAIL30_LIVE = True` as of 2026-12-16; set it False for the old entry × 1.20 arm), then sells when the bid falls to **85% of the peak bid** (15% off the peak, not off the gain). Example: entry $2.00, peak $3.00 (+50%), sells at $2.55 (+27.5%). | ON |
| **Profit lock 40/35** | Arms at **+40%** and sells after **35% of the peak gain** is given back (was half until 2026-12-08). Example: entry $2.00, peak $3.00, sells at $2.65. | ON |
| **AI reversal exit** | The local model is only asked when code sees a reversal: SPY pulled back **≥ 1.0 M1-ATR** off its best price since entry **and** either live SPY crossed M1 EMA9 against the trade or the last M1 bar closed beyond the prior bar against it. The model must then answer `EXIT`. | ON |
| **Session exit** | Flatten **15 min before close** (3:45 PM normally), or if a position is somehow from a prior day. | ON |
| Reversal exit (code-only, 1.25 ATR) | Built but off. | OFF |
| AI-exit minimum hold | 0 s (off). | OFF |

- **Sell:** LIMIT DAY at **bid − $0.01**, repriced every 3 s, up to 6 exit orders. If the broker's positions don't match, V12 stops and asks for reconciliation.
- **No fixed profit target, no software % stop, no daily loss limit.**

## 6. Daily locks
- **Shadow +7% daily lock** (`v12_local_rules.DAY_LOCK_*`): when **realized** P&L reaches 7% of start-of-day equity (fallback $3,500 if equity is unknown), it logs `day_lock_would_trigger` once and tags later entries `after_would_be_lock=True`.
  - With `DAY_LOCK_ENFORCE = False` (paper), it **does not block anything**, so all data is still collected.
  - Set it to True only for live trading. It would then refuse new entries for the rest of the day.
- The old +5% flat-account lock (`v11_account.DAILY_PROFIT_LOCK_ENABLED`) is **OFF**. The AI prompt says there is no daily profit lock.
- There is no daily loss limit and no trade-count limit.

## 7. Shadow rules (log only, never trade)
**Trend-day wider stop** (`trendstop`) and **quiet-tape** (`quiettape`) are **off** (`SHADOW_TREND_STOP_ENABLED = False`, `SHADOW_QUIET_TAPE_ENABLED = False`). Both were switched off on Dec 10, 2026. They are log-only and have been losing since Dec 7, so the desk does not write those two logs. **GEX wall entry** (`gex`) is also **off** as of Dec 13, 2026. Every other shadow below is on and writes `webull_v12_data\<name>-shadow-YYYY-MM-DD.jsonl`. None can place, cancel or block an order.
- **Earlier entry trigger** (`earlytrigger`): **live Dec 14-21, 2026; turned back OFF after the Dec 21 close** (`EARLY_TRIGGER_LIVE = False`, so the desk uses the old trigger again from the Dec 22 start). While it was live, a 0.25 pt SPY move inside 60 s, before the old burst (0.40 or more) has fired, woke the AI as `early_momentum_up/down`. The shadow still logs that wake against the old trigger time. Set `EARLY_TRIGGER_LIVE = True` to turn it back on.
- **Trend-day wider stop** (`trendstop`): **off.** With-trend trades on a Trend day would get the SPY structure stop 0.5 point further away.
- **Quiet-tape check** (`quiettape`): **off.** Would skip new entries while the range since 09:30 is under 0.6% of price.
- **SPY trail** (`spytrail`): after the live trail arm (+30% as of Dec 16, 2026), sell on a 1.0-point SPY retrace (or the bid 25% off its peak).
- **1-minute-close trail** (`closetrail`): the live 15% trail level, but only on the last option bid of a minute (or at once if the bid is 25% off its peak).
- **Fill-fix shadow** (`fillfix`).
- **Tight-range entry** (`tightrange`): from 12:00 ET, if the last 60 M1 bars' range is under 0.40% of price, a new entry would need a close beyond the prior 60-bar low (put) or high (call).
- **GEX wall entry** (`gex`): **off** as of Dec 13, 2026 (`SHADOW_GEX_ENABLED = False`). No entry rows. The desk still fetches the gamma-exposure walls (public Cboe delayed SPY option data, about every 30 min) because the wall-bounce shadow reads them.
- **Day-tag / old-tag** (`daytag`, `oldtag`): the EM day tag next to the old fixed-limit tag, with the dollar difference.
- **Alternative trails** (`trail30`, `cheaptrail`): trail30 is the same rule as the live 30/15 trail as of Dec 16, 2026 (the shadow reads "same as live"). cheaptrail uses 30/25 when the entry is under $1.50; at $1.50 and up its baseline is the live 30/15.
- **Wall-bounce** (`wallbounce`): pretend trades off the 0DTE GEX walls.
- **Fast day tag** (`fasttag`): re-checks the day tag every 5 minutes from 09:45 against how much of the expected move SPY has used, plus the premarket gap, and logs when it would have called Trend / stopped calling Chop sooner than the live tag.
- **Chop reversal exemption** (`chopreversal`): for each chop-day block, logs whether a leg of at least 1.5 SPY points plus an M1 close back through VWAP would have let the entry through.
- **Quality bar after 2 losses** (`qualitybar`): after two losing exits in 30 minutes, the next entry would need the last M1 close at least 0.20 beyond VWAP on the trade side. Logs only; it is not a cooldown or a cap.
- **Re-entry check** (`reentry`): after a structure-stop or AI-reversal exit, the next same-side entry within 30 minutes would need SPY to clear the prior entry price.
- **Paired exit** (`pairtrail`, added Dec 21, 2026, `SHADOW_PAIRTRAIL_ENABLED = True`): a SPY 1.0-point trail that arms once the option peak bid is +30% above entry, plus a profit lock that arms at +40% and sells on a 50% giveback of the gain. Writes `webull_v12_data\pairtrail-shadow-YYYY-MM-DD.jsonl`. Log only; it never changes a live exit.
- **Buy quote age at transmit** (`quoteage`): logs the option quote age at the moment each buy is sent, and every buy skipped for a stale quote.
- **Option flow log** (`option-flow-YYYY-MM-DD.jsonl`): at most one line per 30 s from option rows the desk already polls; feeds the EM day tag.
- Scores: `python earlytrigger_shadow_summary.py [YYYY-MM-DD]` and `python review_shadows_summary.py [YYYY-MM-DD]`.

## 8. Known open question (not fixed in this version)
On some put trades the AI reversal exit's **written reason** cited bearish facts as the reason to exit: EMA9 crossing below EMA21, low RSI, price below VWAP. Those favor a put, not argue against it. Two things are known so far:
- The code-side gate that decides whether to ask is direction-aware. `v12_exit_evidence` signs every measure by the trade side.
- The model's text is not checked against direction, so the 4B model may be misreading put direction in its reply.

This is unconfirmed. Check it in replay (`replay_local_bridge.py`, `ai_exit_replay.py`) before changing anything. One possible fix is to require the model's reason to agree with the trade's direction.

## 9. Replay and test tools (read-only, never trade)
- `replay_v12_day.py <events.jsonl>` replays a day, with the profit lock and `--lock 7` daily lock.
- `replay_local_bridge.py <date>`, `replay_reversal_exit.py` and `replay_v12_triggers.py` replay the bridge, the reversal exit and the triggers.
- `ai_exit_replay.py` is a **legacy cloud-AI replay**. It will try paid OpenAI if cloud is ever re-enabled. Don't use it.
- Unit tests: `python -m unittest test_v12 test_v11 ...`
