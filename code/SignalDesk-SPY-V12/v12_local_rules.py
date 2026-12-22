"""V12.1 local (non-AI) trade rules, added 2026-11-16 afternoon.

Plain code that runs on the PC (switched on by SPY_V12_TRADER; bare engines in tests keep V12.0 behavior). Not part of the hash-validated AI files and does not
change what the AI is sent. Each rule has an ON/OFF switch below. Evidence for every
default is in V12_CHANGELOG_20261116.md (replay of 2026-11-16 plus 15 earlier days).

1. Chop guard (OFF, not proven): refuse an AI ENTER when the last 16 completed M1 bars show
   CHOP_FAILED_BREAKS or more failed breaks (a poke beyond the prior 5 bars'
   high/low that closed back inside). Same measure the AI already receives in
   market_evidence (M1 failed_breaks_last_11_vs_prior_5), applied to both calls
   and puts.
2. Profit lock (ON): once the held option's bid has been PROFIT_LOCK_ACTIVATE
   (25%) above the entry price, exit if the bid gives back PROFIT_LOCK_GIVEBACK
   (40%) of the peak gain. Uses fresh option quotes only.
3. AI-exit minimum hold (OFF): if set above 0, an AI EXIT in the first N seconds of
   a trade is deferred (the trade stays protected by the AI structure stop, the
   profit lock and the broker -50% stop). Replay says this helps a lot but it
   overrides the AI's own exit, so it stays OFF until Cole decides.
4. Daily profit lock (added 2026-11-16 evening; SHADOW in paper): once the day's
   REALIZED P&L (closed trades only, today ET, net of fees when Webull reports them)
   reaches DAY_LOCK_PERCENT (7%) of start-of-day equity, the lock "hits" and stays hit
   for the rest of the day (it never un-hits if later trades give money back).
   * DAY_LOCK_ENFORCE = False (paper default): nothing is blocked. A clear
     'day_lock_would_trigger' event is logged once, the status line shows it, and every
     entry filled after the hit is tagged after_would_be_lock=True so we can measure what
     the lock would have saved or cost. This keeps collecting full paper trade data.
   * DAY_LOCK_ENFORCE = True (intended for live): after the hit, every NEW AI entry is
     refused locally ('ai_action_rejected'). Open positions are still managed and exited
     normally. No order is ever placed or cancelled by this rule.
   Start-of-day equity: the account guard's start_equity (first fresh premarket Webull
   equity, already recorded by V12 every day). If that is missing for today, the
   configured DAY_LOCK_FALLBACK_EQUITY is used and the status says so. The lock state
   is rebuilt from the trades list every tick, so a restart cannot lose or double it.
5. Reversal exit (added 2026-11-18; OFF until Cole approves): sell a winning trade as soon
   as SPY turns against it, whatever the AI stop says. Armed once the held option's bid
   has been REVERSAL_EXIT_ARM (+10%) above entry. Fires when live SPY pulls back
   REVERSAL_EXIT_ATR (1.25) x M1 ATR(14, measured at entry) off its best price since
   entry (new low for puts / new high for calls). It hands off to the profit lock: once
   the lock is armed (+PROFIT_LOCK_ACTIVATE) the reversal exit stands down so big
   runners are trailed by the lock, not cut by a normal pullback. Evidence and the
   replay table: V12_CHANGELOG_20261118_reversal.md / replay_reversal_exit.py.
7. Option trail (added 2026-11-18 15:40, ON, Cole's variant A): once the held option's peak bid
   reached entry x (1 + OPTION_TRAIL_ARM) (+30% since 2026-12-16, TRAIL30_LIVE; was +20%), sell if the bid falls to peak x (1 -
   OPTION_TRAIL_GIVEBACK) (15% off the peak). An extra exit on top of everything else: whichever
   of AI exit / structure stop / profit lock / trail fires first wins. Same bid + peak source as
   the profit lock. Evidence: V12_CHANGELOG_20261118_trail.md.
6. AI-decided exits (added 2026-11-18; OFF until Cole approves). Nothing here sells; the AI
   decides. AI_EXIT_EVIDENCE_ENABLED adds v12_exit_evidence.exit_evidence() to each held
   lane's management_evidence (best SPY since entry, pullback in M1 ATR, M1 MACD-histogram /
   RSI fade, EMA9 / VWAP position, reversal and rejection bars, volume) plus the owner's
   management objective text. AI_FAST_REVIEWS_ENABLED makes v12_triggers wake the AI on
   momentum turns (half-ATR pullback steps off the best, live SPY through M1 EMA9, reversal bar,
   MACD histogram roll-over) and shortens the heartbeat while the held option is in profit.
   The fingerprinted AI files are untouched. Evidence: V12_CHANGELOG_20261118_ai_exit.md.
8. Chop filter A was removed 2026-12-06 (Cole: superseded by the live chop-day breakout filter).
   The shared session-bar helper `_chop_a_session` stays; the live chop-day filter, trend upgrade
   and counter-trend guard use it.
"""
CHOP_GUARD_ENABLED = False   # replay-positive with quick exits, but it would have blocked today's best trade (13:18 put)
CHOP_FAILED_BREAKS = 2

PROFIT_LOCK_ENABLED = True   # 2026-11-17 12:15: re-enabled as trailing lock arm +40% / 50% giveback (replay best, 7 days)
PROFIT_LOCK_ACTIVATE = 0.40
PROFIT_LOCK_GIVEBACK = 0.35   # 2026-12-07 5:01 PM ET go-live (Cole "Whatever you recommend"): lock still arms at +40%, now sells after a 35% giveback of the gain (was 50%). Replay Dec 2-7 +$25

OPTION_TRAIL_ENABLED = True    # 2026-11-18 15:40: Cole's variant A, layered on top of the AI exits / structure stop / estop / profit lock
# ---- 2026-12-16 trail 30/15 LIVE (Cole OK Tue Dec 15 6:19 PM ET). Scored log-only shadow v12_alttrail_shadow 'trail30' Dec 9-15: +$433, 12 changed exits.
# Only the arm level moves (+20% -> +30%). The 15% giveback, profit lock (+40% / 35%), structure stop, -50% stop and AI exits are unchanged.
TRAIL30_LIVE = True            # False = old live trail +20/15 (next start)
OPTION_TRAIL_ARM = 0.30 if TRAIL30_LIVE else 0.20   # arms once the held option's peak bid has reached entry x 1.30 (x 1.20 when TRAIL30_LIVE is False)
OPTION_TRAIL_GIVEBACK = 0.15   # then sells if the bid falls to peak_bid x (1 - 0.15)

AI_EXIT_MIN_HOLD_SECONDS = 0

REVERSAL_EXIT_ENABLED = False      # 2026-11-18: built + replayed; OFF until Cole approves (see doc 5)
REVERSAL_EXIT_ARM = 0.10           # option bid must have reached entry +10% before it can fire
REVERSAL_EXIT_ATR = 1.25           # SPY pullback off its best price since entry, in M1 ATR(14) at entry

