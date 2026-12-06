"""V12 logging: size-capped event log, separate error log, compact AI records, health.json.

- events-YYYY-MM-DD.jsonl is capped (EVENT_FILE_CAP). After the cap, only
  essential events (orders, fills, AI decisions, errors) are written to a
  numbered overflow file; high-volume telemetry is dropped and counted.
- Files older than RETENTION_DAYS are removed from this V12 data folder only.
- errors.log is a small rotating text log (ERROR_CAP x ERROR_BACKUPS).
- Full AI request packets are never written; ai_snapshot rows are reduced to
  a compact summary suitable for later local-model evaluation.
"""
import json
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from v11_rules import ET

EVENT_FILE_CAP = 40 * 1024 * 1024
OVERFLOW_CAP = 20 * 1024 * 1024
RETENTION_DAYS = 21
ERROR_CAP = 512 * 1024
ERROR_BACKUPS = 3
ESSENTIAL = {'order_intent', 'broker_result', 'buy', 'sell', 'exit_trigger', 'entry_requested', 'entry_cancelled',
             'ai_decision_record', 'ai_api_result', 'ai_action', 'ai_action_rejected', 'ai_unavailable',
             'review_required', 'estop', 'trader_start', 'trader_shutdown', 'release_identity',
             'stream_error', 'stream_restart', 'stream_subscribed', 'daily_profit_lock', 'account_action',
             'day_lock_would_trigger', 'day_lock_triggered', 'day_lock_shadow_entry'}
DROP = {'ai_history'}  # full bar dumps; history is re-fetchable
LOW_PRIORITY = {'telemetry', 'option_quotes', 'SPY_bars', 'entry_check', 'rest_depth', 'stream_status'}


def _compact_number(v):
    return round(v, 4) if isinstance(v, float) else v


def summarize_packet(packet):
    """Compact input summary of an AI request (no bars, no account ids)."""
    spy = packet.get('spy') or {}
    ctx = packet.get('context') or {}
    frames = ctx.get('frames') or {}
    ind = {k: {n: _compact_number(x) for n, x in (frames.get(k, {}).get('indicators') or {}).items()
               if not isinstance(x, (list, dict))} for k in ('M1', 'M5', 'M15')}
    lanes = {}
    for name, lane in (packet.get('lanes') or {}).items():
        p = lane.get('position') or None
        lanes[name] = {'held': bool(p), 'symbol': p.get('symbol') if p else None, 'entry': p.get('entry') if p else None,
                       'stop_spy': p.get('stop_spy') if p else None,
                       'bid': (lane.get('quote') or {}).get('bid'), 'ask': (lane.get('quote') or {}).get('ask')}
    return {'snapshot_id': packet.get('snapshot_id'), 'captured_at': packet.get('captured_at'),
            'trigger': packet.get('review_trigger'), 'spy_bid': spy.get('bid'), 'spy_ask': spy.get('ask'),
            'vwap': (packet.get('vwap') or {}).get('value'), 'indicators': ind,
            'candidates': sorted((packet.get('candidates') or {}).keys())[:12], 'lanes': lanes,
            'evidence_hash': packet.get('evidence_hash')}


class EventLog:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.dropped = {}
        self.last_prune = 0

    def path(self, day, part=0):
        return self.folder / (f'events-{day}.jsonl' if part == 0 else f'events-{day}.part{part}.jsonl')

    def write(self, row):
        event = row.get('event')
        if event in DROP:
            return False
        if event == 'ai_snapshot' and 'packet' in row:
            row = {'event': 'ai_request_summary', 'time': row.get('time'), **summarize_packet(row['packet'])}
        day = datetime.now(ET).date().isoformat()
        line = (json.dumps(row, default=str, allow_nan=False) + '\n').encode()
        with self.lock:
            main = self.path(day)
            size = main.stat().st_size if main.exists() else 0
            target = main
            if size + len(line) > EVENT_FILE_CAP:
                if event not in ESSENTIAL and not str(event).startswith(('ai_', 'estop', 'broker')):
                    self.dropped[event] = self.dropped.get(event, 0) + 1
                    return False
                target = self.path(day, 1)
                if target.exists() and target.stat().st_size + len(line) > OVERFLOW_CAP:
                    self.dropped[event] = self.dropped.get(event, 0) + 1
                    return False
            with open(target, 'ab') as f:
                f.write(line)
            if time.time() - self.last_prune > 3600:
                self.prune()
        return True

    def prune(self):
        self.last_prune = time.time()
        cutoff = (datetime.now(ET) - timedelta(days=RETENTION_DAYS)).date().isoformat()
        for p in self.folder.glob('events-*.jsonl'):
            day = p.name[7:17]
            if len(day) == 10 and day < cutoff:
                try:
                    p.unlink()
                except OSError:
                    pass


class ErrorLog:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.last = {}

    def write(self, source, message, throttle=60):
        now = time.time()
        key = (source, message)
        with self.lock:
            if now - self.last.get(key, 0) < throttle:
                return
            self.last[key] = now
            if len(self.last) > 500:
                self.last = dict(sorted(self.last.items(), key=lambda kv: kv[1])[-250:])
            try:
                if self.path.exists() and self.path.stat().st_size > ERROR_CAP:
                    for i in range(ERROR_BACKUPS - 1, 0, -1):
                        a, b = self.path.with_suffix(f'.log.{i}'), self.path.with_suffix(f'.log.{i+1}')
                        if a.exists():
                            os.replace(a, b)
                    os.replace(self.path, self.path.with_suffix('.log.1'))
                stamp = datetime.now(ET).strftime('%Y-%m-%d %H:%M:%S ET')
                with open(self.path, 'a', encoding='utf-8') as f:
                    f.write(f'{stamp} [{source}] {message}\n')
            except OSError:
                pass

    def tail(self, n=1):
        try:
            lines = self.path.read_text(encoding='utf-8', errors='replace').splitlines()
            return lines[-n:]
        except OSError:
            return []


def write_health(path, health):
    tmp = Path(str(path) + '.tmp')
    data = json.dumps(health, default=str, allow_nan=False, indent=1).encode()
    for _ in range(4):
        try:
            with open(tmp, 'wb') as f:
                f.write(data)
            os.replace(tmp, path)
            return True
        except OSError:
            time.sleep(.05)
    return False
