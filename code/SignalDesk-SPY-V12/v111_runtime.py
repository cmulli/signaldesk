"""Called under the market lock; sample evaluation time after quote publication."""
import time

def evaluate_market(engine,market,ai_result=None,clock=time.time):
    now=clock()
    engine.step(now,market['spy'],market['options'],market['contracts'],market['bars'],market['bars_received'],ai_result=ai_result)
    return now
