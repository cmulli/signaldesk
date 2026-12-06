"""V12 PAPER limits (event-driven AI; slow/failed replies are HOLD, never forced exits)."""
REVISION = 'v12.0'
RESPONSE_SECONDS = 15.0            # OpenAI reply deadline (was 8 s in V11.3)
PROCESS_SECONDS = 16.0             # parent-enforced worker deadline
BENCHMARK_SECONDS = 15.0
HELD_REQUEST_SECONDS = 60.0        # held heartbeat (triggers can ask sooner, never < 15 s apart)
MANAGEMENT_APPLY_SECONDS = 17.0    # valid reply within 15 s; fresh option quote may follow within 17 s
EVENT_REQUEST_SECONDS = 15.0
FLAT_REQUEST_SECONDS = 60.0        # minimum gap between flat (entry-seeking) calls
ENTRY_SEND_SECONDS = 3.0           # Maximum queue/quote wait after accepted ENTER.
DAILY_DOLLARS = 0.0                # 2026-11-20: $0 - cloud AI off (owner); was 20.0
MANAGEMENT_RESERVE_DOLLARS = 2.0
HELD_REVIEW_STALE_SECONDS = 150.0  # new entries pause if a held lane has had no applied review this long

# AI absence alone never closes a position in V12.
DEGRADED_REVIEW_SECONDS = 10**9
RECOVERY_REVIEWS = 1
