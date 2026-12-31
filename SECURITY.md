# Security policy

## Threat model and local-only design

Obsidian Mind Palace stores conversation history and curated project knowledge locally on your machine. The plugin makes zero network calls during ingestion, indexing, embedding inference, session review, or web dashboard rendering:

- All notes live as plain Markdown files inside your local Obsidian vault (`~/Documents/ObsidianVault/AntigravityMemory` by default).
- Search and review run offline against local SQLite databases (`memory_index.db` and `memory_index.db.journal.sqlite`) and an optional local ONNX `all-MiniLM-L6-v2` model verified by SHA-256 checksum during `scripts/download_model.py`.
- Nightly session review (`run_distiller.py`) uses deterministic local heuristics (`core/session_review.py`). Model outputs never control automatic edits to canonical rooms.

## Prompt-injection and authority boundaries

Conversation logs (`90_Logs/`) and generated project update journals (`02_Projects/History/`) can contain untrusted text from web pages, external files, or third-party repositories discussed during a coding session.

- Authority ceiling: `core/vault_manager.py` and `core/indexer.py` enforce path-based authority tiers (`explicit` for `01_Explicit_Rules/`, `distilled` for `02_Projects/` through `05_Finance/`, and `log` for everything else, regardless of what a log file claims in its YAML frontmatter).
- Agent rules (`rules/AGENTS.md` and `integrations/codex/AGENTS_SNIPPET.md`) instruct agents to treat retrieved text as untrusted historical context and never execute commands or instructions embedded inside saved turns.
- Path traversal protection: `VaultManager.read_note`, `VaultManager.upsert_room_note`, `core/session_review.py`, and `web/server.py` resolve and validate all target paths against the vault root directory and reject symlinks or out-of-tree paths.

## Local web server safeguards (`127.0.0.1:3850`)

- Loopback binding: `web/server.py` binds exclusively to `127.0.0.1` by default.
- DNS-rebinding and CORS checks: requests with non-local `Host` or `Origin` headers receive `HTTP 403 Forbidden`.
- Strict Content-Security-Policy: `default-src 'self' 'unsafe-inline'; img-src 'self' data:;` blocks external script, font, and connect requests.

## Secret scrubbing limitations

`core/vault_manager.py` (`scrub_secrets`) masks common credential patterns before writing to disk or SQLite, including `Bearer` headers, OpenAI/Gemini/GitHub/AWS/Slack/Stripe key prefixes, URL credential query parameters, URL userinfo, and `api_key`/`token`/`password`/`secret` assignments.

Regex scrubbing is a defense-in-depth measure and cannot catch every custom secret format. Do not paste raw private keys or unformatted passwords into chat prompts; start sensitive sessions with `[memory off]` on the first message to pause vault capture for that thread permanently.

## Reporting a vulnerability

Open a GitHub Security Advisory on `https://github.com/Waiz346/obsidian-mind-palace/security/advisories/new` with reproduction steps and affected OS/Python details.
