"""One chat call through the EXLerate proxy (litellm), with retries. The adjuster's only
outside dependency: when it fails for good the caller falls back (adjuster.py)."""

import os
import time

RETRIES = 3
BACKOFF_SEC = (1.0, 3.0)
TIMEOUT_SEC = 45


class LLMUnavailable(RuntimeError):
    """The model couldn't be reached or didn't answer after the retries."""


def chat(model: str, system: str, user: str, *, max_tokens: int = 700) -> str:
    """A temperature-0 call; the reply text. Raises LLMUnavailable."""
    import litellm  # imported here so the pure parts of the package need no model client

    last = None
    for attempt in range(RETRIES):
        try:
            r = litellm.completion(
                model=model,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
                temperature=0,
                max_tokens=max_tokens,
                timeout=TIMEOUT_SEC,
                api_base=os.environ["LITELLM_PROXY_API_BASE"],
                api_key=os.environ["LITELLM_PROXY_API_KEY"],
            )
            text = r.choices[0].message.content
            if text and text.strip():
                return text
            last = RuntimeError("empty reply")
        except Exception as exc:  # noqa: BLE001 - any failure of the call is 'unavailable'
            last = exc
        if attempt < RETRIES - 1:
            time.sleep(BACKOFF_SEC[min(attempt, len(BACKOFF_SEC) - 1)])
    raise LLMUnavailable(f"{type(last).__name__}: {last}")