AI_EXIT_EVIDENCE_ENABLED = True   # 2026-11-18: AI-decided exits - adds exit_evidence (+ owner objective) to held reviews; OFF until Cole approves
AI_FAST_REVIEWS_ENABLED = True    # 2026-11-18: while a held trade is in profit, wake the AI on momentum turns and review faster; OFF
AI_FAST_HEARTBEAT_SECONDS = 10.0   # in-profit heartbeat (normal held heartbeat is 15 s)
AI_FAST_MIN_GAP_SECONDS = 5.0      # momentum-turn wake-ups can ask this soon after the last review (one request in flight at a time)
AI_FLAT_MONITOR_ENABLED = False   # 2026-11-18: while flat in entry hours, ask the AI on a fixed clock (not only on watcher triggers); OFF
AI_FLAT_MONITOR_SECONDS = 20.0    # cadence; 15/20/30 evaluated (cost: ~$0.031 per flat call)
AI_FLAT_MONITOR_OFFSET = 5.0      # slots start this many seconds after the minute (:05/:25/:45) to dodge the M1 bar close
AI_REASK_AFTER_MISS_ENABLED = False  # 2026-11-18: re-ask the AI soon after an AI entry dies (zone left / chart changed / expired); OFF
AI_REASK_FIRST_SECONDS = 5.0
AI_REASK_EVERY_SECONDS = 15.0
AI_REASK_WINDOW_SECONDS = 120.0
AI_BAR_SETTLE_DELAY_ENABLED = True  # 2026-11-19: flat entry wakes wait until AI_BAR_SETTLE_SECONDS past the minute so the AI sees Webull's corrected M1 bar (lands ~3-4 s after :00)
AI_BAR_SETTLE_SECONDS = 5.0         # flat AI requests are never captured in seconds 0..4 of a minute; held reviews/exits are NOT delayed
AI_BAR_SETTLE_EARLY_WAKE_ENABLED = True  # 2026-12-06: end the settle wait as soon as the just-closed minute's M1 bar is Webull's official REST bar (source=='rest', lands ~3.1-4.3 s after :00); the AI_BAR_SETTLE_SECONDS cap still applies if REST is late. Set False to go back to the fixed :05 wait. Flat entry wakes only.
ENTRY_ZONE_TOLERANCE_ENABLED = True  # 2026-11-19 10:30: AI ENTER zones are only .15-.20 wide and inference takes 6-8 s; accept a price that ran past the zone IN the trade direction
ENTRY_ZONE_FAVORABLE_TOL = 0.30      # SPY $ allowed past the zone in the trade direction (below entry_low for puts, above entry_high for calls)
ENTRY_ZONE_ADVERSE_TOL = 0.05        # tiny slack the other way (toward the stop); the stop must still be strictly loss-side of the LIVE price
ENTRY_ZONE_CAP_ADJUST = True         # option price cap (snapshot ask + .01) is raised by the favorable SPY move since capture (delta <= 1 bound); limit stays live ask + .01

DAY_LOCK_ENABLED = True            # track + log + status (shadow) every day
DAY_LOCK_PERCENT = 7.0             # % of start-of-day equity, realized P&L
DAY_LOCK_ENFORCE = False           # paper: log-only. Set True for live to block new entries after the hit
DAY_LOCK_FALLBACK_EQUITY = 3500.0  # used ONLY if V12 has no start-of-day equity for today (status says so)

# ---- HNI-36 fixes (2026-12-01 after close, Cole t1183u). Evidence: V12_CHANGELOG_20261201_hni36_fixes.md ----
CHOP_DAY_BREAK_ENABLED = True      # LIVE. Chop-day entry quality: on a chop day only take a break-and-hold of the last-hour range. False = off.
CHOP_DAY_H60_PCT = 1.0             # from 10:30 ET: chop day if the 09:30-10:29 SPY range < 1.0% of price
CHOP_DAY_OR30_PCT = 0.6            # 10:00-10:29 ET (provisional): chop day if the 09:30-09:59 range < 0.6% of price; before 10:00 = no filter
CHOP_DAY_BREAK_BARS = 60           # break-and-hold = last completed M1 CLOSE beyond the prior 60 completed M1 bars' high (CALL) / low (PUT)
DAILY_SAFETY_CAP_ENABLED = False   # OFF (Cole t1185u 4:12 PM Dec 1: no daily loss stop while paper trading). True = no NEW entries after either limit; exits untouched
DAILY_LOSS_CAP_DOLLARS = 250.0     # realized day P&L <= -$250 (about 8% of $3,000)
DAILY_MAX_STRUCTURE_STOPS = 5      # or 5 losing 'structure stop' exits in a row (a winner resets the count)
CHOP_DAY_SHADOW_UPGRADE_PCT = 1.2  # LOG ONLY (HNI-36b): chop day would be re-labelled trend once the session range since 09:30 >= 1.2%; never changes 'block'
DAY_TREND_UPGRADE_ENABLED = True  # ON 2026-12-03 16:28 (Cole t1253u "You tell me"; replay Dec 1-3 -$13: Dec 1 -$43, Dec 3 +$30). Built (HNI-45, Cole 2026-12-03 "fix whatever needs fixing"): a chop day is re-tagged TREND once
                                  # the session range >= CHOP_DAY_H60_PCT, or SPY held one side of VWAP for DAY_TREND_VWAP_HOLD_BARS
                                  # with a session move >= DAY_TREND_VWAP_MOVE_PCT that way. On TREND the chop break filter stands down.
                                  # Sticky for the day (a range never shrinks). False = old fixed-window tag.
DAY_TREND_VWAP_HOLD_BARS = 60     # consecutive completed M1 closes on one side of session VWAP ...
DAY_TREND_VWAP_MOVE_PCT = 0.5     # ... and |close - 09:30 open| >= this % of price in that direction
# ---- 2026-12-08 expected-move (EM) day tag, LIVE (paper) with Cole's OK 6:33 PM ET ----------------------------------------
# Whether the day is chop (and the chop->trend upgrade) now scales to today's expected move instead of the fixed 0.6% / 1.0%:
#   EM = 0DTE ATM straddle mid (median 09:31-09:34 ET) as % of the 09:30 open, read from webull_v12_data/option-flow-DATE.jsonl.
#   10:00-10:29  chop if the 09:30-09:59 range < DAYTAG_EM_A x EM      (old: < CHOP_DAY_OR30_PCT 0.6%)
#   from 10:30   chop if the 09:30-10:29 range < DAYTAG_EM_B x EM      (old: < CHOP_DAY_H60_PCT 1.0%)
#   upgrade to trend at session range >= DAYTAG_EM_U x EM (old: 1.0%) or the existing VWAP-hold upgrade. Before 10:00 = Pending, unchanged.
#   EM can't be computed (no quotes) -> the old 0.6% / 1.0% rule is used and logged (tag_rule 'fallback_0.6pct').
# The chop-day break-and-hold filter itself is unchanged. The OLD rule keeps running beside it as a log-only shadow
# (oldtag-shadow-DATE.jsonl; score with review_shadows_summary.py). Replay Dec 2-8: about +$113 vs old.
DAYTAG_EM_LIVE = True             # True = EM day tag decides chop/trend. False = the old 0.6% / 1.0% rule exactly as before (takes effect on next start).
DAYTAG_EM_A = 1.0                 # 10:00-10:29 chop limit = A x EM
DAYTAG_EM_B = 0.8                 # from 10:30 chop limit = B x EM
DAYTAG_EM_U = 1.6                 # chop -> trend upgrade at session range >= U x EM
COUNTER_TREND_GUARD_ENABLED = True  # LIVE (HNI-45): on a TREND day a fade (PUT on an up day / CALL on a down day) needs a TRUE
                                    # session low/high break or SPY on the fade's side of VWAP (VWAP lost). No cooldowns.
FILL_FIX_LIVE_ENABLED = True      # LIVE (HNI-45): a transmitted entry order is not cancelled for 'decision expired' / 'chart
                                  # changed' until FILL_FIX_SHADOW_WINDOW_SECONDS after send (lets the existing reprice run);
                                  # every other safety cancel (zone, stop, session, quote, cash, opposite order) still applies.
