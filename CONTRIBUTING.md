# Contributing

Contributions that improve retrieval accuracy, cross-platform compatibility, parser resilience, or local review precision are welcome.

## Design invariants

Please keep these architectural rules intact when submitting changes:

1. Zero required dependencies for core operation. The MCP server, SQLite FTS5 BM25 search, session compressor, nightly local reviewer, and web interface must run on the Python 3.10+ standard library alone. Optional packages (`numpy`, `onnxruntime`, `tokenizers`, `psutil`) must degrade gracefully to BM25 or stdlib fallbacks when absent.
2. Strictly offline runtime. Do not introduce runtime calls to remote LLM APIs, telemetry endpoints, or external CDNs.
3. No automatic LLM writes to canonical rooms. `01_Explicit_Rules/` through `05_Finance/` are updated only through explicit tool calls (`upsert_room_note`, `save_obsidian_note`) or direct edits in Obsidian / the local web editor. Background tasks may only write `authority: log` artifacts and acknowledge verified duplicate conversations or exact test probes.
4. Stable turn anchors. Once a public turn is recorded at `90_Logs/Turns/<cid>.md#T<pos>`, later sync passes must not shift its `#T<pos>` number.

## Local development and testing

Run the full offline regression suite and synthetic retrieval benchmark before opening a pull request:

```bash
python -m unittest discover -s tests -p "test_*.py" -v
python benchmark_memory.py --synthetic
python install.py --doctor
```

All tests create disposable temporary directories and never touch your personal Obsidian vault or agent session history.

## Privacy check before committing

Never commit `*.db`, `*.sqlite*`, `config.json`, `*.log`, or real conversation transcripts. If adding parser fixtures to `tests/`, use synthetic conversation IDs and placeholder text.
