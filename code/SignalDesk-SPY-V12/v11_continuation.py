"""Bounded continuation setup memory. Completed bars only; no order access."""
from v11_indicators import continuation_pattern

MAX_PULLBACK_BARS = 5
SETUP_LIFETIME = 8 * 60


def advance_setup(setup, bars, now, retired, seed_detector=continuation_pattern):
    """Return (candidate, reason, transition). Retired IDs cannot re-arm.

    A seed has the existing three-bar trend and ten-bar breakout requirement.
    Its breakout level and original trend boundary stay fixed. Before the first
    completed resumption bar, controlled pullback bars may extend the INITIAL
    stop. Once an entry exists this module never modifies its stop.
    """
    transition = None
    if setup is None:
        seed = seed_detector(bars)
        if not seed:
            return None, 'Waiting for VWAP-aligned trend and controlled 1–5 bar pullback', None
        if seed['id'] in retired:
            return None, 'Previous setup attempted/expired; see entry history for fill status', None
        setup = {**seed, 'confirm': 0, 'confirm_source': 0,
                 'expires_at': seed['pullback_start'] + SETUP_LIFETIME,
                 'stage': 'pullback', 'created_at': now}
        transition = 'armed'
    else:
        setup = dict(setup)

    def end(reason):
        if setup['id'] not in retired:
            retired.append(setup['id'])
        return None, reason, {'action': 'retired', 'id': setup['id'], 'reason': reason}

    if now >= setup['expires_at']:
        return end('Continuation expired after 8 minutes; waiting for fresh structure')
    following = [b for b in bars if b['ts'] >= setup['pullback_start']]
    if (not following or following[0]['ts'] != setup['pullback_start'] or
            any(b['ts']-a['ts'] != 60 for a, b in zip(following, following[1:]))):
        return end('Continuation invalidated: missing structure bars')
    sign = 1 if setup['side'] == 'CALL' else -1
    for b in following:
        if b.get('vwap') is None or sign*(b['close']-b['vwap']) <= 0:
            return end('Continuation invalidated: completed close crossed VWAP')
        adverse = b['low'] if sign == 1 else b['high']
        if sign*(adverse-setup['trend_boundary']) <= 0:
            return end('Continuation invalidated: original trend structure broken')
    new = [b for b in following if b['ts'] > setup['last_bar']]
    for b in new:
        if setup['stage'] == 'pullback':
            directional_extreme = b['high'] if sign == 1 else b['low']
            if sign*(directional_extreme-setup['level']) >= .05-1e-9:
                setup['stage'] = 'resumption'
            else:
                setup['bars'] += 1
                if setup['bars'] > MAX_PULLBACK_BARS:
                    return end('Continuation expired: more than 5 pullback bars')
                adverse = b['low'] if sign == 1 else b['high']
                proposed = adverse - sign*.05
                setup['stop_spy'] = (min(setup['stop_spy'], proposed) if sign == 1
                                     else max(setup['stop_spy'], proposed))
        # After resumption, the pullback stop is frozen. A wick through it
        # invalidates the pending setup, matching the existing live exit rule.
        if setup['stage'] == 'resumption':
            adverse = b['low'] if sign == 1 else b['high']
            if sign*(adverse-setup['stop_spy']) < 0:
                return end('Continuation invalidated: resumption failed at pullback stop')
        setup['last_bar'] = b['ts']
        setup['confirm'] = 0
        setup['confirm_source'] = 0
        setup.pop('direction_previous',None)
        transition = 'updated'
    message = (f"{setup['side']}: {setup['stage']}, {setup['bars']} pullback bars; "
               f"break {setup['level']:.2f}, initial stop {setup['stop_spy']:.2f}; "
               f"expires in {max(0, int(setup['expires_at']-now))}s")
    event = {'action': transition, 'setup': dict(setup)} if transition else None
    return setup, message, event