FILL_FIX_SHADOW_ENABLED = True     # LOG ONLY (HNI-39): shadow of the entry-fill fix; writes fillfix-shadow-YYYY-MM-DD.jsonl, never touches orders
FILL_FIX_SHADOW_WINDOW_SECONDS = 8.0   # shadow: order may rest this long after send
FILL_FIX_SHADOW_REPRICE_SECONDS = 3.0  # shadow: one reprice to ask+0.01 (within entry_price_cap) after this long
CHOP_DAY_SHADOW_DOWNGRADE_PCT = 0.55  # LOG ONLY (HNI-36b): trend day after 12:00 with last-60-bar range < 0.55% and no break-and-hold; never changes 'block'
# ---- V12.9 earlier entry trigger, SHADOW (2026-12-06, Cole OK 3:16 PM ET). LOG ONLY: no AI call, no order, the live trigger is untouched ----
SHADOW_EARLY_TRIGGER_ENABLED = True   # LOG ONLY: while flat, log when a SPY burst of SHADOW_EARLY_BURST_MIN (or an EXTRA size) points in 60 s happens BEFORE the live burst trigger (max(0.40, 0.8 x M1 ATR14)); writes earlytrigger-shadow-YYYY-MM-DD.jsonl. False = off (next start).
SHADOW_EARLY_BURST_MIN = 0.25         # points inside the live 60 s window (live BURST_MIN is 0.40 and scales up with ATR)
SHADOW_EARLY_BURST_EXTRA = (0.30,)    # more sizes logged beside it (same episode), costs nothing
SHADOW_EARLY_FOLLOW_SECONDS = 180.0   # how long each shadow trigger is followed (did the live trigger / AI wake come, SPY path)
SHADOW_EARLY_COOLDOWN_SECONDS = 180.0 # per side and size, like the live BURST_COOLDOWN
# ---- 2026-12-13 earlier entry trigger LIVE (Cole OK Sun Dec 13 evening ET). Shadow Dec 7-11 at 0.25 pt: real entries woken a median 60-100 s sooner. ----
# While flat in the entry window, a SPY burst of EARLY_TRIGGER_BURST_MIN points inside the 60 s burst window, BEFORE the old burst trigger
# (max(0.40, 0.8 x M1 ATR14)) has fired for that move, also wakes the AI ('Setup forming: early_momentum_up/down'). It is only a wake-up:
# the AI decision, gate-v1, anti-chase, chop-day filter, chase filter, counter-trend guard, zone checks and every exit are unchanged.
# The old burst keeps its own cooldown and still fires exactly as before (an early wake never consumes or overwrites it).
# The earlier-trigger shadow above keeps logging, and its follow-up rows record when the OLD burst would have fired (live vs old score).
EARLY_TRIGGER_LIVE = False            # 2026-12-21 close review: turned OFF (6/6 losing days Dec 14-21; shadow still logs)
EARLY_TRIGGER_BURST_MIN = 0.25        # points in the 60 s window (the scored shadow size)
EARLY_TRIGGER_COOLDOWN_SECONDS = 180.0  # per side, separate from the old BURST_COOLDOWN (same as the shadow)
# ---- 2026-12-13 GEX wall entry shadow OFF (Cole OK Sun Dec 13 evening ET; -$131 since Dec 8). v12_gex_shadow.py writes no gex_entry/gex_compare rows.
# The Cboe GEX level fetch keeps running only because the wall-bounce shadow (SHADOW_WALLBOUNCE_ENABLED, default on) reads those walls.
SHADOW_GEX_ENABLED = False
# ---- 2026-12-06 review shadows (Cole OK 4:10 PM ET). LOG ONLY: v12_review_shadows.py, never changes an entry, exit, order or trigger.
# Each writes webull_v12_data/<name>-shadow-YYYY-MM-DD.jsonl; score with: python review_shadows_summary.py [YYYY-MM-DD]. False = off (next start).
SHADOW_TREND_STOP_ENABLED = False     # trendstop: with-trend trades on a TREND day get the SPY structure stop this much further away
SHADOW_TREND_STOP_BUFFER_PTS = 0.5    # SPY points (replay Nov 16-Dec 4: +$209)
SHADOW_QUIET_TAPE_ENABLED = False     # quiettape: no new entries while today's range since 09:30 is under this % of price
SHADOW_QUIET_TAPE_PCT = 0.6           # percent (replay: +$129 in the review)
SHADOW_SPY_TRAIL_ENABLED = True       # spytrail: after the +20% arm, sell on this SPY retrace from the best SPY since arming ...
SHADOW_SPY_TRAIL_PTS = 1.0            # ... SPY points
SHADOW_SPY_TRAIL_BACKSTOP = 0.25      # ... or the option bid 25% off its peak
SHADOW_CLOSE_TRAIL_ENABLED = True     # closetrail: the live 15% trail level, but only on the last option bid of a minute ...
SHADOW_CLOSE_TRAIL_FLOOR = 0.25       # ... or at once if the bid is 25% off its peak
# ---- 2026-12-07 afternoon tight-range entry SHADOW (SIG-14 replay). LOG ONLY: v12_tightrange_shadow.py, never blocks a live entry.
# From 12:00 ET, if the last 60 completed M1 bars' range < 0.40% of price, a new entry would need the last M1 close beyond the prior 60-bar low (PUT) / high (CALL).
SHADOW_TIGHT_RANGE_ENABLED = True     # writes webull_v12_data/tightrange-shadow-YYYY-MM-DD.jsonl; score: python review_shadows_summary.py
SHADOW_TIGHT_RANGE_START_MIN = 720    # 12:00 ET
SHADOW_TIGHT_RANGE_PCT = 0.40         # percent of price (replay Dec 2-7: +$89)
SHADOW_TIGHT_RANGE_BARS = 60
SHADOW_FASTTAG_ENABLED = True         # LOG ONLY (2026-12-08 evening): fast day tag re-checked every 5 min from 09:45 vs EM pace + premarket gap; writes fasttag-shadow-YYYY-MM-DD.jsonl (v12_fasttag_shadow.py). Never changes the live tag/filter.
SHADOW_ENTRYQ_ENABLED = True         # LOG ONLY (2026-12-09 evening): chop reversal exemption, (c) quality bar, (b1) re-entry check, quote age at transmit; writes chopreversal/qualitybar/reentry/quoteage-shadow-YYYY-MM-DD.jsonl (v12_entryq_shadow.py). Never blocks or changes an entry/exit/order.
# ---- 2026-12-21 paired exit SHADOW (Dec 18 close review). LOG ONLY: v12_pairtrail_shadow.py, never changes a live exit, entry, order or trigger.
# SPY 1.0-pt trail arming at +30% option peak (no backstop) + profit lock 40/50; writes webull_v12_data/pairtrail-shadow-YYYY-MM-DD.jsonl.
SHADOW_PAIRTRAIL_ENABLED = True       # False = off (next start)
SHADOW_PAIRTRAIL_SPY_ARM = 0.30       # SPY trail arms once the option peak bid is this far above entry
SHADOW_PAIRTRAIL_PTS = 1.0            # sell when SPY is this many points off its best since arming
SHADOW_PAIRTRAIL_LOCK_ARM = 0.40      # profit lock arms at +40%
SHADOW_PAIRTRAIL_LOCK_GIVEBACK = 0.50 # ... and sells on a 50% giveback of the gain


def public_exit_rules():
    """Exact exit constants for the desk UI. Keep in lockstep with the live trader math."""
    from v12_estop import ESTOP_FRACTION
    return {
        'option_trail_enabled': OPTION_TRAIL_ENABLED,
        'option_trail_arm': OPTION_TRAIL_ARM,
        'option_trail_giveback': OPTION_TRAIL_GIVEBACK,
        'profit_lock_enabled': PROFIT_LOCK_ENABLED,
        'profit_lock_activate': PROFIT_LOCK_ACTIVATE,
        'profit_lock_giveback': PROFIT_LOCK_GIVEBACK,
        'broker_emergency_stop_fraction': ESTOP_FRACTION,
    }


