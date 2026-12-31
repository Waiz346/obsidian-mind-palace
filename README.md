# Obsidian Mind Palace

Local-only, low-memory long-term memory shared between **Google Antigravity** and **OpenAI Codex**, backed by a plain-Markdown **Obsidian vault**, stemmed **SQLite FTS5 BM25**, optional local **ONNX MiniLM** passage embeddings, turn-cited project histories, and an air-gapped web dashboard on `http://127.0.0.1:3850`.

Zero external Python packages are required for core operation (`Python 3.10+` standard library). Installing the optional `[embeddings]` extra enables local hybrid Reciprocal Rank Fusion (RRF) search with `all-MiniLM-L6-v2` on CPU.

## Why Mind Palace instead of flat chat RAG

Dumping raw chat transcripts into an embedding store mixes stale guesses, half-finished debugging turns, and prompt-injected logs with verified project decisions. Obsidian Mind Palace separates **curated state** from **raw evidence** across three strict authority tiers:

```mermaid
flowchart TD
    AG["Google Antigravity<br/>(SessionStart & Stop hooks)"] --> ING["Local Shared Ingestor<br/>secret scrubber + turn journal"]
    CDX["OpenAI Codex<br/>(Stop hook & SQLite reader)"] --> ING

    ING --> TURNS["90_Logs/Turns/&lt;cid&gt;.md<br/>Stable #T1..#Tn citations"]
    ING --> SESS["90_Logs/Sessions/<br/>Deduplicated session logs"]
    ING --> HIST["02_Projects/History/&lt;project&gt;.md<br/>Generated updates & claim conflict tracker"]

    MAP["00_Map.md<br/>Compact root index (~1K tokens)"] --> R1["01_Explicit_Rules/<br/>authority: explicit"]
    MAP --> R2["02_Projects/ .. 05_Finance/<br/>authority: distilled"]
    R2 -. "get_project_context()" .-> HIST
    HIST -. "read_obsidian_note(#Tn)" .-> TURNS
```

1. **Compact map-first navigation (`00_Map.md`):** Agents read `00_Map.md` (~500 to 1,000 tokens) first to see every wing, canonical room, one-line summary, character budget meter, and update date before opening only the room they need.
2. **Enforced authority order (`Current prompt > 01_Explicit_Rules > 02..05 Distilled Rooms > 90_Logs`):** Curated rooms outrank raw transcripts in both BM25 and hybrid RRF scoring. Path-based authority ceilings prevent any log file from escalating itself to `distilled` or `explicit` via frontmatter.
3. **Verifiable turn anchors and conflict detection:** Every public turn is saved with a permanent `[[90_Logs/Turns/<id>#T<n>]]` anchor. Structured lines (`Fact: key = value`, `Decision: key = value`, `Correction: key = value`) are tracked per project across both assistants, flagging cross-session conflicts until superseded by a user `Correction:`.
4. **Offline rule-based nightly review:** `run_distiller.py` syncs new turns, compresses older session previews into monthly digests, auto-acknowledges only verified byte-identical duplicate chats and test probes, and flags user preferences, facts, or corrections for human/agent review without ever sending notes to a remote LLM API or auto-editing curated rooms.

## Vault layout

```text
AntigravityMemory/
├── 00_Map.md                       # Auto-maintained root index with room capacity meters
├── 01_Explicit_Rules/              # authority: explicit (3,000 char soft budget/room)
│   └── agent_protocols.md
├── 02_Projects/                    # authority: distilled (5,000 char soft budget/room)
│   ├── example_service.md          # Canonical verified state, metrics, paths, commits
│   └── History/                    # authority: log (auto-generated per named project)
│       └── example_service.md
├── 03_Career/                      # authority: distilled (4,500 char soft budget/room)
├── 04_System_and_Tools/            # authority: distilled (4,000 char soft budget/room)
├── 05_Finance/                     # authority: distilled (4,000 char soft budget/room)
└── 90_Logs/                        # authority: log (search-only evidence tier)
    ├── Sessions/                   # Deduplicated session summaries (auto-compressed)
    ├── Turns/                      # Turn-numbered public messages (#T1, #T2, ...)
    └── Archives/                   # Consolidated YYYY-MM - Monthly Digest.md tables
```

## Quickstart

### 1. Initialize vault and install for Antigravity and Codex

```bash
git clone https://github.com/Waiz346/obsidian-mind-palace.git
cd obsidian-mind-palace

# Install plugin into ~/.gemini/config/plugins/obsidian-memory, wire Codex hooks/MCP, and seed starter vault:
python install.py --all --doctor
```

To customize the Obsidian vault location:

```bash
python install.py --vault "~/Documents/ObsidianVault/MindPalace" --all
```

