# client/

The simulated adjuster (06), called by the coordinator in `run/`. It has no MCP connection.

    extract (model: message -> attributes) -> decide (code, 06 §3.2-3.3) -> word (model)

- `extract.py`, `prompts/extract.md`: the model reads the message into strict JSON, checked
  against closed lists; it never picks a decision.
- `decide.py`: a pure function of the attributes and the brief. No text processing.
- `wording.py`, `prompts/wording.md`: rephrases the fixed text from `data/replies.json`; a guard
  falls back to the fixed text. `fallback()` is the "not available" reply (R10-1).
- `adjuster.py`: `Adjuster.respond(...)`; never raises for a model failure.
- `cache.py`, `llm.py`: the cache (`adjuster_cache.json`) and one `litellm` call with retries,
  `LITELLM_PROXY_API_BASE` / `LITELLM_PROXY_API_KEY`.
- `data/`: closed lists, few-shot examples, the example table (`examples.jsonl`), `probes.jsonl`
  (39 messages, measurement only), and the example brief.

Changing the prompt, examples or lists changes the extractor version
(`resources.extractor_version()`); re-pin it in the manifests and recompile briefs. Checks:
`uv run pytest` here (offline), and `examples/toy-02/adjuster_check.py` (needs the proxy).