def _chop_a_session(bars, now):
    """Completed regular-session (09:30-16:00 ET) M1 bars of today with session VWAP + stdev.
    Shared helper for the live chop-day breakout filter, trend upgrade, and counter-trend guard.
    The name is historical (chop filter A was removed 2026-12-06); do not delete this function."""
    from datetime import datetime
    from v11_rules import ET
    from v11_indicators import vwap_bands
    day = datetime.fromtimestamp(now, ET).date(); rows = []
    for b in bars or []:
        try:
            if not all(isinstance(b.get(k), (int, float)) for k in ('ts', 'high', 'low', 'close')) or b['ts'] + 60 > now:
                continue
            d = datetime.fromtimestamp(b['ts'], ET)
            if d.date() != day or not 570 <= d.hour * 60 + d.minute < 960:
                continue
            rows.append({k: b[k] for k in ('ts', 'open', 'high', 'low', 'close', 'volume') if k in b})
        except (TypeError, ValueError, OverflowError, OSError):
            continue
    rows.sort(key=lambda r: r['ts'])
    for r, band in zip(rows, vwap_bands(rows)):
        r['vw'] = band.get('vwap'); r['sd'] = band.get('stdev')
    return rows


def public_entry_filters():
    """Entry filter switches for desk.json / release identity (the dashboard does not render this)."""
    return {'chop_day_break_enabled': CHOP_DAY_BREAK_ENABLED, 'chop_day_h60_pct': CHOP_DAY_H60_PCT,
            'chop_day_or30_pct': CHOP_DAY_OR30_PCT, 'chop_day_break_bars': CHOP_DAY_BREAK_BARS,
            'daytag_em_live': DAYTAG_EM_LIVE, 'daytag_em_a': DAYTAG_EM_A, 'daytag_em_b': DAYTAG_EM_B, 'daytag_em_u': DAYTAG_EM_U,
            'chase15_filter_enabled': CHASE15_FILTER_ENABLED, 'chase15_points': CHASE15_POINTS, 'chase15_pullback_exempt_enabled': CHASE15_PULLBACK_EXEMPT_ENABLED, 'chase15_pullback_points': CHASE15_PULLBACK_POINTS,
            'fill_fix_shadow_enabled': FILL_FIX_SHADOW_ENABLED, 'fill_fix_live_enabled': FILL_FIX_LIVE_ENABLED,
            'day_trend_upgrade_enabled': DAY_TREND_UPGRADE_ENABLED, 'counter_trend_guard_enabled': COUNTER_TREND_GUARD_ENABLED,
            'daily_safety_cap_enabled': DAILY_SAFETY_CAP_ENABLED, 'daily_loss_cap_dollars': DAILY_LOSS_CAP_DOLLARS,
            'daily_max_structure_stops': DAILY_MAX_STRUCTURE_STOPS}


EM_PROVIDER = None     # test / replay hook: callable(day 'YYYY-MM-DD') -> {'em_pct','em_dollars',...} or None
EM_DATA_DIR = None     # default: webull_v12_data next to this file
_EM = {'day': None, 'em': None, 'next_try': 0.0, 'fb_logged': False}


def _daytag_log(day, rec):
    try:
        import json, os, time
        t = rec.get('time')
        if EM_DATA_DIR is None and not (isinstance(t, (int, float)) and abs(time.time() - t) < 86400):
            return   # replays / tests on historical bars must not write into the real data folder
        d = EM_DATA_DIR or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'webull_v12_data')
        with open(os.path.join(d, 'daytag-live-%s.jsonl' % day), 'a', encoding='utf-8') as f:
            f.write(json.dumps(rec, default=str) + '\n')
    except Exception:
        pass


def daytag_em(now):
    """Today's expected move {'em_pct','em_dollars',...} or None. Cached for the day once found; while missing it re-reads the
    option-flow log at most every 20 s (cheap: stops reading at 09:36). Never raises, never calls the network."""
    try:
        import json, os
        from datetime import datetime
        from v11_rules import ET
        day = datetime.fromtimestamp(now, ET).date().isoformat(); m = datetime.fromtimestamp(now, ET); m = m.hour * 60 + m.minute
        if _EM['day'] != day:
            _EM.update(day=day, em=None, next_try=0.0, fb_logged=False)
        if _EM['em'] is not None or m < 575 or now < _EM['next_try']:
            return _EM['em']
        _EM['next_try'] = now + 20.0
        em = None
        if EM_PROVIDER is not None:
            em = EM_PROVIDER(day)
        else:
            import v12_daytag_shadow as dts
            d = EM_DATA_DIR or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'webull_v12_data')
            lines = []
            with open(os.path.join(d, 'option-flow-%s.jsonl' % day), encoding='utf-8') as f:
                for ln in f:
                    try: r = json.loads(ln)
                    except ValueError: continue
                    t = r.get('time')
                    if isinstance(t, (int, float)):
                        x = datetime.fromtimestamp(t, ET)
                        if x.hour * 60 + x.minute >= 576: break
                    lines.append(r)
            em = dts.expected_move(lines, day)
        if isinstance(em, dict) and isinstance(em.get('em_pct'), (int, float)) and em['em_pct'] > 0:
            _EM['em'] = em
            _daytag_log(day, {'event': 'daytag_live_em', 'time': now, **em})
    except Exception:
        pass
    return _EM['em']


def trend_upgrade(rows, px=None, range_pct=None):
    """HNI-45 live chop->trend upgrade. rows = _chop_a_session rows (completed session M1 bars with 'vw').
    Returns None or {'reason', 'at' (bar ts), 'dir'}. Sticky by construction: scans the whole session, so once a
    condition was met earlier today it stays met. Pure; never raises."""
    try:
        if not rows:
            return None
        o = rows[0].get('open', rows[0]['close'])
        hi = lo = None; run_side = None; run = 0
        rp = CHOP_DAY_H60_PCT if range_pct is None else range_pct
        for r in rows:
            hi = r['high'] if hi is None else max(hi, r['high']); lo = r['low'] if lo is None else min(lo, r['low'])
            c = r['close']
            if 100.0 * (hi - lo) / c >= rp - 1e-9:
                d = 'up' if c >= (hi + lo) / 2 else 'down'
                last = rows[-1]; vw = last.get('vw')
                if isinstance(vw, (int, float)):
                    d = 'up' if last['close'] > vw else 'down'
                return {'reason': ('session range %.2f%% >= %.1f%%' % (100.0 * (hi - lo) / c, rp)) if range_pct is None else
                                  ('session range %.2f%% >= %.2f%% (%.1f x EM)' % (100.0 * (hi - lo) / c, rp, DAYTAG_EM_U)), 'at': r['ts'], 'dir': d}
            vw = r.get('vw')
            if not isinstance(vw, (int, float)):
                run_side = None; run = 0; continue
            sd = 1 if c > vw else -1 if c < vw else 0
            if sd == 0 or sd != run_side:
                run_side = sd; run = 1 if sd else 0
            else:
                run += 1
            move = 100.0 * (c - o) / c
            if run_side and run >= DAY_TREND_VWAP_HOLD_BARS and run_side * move >= DAY_TREND_VWAP_MOVE_PCT - 1e-9:
                return {'reason': '%d bars %s VWAP, session move %+.2f%%' % (run, 'above' if run_side > 0 else 'below', move),
                        'at': r['ts'], 'dir': 'up' if run_side > 0 else 'down'}
    except Exception:
        return None
    return None


_DAY_STATE = {'day': None, 'day_type': None, 'trend_dir': None, 'upgraded': False, 'as_of': 0}


