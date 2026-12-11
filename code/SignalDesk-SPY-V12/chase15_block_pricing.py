"""AFTER-CLOSE, LOG-ONLY pricing of chase-filter (HNI-43) blocks. Never trades.
Same engine and rules as chop_block_pricing.py, fed by the 'chase15_filter' events the desk logs.
Only DECISIVE blocks (the chase filter was the reason the entry was refused) are priced.
Usage (V12 folder, venv python):  python chase15_block_pricing.py [YYYY-MM-DD ...]   (default: today ET)
Writes webull_v12_data/chase15-block-pricing-DATE.jsonl and .json (summary.scorecard_line is the 4:15 line)."""
import sys
import chop_block_pricing as P

P.EVENT_NAME = 'chase15_filter'
P.FILE_PREFIX = 'chase15-block-pricing'
P.LABEL = 'Chase filter'
P.REQUIRE_DECISIVE = True

if __name__ == '__main__':
    P.main(sys.argv[1:])
