"""Template helper (added for the clone package, not part of the original V12 desk).

Fills the three placeholders the template ships with:
  <WEBULL_ACCOUNT_LAST4>  last 4 characters of the Webull PAPER cash account number (v11_broker.py
                          only trades an INDIVIDUAL_CASH / CASH account whose number ends with this)
  <OWNER_NAME>            first name used in the local AI's system prompt
  <PC_TAILSCALE_NAME>     this PC's Tailscale machine name (README / read-only monitor hint only)

Usage (run once, from this folder, while the trader is stopped):
  python configure_account.py --last4 AB12 --owner Alex --tailscale-name my-pc
Run the test suite afterwards:  python -m unittest test_v12 test_v11
"""
import argparse, re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EXTS = {'.py', '.pyw', '.md', '.html', '.js', '.json', '.cmd', '.ps1'}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--last4', required=True, help='last 4 characters of the paper CASH account number')
    ap.add_argument('--owner', required=True, help='owner first name for the AI prompt')
    ap.add_argument('--tailscale-name', default='localhost', help='PC name on your tailnet')
    a = ap.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9]{4}', a.last4):
        raise SystemExit('--last4 must be exactly 4 letters/digits')
    if not re.fullmatch(r"[A-Za-z][A-Za-z .'-]{0,30}", a.owner):
        raise SystemExit('--owner must be a plain name')
    subs = {'<WEBULL_ACCOUNT_LAST4>': a.last4.upper(), '<OWNER_NAME>': a.owner, '<PC_TAILSCALE_NAME>': a.tailscale_name}
    changed = 0
    for p in ROOT.rglob('*'):
        if p.suffix.lower() not in EXTS or not p.is_file() or p.name == Path(__file__).name:
            continue
        with open(p, encoding='utf-8', newline='') as f:
            text = f.read()
        new = text
        for k, v in subs.items():
            new = new.replace(k, v)
        if new != text:
            with open(p, 'w', encoding='utf-8', newline='') as f:
                f.write(new)
            changed += 1; print('updated', p.relative_to(ROOT))
    print('%d files updated' % changed)

if __name__ == '__main__':
    main()