def day_state_update(bars, now):
    """HNI-45: engine calls this every few seconds. Caches the day tag for the local gate (same process) and returns a
    transition dict when the tag/direction changed (engine logs it), else None. Fails open (no change)."""
    try:
        from datetime import datetime
        from v11_rules import ET
        ev = chop_day_break_eval('CALL', bars, None, now)
        day = datetime.fromtimestamp(now, ET).date().isoformat()
        new = {'day': day, 'day_type': ev.get('day_type'), 'trend_dir': ev.get('trend_dir'), 'upgraded': bool(ev.get('upgraded')),
               'upgrade_reason': ev.get('upgrade_reason'), 'session_range_pct': ev.get('session_range_pct'), 'as_of': now,
               'tag_rule': ev.get('tag_rule'), 'em_pct': ev.get('em_pct'), 'old_day_type': (ev.get('old_rule') or {}).get('day_type')}
        old = dict(_DAY_STATE)
        _DAY_STATE.clear(); _DAY_STATE.update(new)
        if old.get('day') != day or old.get('day_type') != new['day_type'] or old.get('trend_dir') != new['trend_dir']:
            return {'from': old.get('day_type') if old.get('day') == day else None, 'from_dir': old.get('trend_dir') if old.get('day') == day else None,
                    **{k: new[k] for k in ('day_type', 'trend_dir', 'upgraded', 'upgrade_reason', 'session_range_pct', 'tag_rule', 'em_pct', 'old_day_type')}}
    except Exception:
        return None
    return None


def day_state(now, max_age=120.0):
    """Cached day tag for the local gate; {} if stale/missing (gate then fails open = old behaviour)."""
    s = dict(_DAY_STATE)
    if not s.get('as_of') or not 0 <= now - s['as_of'] <= max_age:
        return {}
    return s


def chop_day_break_eval(side, bars, spy, now, _rule=None):
    """HNI-36 chop-day entry filter. Pure; always returns a dict; 'block' True = refuse the NEW entry.
    Day type: before 10:00 ET unknown (never blocks); 10:00-10:29 chop if the 09:30-09:59 range < CHOP_DAY_OR30_PCT % of
    price; from 10:30 chop if the 09:30-10:29 range < CHOP_DAY_H60_PCT %. On a chop day the entry must be a break-and-hold:
    the last completed M1 close beyond the high (CALL) / low (PUT) of the CHOP_DAY_BREAK_BARS bars before it.
    Trend days are never touched. Same math as /workspace/hni36/work/rules.py (chopblock). Fails open on bad data."""
    out = {'enabled': CHOP_DAY_BREAK_ENABLED, 'block': False, 'would_block': False, 'side': side, 'day_type': 'unknown', 'why': '',
           'tag_rule': 'old'}
    try:
        from datetime import datetime
        from v11_rules import ET
        rule = _rule or ('em' if DAYTAG_EM_LIVE else 'old')   # _rule='old' is the log-only side-by-side shadow of the old 0.6% rule
        em = daytag_em(now) if rule == 'em' else None
        if rule == 'em':
            if em: out.update(tag_rule='em', em_pct=em['em_pct'], em_dollars=em.get('em_dollars'))
            else: out.update(tag_rule='fallback_0.6pct', em_fallback=True)
        if side not in ('CALL', 'PUT'):
            out['why'] = 'no side'; return out
        rows = _chop_a_session(bars, now)
        if len(rows) < 3:
            out['why'] = 'not enough session bars'; return out
        d = datetime.fromtimestamp(now, ET); m = d.hour * 60 + d.minute

        def _rng(a, b):
            w = [r for r in rows if a <= (lambda x: x.hour * 60 + x.minute)(datetime.fromtimestamp(r['ts'], ET)) < b]
            return (max(r['high'] for r in w) - min(r['low'] for r in w), len(w)) if w else (None, 0)
        px = rows[-1]['close']
        if m >= 630:
            rng, n = _rng(570, 630); lim = DAYTAG_EM_B * em['em_pct'] if em else CHOP_DAY_H60_PCT; basis = '09:30-10:29'
        elif m >= 600:
            rng, n = _rng(570, 600); lim = DAYTAG_EM_A * em['em_pct'] if em else CHOP_DAY_OR30_PCT; basis = '09:30-09:59'
        else:
            out['why'] = 'before 10:00 ET (day type unknown)'; return out
        if rng is None or n < 10 or not px:
            out['why'] = 'opening window incomplete (%d bars)' % n; return out
        pct = 100.0 * rng / px; chop = pct < lim
        out.update(day_type='chop' if chop else 'trend', basis=basis, open_range=round(rng, 2), open_range_pct=round(pct, 3), limit_pct=lim)
        prior = rows[-CHOP_DAY_BREAK_BARS - 1:-1]
        sg = 1 if side == 'CALL' else -1
        ext = max(r['high'] for r in prior) if sg > 0 else min(r['low'] for r in prior)
        last = rows[-1]['close']; brk = sg * (last - ext) > 0
        out.update(range_edge=round(ext, 3), last_close=round(last, 3), break_hold=brk, bars=len(rows), last_bar_ts=rows[-1]['ts'])
        hit = chop and not brk
        try:   # HNI-36b shadow fields (log only; replay said neither upgrade nor downgrade helps yet)
            srng = 100.0 * (max(r['high'] for r in rows) - min(r['low'] for r in rows)) / px
            w60 = rows[-60:]; r60 = 100.0 * (max(r['high'] for r in w60) - min(r['low'] for r in w60)) / px
            out.update(session_range_pct=round(srng, 3), range60_pct=round(r60, 3),
                       shadow_upgrade_trend=bool(chop and srng >= CHOP_DAY_SHADOW_UPGRADE_PCT),
                       shadow_downgrade_chop=bool((not chop) and m >= 720 and r60 < CHOP_DAY_SHADOW_DOWNGRADE_PCT and not brk))
        except Exception:
            pass
        if chop and DAY_TREND_UPGRADE_ENABLED and m >= 600:
            up = trend_upgrade(rows, px, DAYTAG_EM_U * em['em_pct'] if em else None)
            if up:
                chop = False; hit = False
                out.update(day_type='trend', upgraded=True, upgrade_reason=up['reason'], upgrade_at=up['at'], trend_dir=up['dir'])
        if not chop and 'trend_dir' not in out:
            vw = rows[-1].get('vw')
            out['trend_dir'] = ('up' if px > vw else 'down') if isinstance(vw, (int, float)) else None
        out['would_block'] = hit; out['block'] = bool(hit and CHOP_DAY_BREAK_ENABLED)
        if rule == 'em':   # side-by-side, log only: what the OLD 0.6% / 1.0% rule would have tagged / blocked on the same bars
            try:
                _o = chop_day_break_eval(side, bars, spy, now, _rule='old')
                out['old_rule'] = {k: _o.get(k) for k in ('day_type', 'would_block', 'upgraded', 'upgrade_reason', 'open_range_pct', 'limit_pct', 'basis')}
            except Exception:
                pass
            if not em and not _EM.get('fb_logged'):
                _EM['fb_logged'] = True
                _daytag_log(_EM.get('day') or '', {'event': 'daytag_live_fallback', 'time': now, 'note': 'EM unavailable: old 0.6% / 1.0% rule used'})
        out['why'] = ('chop day (%s range %.2f%% < %.1f%%) and last M1 close %.2f not beyond the %d-bar %s %.2f' %
                      (basis, pct, lim, last, len(prior), 'high' if sg > 0 else 'low', ext)) if hit else \
                     ('trend day (upgraded from chop: %s)' % out['upgrade_reason'] if out.get('upgraded') else
                      'trend day' if not chop else 'chop day but break-and-hold')
    except Exception as exc:
        out['why'] = 'eval error %s' % type(exc).__name__
    return out


