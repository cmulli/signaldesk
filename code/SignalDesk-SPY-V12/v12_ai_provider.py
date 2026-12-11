"""V12 AI provider switch (2026-11-20, Cole: "switch to the local AI that doesn't cost anything").

CLOUD_AI_ENABLED is a hard kill switch: v11_ai_client.infer/probe_access refuse before any
network I/O, and SPY_V12_TRADER never builds the OpenAI worker unless cloud_allowed().
The API key is not touched. Rollback: set AI_PROVIDER='cloud' and CLOUD_AI_ENABLED=True.
"""
AI_PROVIDER = 'local'        # 'local' = free Ollama on this PC; 'cloud' = paid OpenAI
CLOUD_AI_ENABLED = False     # hard kill switch for every paid OpenAI request
LOCAL_DECISIONS_ENABLED = True    # True = v12_local_ai.LocalWorker makes entry/exit decisions; False = AI off (no entries, host exits only)
OLLAMA_URL = 'http://127.0.0.1:11434'
LOCAL_MODEL = 'qwen3:4b-instruct'
DISABLED_NOTE = 'Cloud AI disabled (v12_ai_provider.CLOUD_AI_ENABLED=False); no OpenAI request made'

def cloud_allowed():
    return bool(CLOUD_AI_ENABLED) and AI_PROVIDER == 'cloud'
