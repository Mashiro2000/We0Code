from __future__ import annotations

import os

# Avoid LiteLLM remote cost-map fetch during import; callers can still override
# this explicitly from the environment before process start.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "true")
