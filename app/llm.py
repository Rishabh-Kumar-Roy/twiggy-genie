"""Optional LLM phrasing layer.

The Genie agent is fully functional with no API key (deterministic NLU +
template replies), which keeps the live link free of any paid dependency.
If LLM_API_KEY is set, an OpenAI-compatible model may rephrase the reply
for warmth — but only the wording. Every number in the original reply must
survive the rephrase, and confirmation language must be preserved, or the
original text is used unchanged. The LLM never chooses dishes, never calls
tools and can never bypass a guardrail or a confirmation.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request


def llm_configured() -> bool:
    return bool(os.environ.get("LLM_API_KEY"))


def _numbers(text: str) -> list[str]:
    return re.findall(r"\d+(?:\.\d+)?", text)


def maybe_rephrase(reply: str) -> str:
    api_key = os.environ.get("LLM_API_KEY")
    if not api_key or not reply:
        return reply
    base_url = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.environ.get("LLM_MODEL", "gpt-4o-mini")
    payload = {
        "model": model,
        "temperature": 0.4,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Rephrase this food-ordering assistant reply to sound warm and natural. "
                    "Keep every dish name, price, total, time and question exactly as written. "
                    "Do not add new dishes, offers or promises. Reply with only the rephrased text."
                ),
            },
            {"role": "user", "content": reply},
        ],
    }
    try:
        request = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=json.dumps(payload).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=6) as response:
            data = json.loads(response.read().decode())
        text = data["choices"][0]["message"]["content"].strip()
    except Exception:
        return reply
    # Safety checks: numbers and confirmation intent must survive verbatim.
    if not text or _numbers(text) != _numbers(reply):
        return reply
    if "confirm" in reply.lower() and "confirm" not in text.lower():
        return reply
    if "?" in reply and "?" not in text:
        return reply
    return text
