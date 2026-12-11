# SignalDesk SPY V12 (Webull PAPER only; live trading locked)

## Start / stop (all non-interactive, no admin)
| Action | Double-click / run from this folder |
|---|---|
| Start (detached, opens desk) | `Start-SPY-V12.cmd`  (remote: `Start-SPY-V12.cmd --no-pause`) |
| Stop | `Stop-SPY-V12.cmd` |
| Restart | `Restart-SPY-V12.cmd` |
| Status | `Status-SPY-V12.cmd` |
| Feed check (dry run, no orders, no AI inference, auto-stops) | `Check-SPY-V12-Feed.cmd 180` |

Same commands via Python: `python v12_control.py start|stop|restart|status [--dry-run --seconds N]`.
Python used: `.venv` here, else `..\SignalDesk-SPY-Setup\.venv`.

Desk: http://127.0.0.1:8780 on the PC; phone via Tailscale serve `http://<PC_TAILSCALE_NAME>:8780` (unchanged; proxies to 127.0.0.1:8780).

## Remote diagnosis (HNIC)
* `webull_v12_data\health.json` (every 15 s): process, stream connected + realtime/delayed verdict, last tick age,
  last AI call/result, open positions, broker emergency stops, last error, today's AI spend.
* `webull_v12_data\errors.log` (512 KB x 3, rotated) - errors only.
* `webull_v12_data\events-YYYY-MM-DD.jsonl` - compact event log, 40 MB/day cap, 21 days kept.
* `webull_v12_data\console.log` - supervisor/watchdog messages (2 MB rotated); `trader-console.log` - trader/desk printed output; `supervisor-stderr.log` - watchdog crash text, if any.
* `webull_v12_data\supervisor.json` - pids, restart count.
* Single instance: ports 18782 (supervisor), 18781 (trader), 8780 (desk). Watchdog restarts a crashed trader up to 3x / 30 min.
* Restart is safe: stopping never closes positions; the Webull emergency stop stays working. On start, V12 re-reads Webull positions/open orders and re-verifies each saved stop (or places one) before managing.
* `webull_v12_data\stop-now.request` (created by Stop) asks the trader to exit cleanly.

## What changed from V11.3
1. SPY via Webull push stream (MQTT: QUOTE+SNAPSHOT+TICK) -> local 1/5/15-min bars, VWAP, EMAs every tick.
   REST: history at start/reconnect, one 1-minute bar reconcile per minute, REST depth only when the stream is >5 s stale
   (plus one per minute cross-check). Options stay on REST snapshots (Webull's stream has no options).
2. AI is event-driven (V12.1): a free local live-chart watcher on every SPY tick (momentum burst, M1/M5 break, VWAP cross,
   major level) plus a 10-min safety check, skipped while the chop guard is active; 20-min quiet check outside entries;
   while holding: 15 s heartbeat + SPY move/near-stop/premium move/new M5 bar (never faster than 15 s). $20/day cap kept.
   Local rules in v12_local_rules.py: chop guard OFF, profit lock ON (25%/40%), AI-exit minimum hold OFF,
   daily profit lock +7% realized (SHADOW in paper: logs and tags, never blocks; DAY_LOCK_ENFORCE=True for live).
3. AI deadline 15 s. Slow or failed reply = HOLD (no forced exit, no recovery lockout). Snapshot-id echo mismatch is normalized.
4. No 20% software stop. Broker-held STOP_LOSS at -50% of fill premium placed after every fill; cancelled (and confirmed) before any V12 sell.
   AI structure stop and 3:45 PM ET flat rule unchanged. Entries 9:30-3:00 PM ET unchanged.
5. No daily loss limit. 1 contract per lane.
6. Logs capped/rotated; AI snapshots replaced by compact request summaries; checkpoints every 5 s; 200-OK no longer logged as an error.
7. Paper sandbox endpoint hard-coded; `--dry-run` refuses every order op.