def chop_day_display(bars, now):
    """HNI-38 DISPLAY ONLY (dashboard tag). Never used by any entry/exit path. Reuses chop_day_break_eval for the day type
    ('trend' in code = 'Normal' on screen) and takes the CALL/PUT levels from the CHOP_DAY_BREAK_BARS most recent completed
    M1 bars (a close above the CALL level / below the PUT level = break-and-hold on the next bar). Fails open to Pending."""
    out = {'enabled': True, 'day_type': 'pending', 'label': 'Day: Pending', 'call_level': None, 'put_level': None,
           'open_range_pct': None, 'limit_pct': None, 'shadow_upgrade_trend': False, 'level_bars': 0, 'as_of': now}
    try:
        rows = _chop_a_session(bars, now)
        if rows:
            win = rows[-CHOP_DAY_BREAK_BARS:]
            out.update(call_level=round(max(r['high'] for r in win), 2), put_level=round(min(r['low'] for r in win), 2),
                       level_bars=len(win), last_bar_ts=rows[-1]['ts'])
        ev = chop_day_break_eval('CALL', bars, None, now)
        if ev.get('day_type') in ('chop', 'trend'):
            lab = 'Chop' if ev['day_type'] == 'chop' else ('Trend' if ev.get('upgraded') else 'Normal')
            out.update(day_type=ev['day_type'], label='Day: ' + lab,
                       open_range_pct=ev.get('open_range_pct'), limit_pct=ev.get('limit_pct'), basis=ev.get('basis'),
                       shadow_upgrade_trend=bool(ev.get('shadow_upgrade_trend')), session_range_pct=ev.get('session_range_pct'),
                       upgraded=bool(ev.get('upgraded')), upgrade_reason=ev.get('upgrade_reason'), trend_dir=ev.get('trend_dir'),
                       tag_rule=ev.get('tag_rule'), em_pct=ev.get('em_pct'))
    except Exception as exc:
        out['error'] = type(exc).__name__
    return out


# ---- HNI-43 chase filter (2026-12-03, Cole t1226u "whatever you think"). Evidence: analysis_entries\summary.txt ----
CHASE15_FILTER_ENABLED = True   # LIVE entry-quality filter. False = off (still logs would_block).
CHASE15_POINTS = 2.0            # refuse a NEW entry if SPY already moved >= this many points in the trade's direction ...
CHASE15_PULLBACK_EXEMPT_ENABLED = True  # runner exemption (Cole 2026-12-03): do not block if SPY already pulled back off the 15-bar extreme ...
CHASE15_PULLBACK_POINTS = 0.5   # ... by >= this many points (calls: 15-bar high - price; puts: price - 15-bar low). False = off.
CHASE15_BARS = 15               # ... over the last 15 completed M1 bars (needs 17+ completed bars today, else never blocks)


def chase15_eval(side, bars, now, spy_mid=None):
    """HNI-43. Pure; always returns a dict. mom15 = sign * (close of last completed M1 bar - close of the bar 15 before it),
    sign +1 CALL / -1 PUT: identical to analysis_entries/extract.py (prior = bars with ts+60 <= now; c15 = prior[-16] and
    needs len(prior) > 16). 'block' True when mom15 >= CHASE15_POINTS and the flag is on. Fails open (never blocks)."""
    out = {'enabled': CHASE15_FILTER_ENABLED, 'block': False, 'would_block': False, 'side': side, 'mom15': None,
           'threshold': CHASE15_POINTS, 'why': ''}
    try:
        if side not in ('CALL', 'PUT'):
            out['why'] = 'no side'; return out
        prior = sorted((b for b in bars or [] if isinstance(b.get('ts'), (int, float)) and isinstance(b.get('close'), (int, float))
                        and b['ts'] + 60 <= now), key=lambda b: b['ts'])
        if len(prior) <= CHASE15_BARS + 1:
            out['why'] = 'not enough bars (%d)' % len(prior); return out
        last = prior[-1]['close']; c15 = prior[-(CHASE15_BARS + 1)]['close']
        sg = 1 if side == 'CALL' else -1
        mom = round(sg * (last - c15), 6)
        hit = mom >= CHASE15_POINTS - 1e-9
        win = prior[-CHASE15_BARS:]
        px = spy_mid if isinstance(spy_mid, (int, float)) and spy_mid > 0 else last
        ext = max(b.get('high', b['close']) for b in win) if sg > 0 else min(b.get('low', b['close']) for b in win)
        pull = round(sg * (ext - px), 6)
        out.update(extreme_15=ext, pullback=round(pull, 3), price=round(px, 3), pullback_points=CHASE15_PULLBACK_POINTS)
        exempt = bool(hit and CHASE15_PULLBACK_EXEMPT_ENABLED and pull >= CHASE15_PULLBACK_POINTS - 1e-9)
        out['exempt_pullback'] = exempt
        if exempt:
            hit = False
        out.update(mom15=round(mom, 3), last_close=last, close_15_ago=c15, last_bar_ts=prior[-1]['ts'], bars=len(prior))
        out['would_block'] = hit; out['block'] = bool(hit and CHASE15_FILTER_ENABLED)
        if exempt:
            out['why'] = 'mom15 %+.2f >= %.1f but pulled back %.2f pts off the 15-bar extreme (>= %.1f): runner, allowed' % (mom, CHASE15_POINTS, pull, CHASE15_PULLBACK_POINTS)
        else: out['why'] = ('chase: SPY already moved %+.2f pts %s over the last %d bars (>= %.1f)' % (mom, 'up' if sg > 0 else 'down', CHASE15_BARS, CHASE15_POINTS)) if hit else \
                     ('mom15 %+.2f below %.1f' % (mom, CHASE15_POINTS))
    except Exception as exc:
        out['why'] = 'eval error %s' % type(exc).__name__
    return out


def chase15_reason(ev):
    if not ev or not ev.get('block'):
        return ''
    return 'Chase filter: %s (entry refused)' % ev.get('why', '')


def chop_day_break_reason(ev):
    if not ev or not ev.get('block'):
        return ''
    return 'Chop-day break filter: %s (entry refused)' % ev.get('why', '')


def daily_safety_cap_compute(s, now):
    """Pure: realized P&L and the current run of losing structure-stop exits for the ET day of `now`."""
    day = _et_day(now)
    trades = sorted((t for t in (s or {}).get('trades') or [] if isinstance(t.get('exit_time'), (int, float))
                     and _et_day(t['exit_time']) == day), key=lambda t: t['exit_time'])
    realized = 0.0; streak = 0
    for t in trades:
        pl = _trade_pl(t); realized += pl
        why = str(t.get('reason') or t.get('exit_reason') or '').lower()
        if pl > 0:
            streak = 0
        elif 'structure' in why:
            streak += 1
    hit_loss = realized <= -abs(DAILY_LOSS_CAP_DOLLARS) + 1e-9
    hit_streak = streak >= DAILY_MAX_STRUCTURE_STOPS
    return {'day': day, 'enabled': DAILY_SAFETY_CAP_ENABLED, 'realized': round(realized, 2), 'structure_stop_streak': streak,
            'loss_cap': DAILY_LOSS_CAP_DOLLARS, 'max_structure_stops': DAILY_MAX_STRUCTURE_STOPS,
            'hit': bool(trades) and (hit_loss or hit_streak), 'hit_loss': hit_loss and bool(trades), 'hit_streak': hit_streak, 'trades_today': len(trades)}


