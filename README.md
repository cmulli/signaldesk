# SignalDesk

**A paper-trading desk for same-day (0DTE) SPY options, built and run with Grok Bot.**

By Cole Mullis ([@Cole_Mullis](https://x.com/Cole_Mullis))

I'm a licensed insurance agent in Dublin, Georgia, a former corporate pilot, and I run Mullis Disposal, a roll-off dumpster business. I'm not a career software engineer. This is what I've been able to build with Grok Bot anyway.

## What it is

SignalDesk runs on my Windows PC. A dedicated Grok Bot starts it, watches it, and improves it day to day. It's paper only. No live money.

- A local AI model (Ollama, running on the PC) combined with rule-based entries and exits
- Live call and put breakout levels
- Day-type tagging (chop or trend), with an upgrade when a quiet morning turns into a real trend, so a chop call doesn't lock the desk out of the move
- A live dashboard with the day type, breakout levels, and a monthly P/L calendar

## How it's improved

- **Shadow first.** New strategy ideas run in shadow mode. They log what they would have done without changing the paper trades.
- **Replay against real data.** One review covered 120 trades across 14 trading days (Nov 16 to Dec 4, 2026). Several ideas were rejected because the replays showed they lost money.
- **Nothing goes live without my OK.**
- **Health checks prove it works.** Pre-market and market-hours checks test each part end to end, including a live reply from the local model, not just a "ready" flag.
- **Post-market on schedule.** The bot writes nightly scorecards and weekly reviews without being asked.

## Run your own

SignalDesk is packaged as a shareable Grok Bot template, so anyone can run their own copy on their own PC and account:

**Template:** https://x.ai/bot/S1tK3dnByE8avYnZiqGo-

## The wider stack

SignalDesk is one piece of a larger personal ops setup. A primary bot handles everyday work and routes specialized jobs to dedicated bots: the trading desk, inbox triage, news, shopping, a family wearable health dashboard that pulls Whoop and Oura data, personal finance, Sleeper fantasy football, and DataAnnotation work. Routines run on schedules. Gmail, Calendar, Drive, and X are connected, and the bots can start and check work on my PC remotely.

Full write-up: [Building with Grok Bot: SignalDesk and a Personal Ops Stack](https://docs.google.com/document/d/1vc1B8EzVS1f_BjvQ3PHF6cN8Rs0U4S_uq-5z40unN3g/edit?usp=sharing)

## What's in this repository

This repo also has the sanitized SignalDesk V12 template from December 6, 2026 (paper only; live trading is locked in code):

- `SETUP_GUIDE.md` — install on a fresh Windows PC, connect a Webull paper account, first run, and verification
- `STRATEGY.md` — the full strategy with the real parameter values
- `OPERATIONS.md` — daily routines, monitoring prompts, rules, and the go-live bar
- `CHANGELOG.md` and `VERSION` — what's in this build
- `code/` — the desk source, plus `code/SignalDesk-SPY-V12/.env.example` and `code/SignalDesk-SPY-V12/config.example`

A zip of this same build is attached to the [v12 release](https://github.com/cmulli/signaldesk/releases/tag/v12). SHA256: `61efe62665adc859dab5443d3133982a3490073b8eac2de8b59edc4fea3eb521`.

On your own copy, fill in the placeholders: `<WEBULL_APP_KEY>`, `<WEBULL_APP_SECRET>` (via `Save-Paper-Keys.cmd`), `<WEBULL_ACCOUNT_LAST4>`, `<OWNER_NAME>`, `<PC_TAILSCALE_NAME>` (via `configure_account.py`), and `<INSTALL_DIR>`, `<GO_LIVE_DATE>`, `<STARTING_BALANCE>` in the docs.
