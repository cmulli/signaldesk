# V12.4 - AI entry-zone tolerance (2026-11-19, ~10:30 AM ET)

Approved by Cole 10:26 AM ET ("Whatever we need to do to make this work").

## Problem
The AI's ENTER zones are only $0.15-0.20 wide (policy rule) and inference takes 6-8 s. In a fast move SPY
has often already run past the zone *in the trade's direction* by the time the answer arrives, and the engine
threw the entry away ("Current price outside AI approved zone"). Today: 6 such rejections (09:40:48 and
five puts 10:20-10:26) while SPY fell from ~732.6 to ~730.8.

## Rejection table (live SPY mid = nearest logged quote; telemetry/REST samples, up to ~4 s off)
| Time ET | Side | Zone | Stop | Captured mid | Live mid (src, offset) | Past zone (favorable / adverse) | New rule |
|---|---|---|---|---|---|---|---|
| 09:40:07 | PUT | 736.38-736.54 | 737.28 | 736.460 | 735.745 (stream, +12.5 s) | n/a, rejected for "chart changed" (fixed by :05 settle) | - |
| 09:40:48 | PUT | 736.12-736.30 | 737.28 | 736.205 | 736.320 (stream, +2.2 s) | 0 / 0.02 | ACCEPT (adverse slack) |
| 10:20:27 | PUT | 732.55-732.72 | 734.39 | 732.635 | 732.390 (stream, +2.8 s) | 0.16 / 0 | ACCEPT |
| 10:21:12 | PUT | 732.10-732.29 | 733.74 | 732.195 | 732.000 (rest, +0.2 s) | 0.10 / 0 | ACCEPT |
| 10:22:11 | PUT | 732.00-732.18 | 734.39 | 732.085 | 732.125 (rest, +1.9 s)* | 0 / 0 | ACCEPT |
| 10:22:29 | PUT | 731.85-732.04 | 732.76 | 731.945 | 731.660 (stream, +0.3 s) | 0.19 / 0 | ACCEPT |
| 10:26:11 | PUT | 730.80-730.95 | 732.23 | 730.875 | 730.830 (rest, +4.2 s)* | 0 / 0 | ACCEPT |
*Nearest sample shows inside the zone, so at the exact rejection instant SPY was outside it by an unlogged amount
(the rejection proves it). In every case the move was in the put's direction, so all are within +$0.30.
(Rejection events now log spy_mid/zone/stop so future tables are exact.)

## Change (flags in v12_local_rules.py; only active via SPY_V12_TRADER, bare engines keep old behavior)
- `ENTRY_ZONE_TOLERANCE_ENABLED = True`
- `ENTRY_ZONE_FAVORABLE_TOL = 0.30` - SPY $ allowed past the zone in the trade direction (below entry_low for puts, above entry_high for calls)
- `ENTRY_ZONE_ADVERSE_TOL = 0.05` - slack the other way
- `ENTRY_ZONE_CAP_ADJUST = True` - see price cap below

Code:
- `v12_local_rules.py`: flags (lines 86-89); `entry_zone_reason()`, `zone_overshoot()`, `entry_cap_extra()` (end of file).
- `v11_ai_engine.py` line ~271 (AI answer apply): zone check now `local_rules.entry_zone_reason(...)`; rejection event
  carries spy_mid, zone, stop. New event `ai_zone_tolerance_used` when an entry is taken outside the strict zone.
- `v11_ai_engine.py` line 130 (working-order recheck while the buy is pending/sent, which uses 'SPY left AI approved
  entry zone'): same tolerance, otherwise the accepted order would be cancelled on the next tick.
- `v11_ai_engine.py` line ~287: price cap (see below).
- `SPY_V12_TRADER.py` release_identity: entry_zone_tolerance / favorable_tol / adverse_tol / cap_adjust.

## Guardrails (unchanged unless listed)
- Same live SPY quote as before (stream mid), same SPY freshness/trust/spread checks (eligible_gate, apply_decision).
- Risk from the LIVE price: the AI stop must be strictly loss-side of live mid (else "AI stop not loss-side of live
  price"), and the live stop distance may not exceed the AI-approved maximum (stop to the far zone edge) + $0.30.
  Note: the engine has no other stop-distance / max-risk limit for AI entries; premium risk stays bounded by the
  option price cap, the $0.50-$3.00 premium bounds, the spread check, cash reservation and the -50% broker stop.
- Inference stop-breach check, chart-changed check, contract-changed check, chop/day-lock hooks: unchanged.
- Fingerprinted AI files untouched (hashes identical before/after). AI prompt/policy unchanged.

## Option price cap / limit
The limit price was never based on the zone: it is live option ask + $0.01 (prepare_buy). But the reserved cap was
`price_ceiling(snapshot ask + .01)` (= +min($0.10, 5%), max $3.01), and the order is cancelled if live ask + .01 is
above it. A put entered after SPY fell another $0.30 is worth more, so the old cap could kill the entry the tolerance
just allowed. With ENTRY_ZONE_CAP_ADJUST the cap base adds the favorable SPY move since the snapshot (option moves at
most $1 per SPY $1; max $0.50), only in the trade direction. $3.01 hard ceiling, premium bounds and cash checks unchanged.

## Tests
test_v12: 94 OK (84 + 10 new `ZoneTolerance`: put favorable accept, put adverse beyond slack reject, put adverse
within slack accept, call mirror, over-tolerance reject, flag off / bare engine = old strict, risk-from-live-price
reject, price cap follows favorable move only, working-order recheck, defaults + release_identity).
test_v11_ai (legacy V11 suite): 25 failures / 5 errors both before and after this change, identical list (pre-existing).

## Rollback
Set `ENTRY_ZONE_TOLERANCE_ENABLED = False` (strict zone + old cap) and restart while flat, or restore
backups\pre-zone-tol-20261119-1029.