def daily_safety_cap_block(s, now):
    """Reason string if the daily safety cap refuses a NEW entry, else ''. Never touches exits."""
    if not DAILY_SAFETY_CAP_ENABLED:
        return ''
    try:
        d = daily_safety_cap_compute(s, now)
    except (KeyError, TypeError, ValueError):
        return ''
    if not d['hit']:
        return ''
    if d['hit_loss']:
        return 'Daily safety cap: realized $%.2f reached -$%.0f; no new entries today' % (d['realized'], DAILY_LOSS_CAP_DOLLARS)
    return 'Daily safety cap: %d losing structure stops in a row; no new entries today' % d['structure_stop_streak']


def session_bars(bars):
    """Only today's bars: yesterday's close says nothing about chop at today's open."""
    if not bars:
        return []
    from datetime import datetime
    from v11_rules import ET
    day = datetime.fromtimestamp(bars[-1]['ts'], ET).date()
    return [b for b in bars[-16:] if datetime.fromtimestamp(b['ts'], ET).date() == day]


def m1_failed_breaks(context):
    """Failed M1 breaks in the last 16 completed bars of today's session (same count as
    v113_evidence.describe(), which the AI receives, but never reaching into yesterday)."""
    bars = (((context or {}).get('frames') or {}).get('M1') or {}).get('bars') or []
    bars = session_bars(bars)
    n = 0
    for i in range(5, len(bars)):
        b = bars[i]; prior = bars[i - 5:i]
        hi = max(x['high'] for x in prior); lo = min(x['low'] for x in prior)
        n += int(b['high'] > hi and b['close'] <= hi) + int(b['low'] < lo and b['close'] >= lo)
    return n


def chop_block(context):
    """Reason string if the chop guard refuses a new entry, else ''."""
    if not CHOP_GUARD_ENABLED:
        return ''
    try:
        n = m1_failed_breaks(context)
    except (KeyError, TypeError, ValueError):
        return ''
    if n >= CHOP_FAILED_BREAKS:
        return 'Local chop guard: %d failed M1 breaks in the last 16 bars (choppy range; entry refused)' % n
    return ''


def profit_lock_reason(position, bid):
    """Reason string if the profit lock should close the position now, else ''."""
    if not PROFIT_LOCK_ENABLED or not position or not isinstance(bid, (int, float)) or bid <= 0:
        return ''
    entry = position.get('entry') or 0
    peak = max(position.get('peak_bid') or 0, bid)
    if entry <= 0 or peak < entry * (1 + PROFIT_LOCK_ACTIVATE):
        return ''
    floor = peak - PROFIT_LOCK_GIVEBACK * (peak - entry)
    if bid <= floor + 1e-9:
        return ('Profit lock: bid %.2f gave back %d%% of the gain from peak %.2f (entry %.2f)'
                % (bid, round(100 * (peak - bid) / (peak - entry)), peak, entry))
    return ''


def option_trail_reason(position, bid):
    """7. Option trail (2026-11-18, Cole's variant A): reason string if the trail should sell now, else ''.
    Same price source as the profit lock: position['peak_bid'] (fresh, delay-0, size>=1 quotes only,
    maintained by the engine) and the current eligible bid. Independent of PROFIT_LOCK_ENABLED."""
    if not OPTION_TRAIL_ENABLED or not position or not isinstance(bid, (int, float)) or bid <= 0:
        return ''
    entry = position.get('entry') or 0
    peak = max(position.get('peak_bid') or 0, bid)
    if entry <= 0 or peak < entry * (1 + OPTION_TRAIL_ARM) - 1e-9:
        return ''
    if bid <= peak * (1 - OPTION_TRAIL_GIVEBACK) + 1e-9:
        return ('Trail +%d/%d: bid %.2f fell %d%% from peak %.2f (entry %.2f)'
                % (round(100 * OPTION_TRAIL_ARM), round(100 * OPTION_TRAIL_GIVEBACK), bid,
                   round(100 * (peak - bid) / peak), peak, entry))
    return ''


def profit_lock_armed(position):
    if not PROFIT_LOCK_ENABLED or not position:
        return False
    entry = position.get('entry') or 0
    return entry > 0 and (position.get('peak_bid') or 0) >= entry * (1 + PROFIT_LOCK_ACTIVATE)


def m1_atr(bars, now=None, n=14):
    """Average true range of the last n completed M1 bars (None if fewer than 3 bars)."""
    done = [b for b in (bars or []) if now is None or b['ts'] + 60 <= now][-(n + 1):]
    if len(done) < 3:
        return None
    trs = [max(b['high'], a['close']) - min(b['low'], a['close']) for a, b in zip(done, done[1:])]
    return sum(trs) / len(trs)


def reversal_track(position, mid, bars, now):
    """Every tick with a trusted SPY mid: remember SPY's best price since entry and the
    M1 ATR at entry (measured once, on the first tick the position is seen)."""
    if not REVERSAL_EXIT_ENABLED or not position or not isinstance(mid, (int, float)) or mid <= 0:
        return
    if position.get('rev_atr') is None:
        try:
            position['rev_atr'] = m1_atr(bars, now) or 0.0
        except (KeyError, TypeError, ValueError):
            position['rev_atr'] = 0.0
    best = position.get('rev_best_spy')
    if not isinstance(best, (int, float)):
        position['rev_best_spy'] = mid
    else:
        position['rev_best_spy'] = max(best, mid) if position.get('side') == 'CALL' else min(best, mid)


def reversal_exit_reason(position, mid, bid):
    """Reason string if the reversal exit should sell now, else ''. Independent of the AI
    structure stop; stands down once the profit lock is armed (the lock trails runners)."""
    if (not REVERSAL_EXIT_ENABLED or not position or not isinstance(mid, (int, float))
            or not isinstance(bid, (int, float)) or bid <= 0):
        return ''
    entry = position.get('entry') or 0
    peak = max(position.get('peak_bid') or 0, bid)
    if entry <= 0 or peak < entry * (1 + REVERSAL_EXIT_ARM):
        return ''
    if PROFIT_LOCK_ENABLED and peak >= entry * (1 + PROFIT_LOCK_ACTIVATE):
        return ''
    atr = position.get('rev_atr') or 0
    best = position.get('rev_best_spy')
    if atr <= 0 or not isinstance(best, (int, float)):
        return ''
    call = position.get('side') == 'CALL'
    pull = (best - mid) if call else (mid - best)
    if pull >= REVERSAL_EXIT_ATR * atr - 1e-9:
        return ('Reversal exit: SPY %.2f %s %.2f off the %s %.2f (%.2fx M1 ATR %.2f); option peak %.2f, entry %.2f'
                % (mid, 'fell' if call else 'bounced', pull, 'high' if call else 'low', best,
                   pull / atr, atr, peak, entry))
    return ''


def defer_ai_exit(position, now):
    """True if an AI EXIT should be deferred by the (default OFF) minimum hold."""
    if AI_EXIT_MIN_HOLD_SECONDS <= 0 or not position:
        return False
    if profit_lock_armed(position):
        return False
    return now - position.get('time', now) < AI_EXIT_MIN_HOLD_SECONDS


# ---------------------------------------------------------------- daily profit lock
def _et_day(t):
    from datetime import datetime
    from v11_rules import ET
    return datetime.fromtimestamp(t, ET).date().isoformat()


def _trade_pl(t):
    v = t.get('net')
    if not isinstance(v, (int, float)):
        v = t.get('gross')
    return float(v) if isinstance(v, (int, float)) else 0.0


