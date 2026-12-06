"""Start-SPY-V12 / INSTALL-AND-START helper (rewritten 2026-11-25, HNI-17).

Makes sure local Ollama answers http://127.0.0.1:11434/api/tags (starts it if not), waits until
it answers, confirms qwen3:4b-instruct is listed, and warms it with a real tiny chat call
(keep_alive 8h, same num_ctx as the desk). Prints the model's actual reply. Never fatal: V12
still starts; with no local AI the desk blocks entries (no entry without AI) and the
supervisor's Ollama guard keeps retrying and restarting Ollama.
"""
import sys, time
import v12_ollama_guard as G


def main():
    st = G.ensure(wait=120, warm_timeout=240)
    G.write_status({**st, 'restarts': 0, 'down_since': None if st['ollama_up'] else time.time()})
    if not st['ollama_up']:
        print('Local AI: NOT READY - V12 will start but entries stay blocked until Ollama answers '
              '(the supervisor guard keeps retrying).', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