Open the vault folder in [Obsidian](https://obsidian.md) to browse `00_Map.md`, edit rooms directly, or view backlinks.

### 2. Optional: enable local ONNX MiniLM hybrid embeddings

Core BM25 retrieval works immediately with zero third-party packages. To add local semantic passage search (`all-MiniLM-L6-v2` on CPU via ONNX Runtime):

```bash
pip install ".[embeddings]"
python scripts/download_model.py
python install.py --doctor
```

On the 14-query synthetic project benchmark (`python benchmark_memory.py --synthetic`), stemmed BM25 and Hybrid MiniLM + BM25 both achieve `1.000` Recall@5 and `1.000` MRR@5, with cached full-vault hybrid queries completing in ~130 to 165 ms across ~1,000 notes (~18 to 31 MB process RAM).

### 3. Optional: schedule nightly offline compression and review

```bash
# Print the OS-specific scheduler command (Windows schtasks, macOS LaunchAgent, Linux cron):
python install.py --schedule

# Or register directly (Windows / macOS):
python install.py --apply-schedule
```

## Dynamic project attribution

You do not need to edit Python code when starting a new project. Conversations are attributed in priority order:

1. **Explicit thread tag:** Start the first message of any chat with `[project: my_project]` (or `/plan [project: my_project]`) on its own line.
2. **Project room frontmatter (`02_Projects/<slug>.md`):** Add optional `keywords` and `workspaces` lists to any project room's YAML frontmatter:
   ```yaml
   ---
   title: "Payment Gateway Service"
   wing: "02_Projects"
   authority: "distilled"
   summary: "Go + Postgres payment settlement service."
   keywords:
     - "payment-gateway"
     - "settlement ledger"
   workspaces:
     - "payment-gateway-svc"
   ---
   ```
   Conversations matching those keywords or opened inside matching workspace directories (detected from Antigravity `conversation_summaries.db` and Codex `state_*.sqlite` `threads.cwd`) automatically append turn-cited updates to `02_Projects/History/payment_gateway.md`.
3. **Config overrides:** Add `"project_rules": {"slug": "regex"}` or `"workspace_rules": {"slug": "path-regex"}` in `config.json`.

## In-chat controls

- **Opt out a thread (`[memory off]`):** Start any user message with `[memory off]` to permanently pause capture and indexing for that conversation ID across both Antigravity and Codex.
- **Structured claims:** Put `Fact: key = value` or `Decision: key = value` on its own line to record an explicit claim in `02_Projects/History/<project>.md`. If two sessions report conflicting values for the same key, `get_project_context` highlights `conflict — review` until a user message records `Correction: key = value`.

## MCP tools (12 tools)

| Tool | Description |
| :--- | :--- |
| `get_memory_map` | Read `00_Map.md` first to view all wings, rooms, summaries, capacity meters, and dates. |
| `get_project_context` | Read `02_Projects/<project>.md` paired with recent turn-cited journal updates and claim conflicts. |
| `read_obsidian_note` | Read any note or specific turn anchor (`90_Logs/Turns/<id>#T<n>`). |
| `search_obsidian_memory` | Hybrid MiniLM + stemmed FTS5 BM25 search scoped to `all`, `rooms`, `rules`, `projects`, `career`, `system`, `finance`, or `logs`. |
| `upsert_room_note` | Create or update a canonical room (or a single `## Section` in place), scrub secrets, and refresh `00_Map.md`. |
| `save_obsidian_note` | Save a new room note inside `01_Explicit_Rules` through `05_Finance`. |
| `get_session_review` | Read flagged sessions (facts, corrections, preferences, unverified claims) with `#T<n>` citations. |
| `get_pending_distillation` | Preview undistilled sessions alongside `00_Map.md`. |
| `mark_sessions_distilled` | Mark reviewed conversation IDs and step counts as distilled in `distillation_history`. |
| `get_memory_status` | Inspect room counts, deduplicated session totals, sync channel health, DB size, and RAM usage. |
| `compress_obsidian_memory` | Compress older session previews and rebuild `90_Logs/Archives/YYYY-MM - Monthly Digest.md`. |
| `benchmark_memory` | Run the 14-query project retrieval benchmark (or custom `benchmark_queries` from vault frontmatter). |

## Air-gapped web dashboard (`http://127.0.0.1:3850`)

The background daemon starts automatically on `SessionStart` (or manually via `python web/server.py`) and serves a local dark-mode dashboard with zero external CDN or font requests:

- Browse `00_Map.md`, canonical rooms, project histories, Antigravity/Codex sessions, and monthly digests.
- Run scoped hybrid searches with highlighted excerpts.
- Click `[[wikilinks]]` and `[[90_Logs/Turns/<cid>#T12]]` citations to jump directly to the cited turn.
- Inspect the live Local Review queue and channel sync health, edit notes in place (with automatic secret scrubbing and `00_Map.md` refresh), or open any note directly in the native Obsidian desktop app.
- Explore the force-directed Mind Palace graph.

## Running tests

```bash
python -m unittest discover -s tests -p "test_*.py" -v
python benchmark_memory.py --synthetic
```

## License

Released under the [MIT License](LICENSE). See [SECURITY.md](SECURITY.md) for privacy, loopback security, and prompt-injection boundary details.