def day_lock_compute(s, now):
    """Pure: the day-lock picture for the ET day of `now`, rebuilt from s['trades']."""
    day = _et_day(now)
    g = s.get('account_guard') or {}
    start = g.get('start_equity') if g.get('day') == day else None
    if isinstance(start, (int, float)) and start > 0:
        source = 'Webull start-of-day equity (%s)' % (g.get('baseline_source') or 'account guard')
    else:
        start = DAY_LOCK_FALLBACK_EQUITY if DAY_LOCK_FALLBACK_EQUITY and DAY_LOCK_FALLBACK_EQUITY > 0 else None
        source = 'FALLBACK configured equity (no Webull day-start equity yet)' if start else 'no start equity'
    trades = sorted((t for t in s.get('trades') or [] if isinstance(t.get('exit_time'), (int, float))
                     and _et_day(t['exit_time']) == day), key=lambda t: t['exit_time'])
    threshold = round(start * DAY_LOCK_PERCENT / 100.0, 2) if start else None
    realized = peak = 0.0; hit_at = hit_pl = None
    for t in trades:
        realized += _trade_pl(t); peak = max(peak, realized)
        if hit_at is None and threshold is not None and realized >= threshold - 1e-9:
            hit_at, hit_pl = t['exit_time'], round(realized, 2)
    after = [t for t in trades if hit_at is not None and t.get('time', 0) >= hit_at]
    after_pl = round(sum(_trade_pl(t) for t in after), 2)
    return {'day': day, 'enabled': DAY_LOCK_ENABLED, 'enforce': DAY_LOCK_ENFORCE, 'percent': DAY_LOCK_PERCENT,
            'start_equity': start, 'equity_source': source, 'threshold': threshold,
            'realized': round(realized, 2), 'realized_percent': round(100 * realized / start, 2) if start else None,
            'peak_realized': round(peak, 2), 'hit': hit_at is not None, 'hit_at': hit_at, 'hit_pl': hit_pl,
            'after_trades': len(after), 'after_pl': after_pl,
            'would_have_saved': round(-after_pl, 2) if hit_at is not None else 0.0,
            'trades_today': len(trades)}


def day_lock_text(d):
    if not d or not d.get('enabled'):
        return 'Daily lock OFF'
    mode = 'ENFORCED' if d['enforce'] else 'shadow, not blocking'
    if not d.get('threshold'):
        return 'Daily lock %g%% (%s): waiting for start-of-day equity' % (d['percent'], mode)
    fb = ' [fallback equity]' if d['equity_source'].startswith('FALLBACK') else ''
    if d['hit']:
        if d['enforce']:
            return ('DAILY LOCK HIT (+$%.2f >= +%g%%): new entries blocked for today; open trades managed normally%s'
                    % (d['hit_pl'], d['percent'], fb))
        return ('Daily lock WOULD HAVE HIT (+$%.2f >= +%g%%), not blocking in paper; %d trade(s) after it: %+.2f%s'
                % (d['hit_pl'], d['percent'], d['after_trades'], d['after_pl'], fb))
    return 'Daily lock %g%% (%s): realized %+.2f of +%.2f%s' % (d['percent'], mode, d['realized'], d['threshold'], fb)


def day_lock_block(s, now):
    """Reason string if the ENFORCED daily lock refuses a new entry, else '' (shadow never blocks)."""
    if not (DAY_LOCK_ENABLED and DAY_LOCK_ENFORCE):
        return ''
    try:
        d = day_lock_compute(s, now)
    except (KeyError, TypeError, ValueError):
        return ''
    if d['hit']:
        return 'Daily profit lock: realized +$%.2f reached +%g%% of start equity; no new entries today' % (d['hit_pl'], d['percent'])
    return ''


def day_lock_update(engine, now):
    """Called every engine step: store state on s['day_lock'], log the hit once per day,
    tag positions opened after the hit, and add the lock to the status line once hit."""
    s = engine.s
    if not DAY_LOCK_ENABLED:
        s['day_lock'] = {'enabled': False, 'text': 'Daily lock OFF'}
        return s['day_lock']
    try:
        d = day_lock_compute(s, now)
    except (KeyError, TypeError, ValueError) as exc:
        s['day_lock'] = {'enabled': True, 'text': 'Daily lock unavailable: %s' % type(exc).__name__}
        return s['day_lock']
    prev = s.get('day_lock') or {}
    d['logged_day'] = prev.get('logged_day')
    d['tagged'] = list(prev.get('tagged') or []) if prev.get('day') == d['day'] else []
    if d['hit'] and d['logged_day'] != d['day']:
        engine.event('day_lock_triggered' if d['enforce'] else 'day_lock_would_trigger', now,
                     day=d['day'], percent=d['percent'], threshold=d['threshold'], realized=d['hit_pl'],
                     start_equity=d['start_equity'], equity_source=d['equity_source'], enforced=d['enforce'],
                     hit_at=d['hit_at'],
                     note=('New entries blocked for the rest of the day' if d['enforce'] else
                           'Paper shadow: entries NOT blocked; later entries tagged after_would_be_lock'))
        d['logged_day'] = d['day']
    if d['hit']:
        for name, lane in (s.get('lanes') or {}).items():
            p = lane.get('position')
            if p and p.get('time', 0) >= d['hit_at'] and not p.get('after_would_be_lock'):
                p['after_would_be_lock'] = True
                if p.get('buy_id') not in d['tagged']:
                    d['tagged'].append(p.get('buy_id'))
                    engine.event('day_lock_shadow_entry', now, lane=name, symbol=p.get('symbol'), buy_id=p.get('buy_id'),
                                 entry=p.get('entry'), enforced=d['enforce'], day_realized_at_hit=d['hit_pl'])
        if isinstance(s.get('status'), str) and 'Daily lock' not in s['status'] and 'DAILY LOCK' not in s['status']:
            s['status'] = s['status'] + ' | ' + day_lock_text(d)
    d['text'] = day_lock_text(d)
    s['day_lock'] = d
    return d


def entry_zone_reason(side, mid, low, high, stop, active=True, outside='Current price outside AI approved zone'):
    """V12.4 (2026-11-19) AI entry-zone check. Flag off / bare engine: the original strict check.
    On: the live SPY mid may be up to ENTRY_ZONE_FAVORABLE_TOL past the zone in the trade's
    direction and ENTRY_ZONE_ADVERSE_TOL the other way. Risk is re-checked from the LIVE price:
    the AI stop must be strictly loss-side of the live mid, and the live stop distance may not
    exceed the AI-approved maximum (stop to the zone's far edge) + the favorable tolerance."""
    if not (active and ENTRY_ZONE_TOLERANCE_ENABLED):
        return '' if low <= mid <= high else outside
    fav, adv = float(ENTRY_ZONE_FAVORABLE_TOL), float(ENTRY_ZONE_ADVERSE_TOL)
    if side == 'CALL':
        lo, hi, sign, far = low - adv, high + fav, 1, high
    else:
        lo, hi, sign, far = low - fav, high + adv, -1, low
    if not lo - 1e-9 <= mid <= hi + 1e-9:
        return outside
    live_risk = sign * (mid - stop)
    if live_risk <= 0:
        return 'AI stop not loss-side of live price'
    if live_risk > sign * (far - stop) + fav + 1e-9:
        return 'Live stop distance exceeds AI-approved risk'
    return ''


def zone_overshoot(side, mid, low, high):
    """SPY $ past the zone in the trade direction (0 inside / adverse). For logging."""
    return max(0.0, mid - high) if side == 'CALL' else max(0.0, low - mid)


def entry_cap_extra(side, mid, captured_mid, active=True):
    """Extra option $ allowed on the snapshot price cap: the favorable SPY move since capture
    (an option moves at most $1 per SPY $1). 0 when off or the move was adverse."""
    if not (active and ENTRY_ZONE_TOLERANCE_ENABLED and ENTRY_ZONE_CAP_ADJUST) or captured_mid is None:
        return 0.0
    sign = 1 if side == 'CALL' else -1
    move = max(0.0, sign * (mid - captured_mid))
    return min(move, float(ENTRY_ZONE_FAVORABLE_TOL) + .20)
