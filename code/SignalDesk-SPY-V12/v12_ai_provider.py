"""V12 AI provider (2026-11-20, owner: "switch to the local AI that doesn't cost anything").

Paid cloud AI is hard-coded off. v11_ai_client.infer/probe_access refuse before any
network I/O, and SPY_V12_TRADER never builds the OpenAI worker. The API key is not touched.
These values cannot be changed by env, config, or assignment.
"""
AI_PROVIDER = 'local'        # fixed: free Ollama on this PC
CLOUD_AI_ENABLED = False     # fixed: paid OpenAI cannot be turned on
LOCAL_DECISIONS_ENABLED = True    # fixed: v12_local_ai.LocalWorker makes entry/exit decisions
OLLAMA_URL = 'http://127.0.0.1:11434'
LOCAL_MODEL = 'qwen3:4b-instruct'
DISABLED_NOTE = 'Cloud AI disabled (v12_ai_provider.CLOUD_AI_ENABLED=False); no OpenAI request made'

def cloud_allowed():
    return False             # hard-coded; assignment to CLOUD_AI_ENABLED or AI_PROVIDER cannot enable it

import sys
from v12_fixed_flags import lock
lock(sys.modules[__name__], {
    'AI_PROVIDER': 'local',
    'CLOUD_AI_ENABLED': False,
    'LOCAL_DECISIONS_ENABLED': True,
})
