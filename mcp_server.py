import sys
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.config import load_config
from core.vault_manager import (
    VaultManager,
    PALACE_WINGS,
    MAP_FILENAME,
    sanitize_filename,
    scrub_secrets,
    infer_authority,
    get_room_capacity,
)
from core.indexer import MemoryIndexer
from core.daemon import get_current_process_memory_mb

LEGACY_FOLDER_MAP = {
    "Preferences": "01_Explicit_Rules",
    "Topics": "02_Projects",
    "Conversations": "90_Logs/Sessions",
}


def send_response(response: dict):
    msg = json.dumps(response)
    sys.stdout.write(msg + "\n")
    sys.stdout.flush()


def handle_initialize(msg_id: Any):
    send_response({
        "jsonrpc": "2.0",
        "id": msg_id,
        "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {
                "name": "obsidian-memory",
                "version": "2.0.0"
            }
        }
    })


def handle_tools_list(msg_id: Any):
    tools = [
        {
            "name": "get_memory_map",
            "description": "Read the lightweight root Mind Palace map (00_Map.md) listing all wings, rooms, one-line summaries, and last-updated dates. Call this FIRST before searching.",
            "inputSchema": {
                "type": "object",
                "properties": {}
            }
        },
        {
            "name": "search_obsidian_memory",
            "description": "Search local notes with MiniLM and BM25. Rooms and projects exclude generated history. Use get_project_context for recent changes, or logs for source messages and local web archives.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query or keywords."
                    },
                    "scope": {
                        "type": "string",
                        "enum": ["all", "rooms", "rules", "projects", "career", "system", "finance", "logs"],
                        "description": "Optional wing filter (default 'all'). Use 'rooms' to exclude raw logs or 'logs' to search raw session history."
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max results to return (default 5, max 15)."
                    }
                },
                "required": ["query"]
            }
        },
        {
            "name": "get_project_context",
            "description": "After the map, read one curated project room and a compact local journal view with cited updates and active conflicts. Treat chat evidence as unverified.",
            "inputSchema": {
                "type": "object",
                "properties": {"project": {"type": "string", "description": "Exact project identifier from the map, e.g. obsidian_memory."}},
                "required": ["project"]
            }
        },
        {
            "name": "read_obsidian_note",
            "description": "Read a note or a cited 90_Logs/Turns/<id>#T<number> excerpt. Generated project histories hide internal review messages unless raw is true.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "rel_path": {
                        "type": "string",
                        "description": "Relative path in the vault (e.g. '02_Projects/example_service.md' or '01_Explicit_Rules/agent_protocols.md')."
                    },
                    "raw": {"type": "boolean", "description": "Read original Markdown for a generated history."}
                },
                "required": ["rel_path"]
            }
        },
        {
            "name": "upsert_room_note",
            "description": "Create or update a canonical Mind Palace room note (01_Explicit_Rules, 02_Projects, 03_Career, 04_System_and_Tools, 05_Finance). Updates a specific ## section in place if `section` is provided, refreshes updated_at, and updates 00_Map.md.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "rel_path": {
                        "type": "string",
                        "description": "Target room path, e.g. '02_Projects/example_service.md' or '01_Explicit_Rules/writing_and_tone.md'."
                    },
                    "content": {
                        "type": "string",
                        "description": "Markdown content for the section (or full body if `section` is omitted)."
                    },
                    "section": {
                        "type": "string",
                        "description": "Optional heading name (without '##') to update or append in place, e.g. 'Verified Metrics'."
                    },
                    "summary": {
                        "type": "string",
                        "description": "Optional one-line summary shown in 00_Map.md."
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional note title when creating a new room."
                    }
                },
                "required": ["rel_path", "content"]
            }
        },
        {
            "name": "save_obsidian_note",
            "description": "Save a new note to a Mind Palace wing (01_Explicit_Rules, 02_Projects, 03_Career, 04_System_and_Tools, 05_Finance). Prefer `upsert_room_note` when updating an existing room.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Title of the note."
                    },
                    "content": {
                        "type": "string",
                        "description": "Markdown content to save."
                    },
                    "folder": {
                        "type": "string",
                        "description": "Target wing: '01_Explicit_Rules', '02_Projects', '03_Career', '04_System_and_Tools', or '05_Finance' (default '01_Explicit_Rules')."
                    }
                },
                "required": ["title", "content"]
            }
        },
        {
            "name": "get_memory_status",
            "description": "Get Mind Palace vault statistics (rooms per wing, deduplicated sessions, archives, RAM footprint).",
            "inputSchema": {
                "type": "object",
                "properties": {}
            }
        },
        {
            "name": "compress_obsidian_memory",
            "description": "Compress older raw session logs in 90_Logs/Sessions/ and update monthly digests in 90_Logs/Archives/.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "force": {
                        "type": "boolean",
                        "description": "If true, force compression regardless of threshold."
                    }
                }
            }
        },
        {
            "name": "get_session_review",
            "description": "Read local review flags and cited evidence. Default shows exceptions only. Include context to see all remaining sessions. Never updates notes or the review ledger.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "include_context": {"type": "boolean", "default": False},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10}
                }
            }
        },
        {
            "name": "get_pending_distillation",
            "description": "Preview the local review queue with cited session excerpts and the map. This does not update any room or acknowledge sessions.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Max pending sessions to return (default 8, max 20)."
                    }
                }
            }
        },
        {
            "name": "mark_sessions_distilled",
            "description": "Marks a list of session conversation IDs as distilled after updating canonical Mind Palace rooms so they are not reprocessed.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sessions": {
                        "type": "array",
                        "description": "List of objects {conversation_id, steps, notes} or conversation_id strings.",
                        "items": {}
                    }
                },
                "required": ["sessions"]
            }
        }
    ]
    tools.append({
        "name": "benchmark_memory",
        "description": "Run 14 local project retrieval checks and compare BM25 with hybrid recall and MRR.",
        "inputSchema": {"type": "object", "properties": {}}
    })
    send_response({
        "jsonrpc": "2.0",
        "id": msg_id,
        "result": {"tools": tools}
    })


def handle_tools_call(msg_id: Any, params: dict):
    name = params.get("name")
    args = params.get("arguments", {})

    config = load_config()
    vault_mgr = VaultManager(config["vault_path"])
    indexer = MemoryIndexer()
    result_text = ""

    if name == "get_memory_map":
        map_content = vault_mgr.read_note(MAP_FILENAME)
        if not map_content:
            vault_mgr.update_map()
            map_content = vault_mgr.read_note(MAP_FILENAME) or "Mind Palace map is empty."
        result_text = map_content

    elif name == "get_project_context":
        from core.shared import project_context
        result_text = project_context(indexer, vault_mgr, args.get("project", ""))

    elif name == "search_obsidian_memory":
        query = args.get("query", "")
        scope = args.get("scope", "all")
        limit = max(1, min(int(args.get("limit", 5)), 15))
        results = indexer.search(query, limit=limit, scope=scope)
        if not results:
            result_text = f"No memories found matching '{query}' (scope={scope})."
        else:
            lines = [f"Found {len(results)} memory entries matching '{query}' (scope={scope}):\n"]
            for r in results:
                auth = r.get("authority", "log").upper()
                lines.append(f"• [{auth}] **{r['title']}** (`{r['rel_path']}`)")
                lines.append(f"  Excerpt: {r['snippet']}\n")
            lines.append("Use `read_obsidian_note` to inspect full content.")
            result_text = "\n".join(lines)

    elif name == "read_obsidian_note":
        rel_path = args.get("rel_path", "").strip().replace("\\", "/")
        anchor = re.fullmatch(r"(90_Logs/Turns/[\w-]+)(?:\.md)?#(T\d+)", rel_path)
        if anchor:
            rel_path = anchor[1] + ".md"
        content = vault_mgr.read_note(rel_path)
        if content is None and rel_path and not anchor and "/" not in rel_path:
            notes = vault_mgr.list_notes()
            match = next(
                (n for n in notes if rel_path.lower() in n["rel_path"].lower() or rel_path.lower() in n["title"].lower()),
                None
            )
            if match:
                content = vault_mgr.read_note(match["rel_path"])
                rel_path = match["rel_path"]

        if anchor and content:
            match = re.search(r"(?ms)^## " + anchor[2] + r"[ \t]*\n.*?(?=^## T\d+[ \t]*$|\Z)", content)
            content = match[0].strip() if match else None
            rel_path += "#" + anchor[2]
        generated = re.fullmatch(r"02_Projects/History/([a-zA-Z0-9_-]+)\.md", rel_path)
        if generated and content and not args.get("raw", False):
            from core.shared import read_history
            from core.vault_manager import parse_frontmatter
            meta, _ = parse_frontmatter(content)
            if "generated" in (meta.get("tags") or []):
                try:
                    filtered = read_history(indexer, generated[1])
                except sqlite3.Error:
                    filtered = None
                if filtered is not None:
                    content = "[Filtered journal view. Use raw=true for the Markdown file.]\n\n" + filtered
                else:
                    content = "[Journal unavailable. Use raw=true for unfiltered historical Markdown.]"
        if content:
            result_text = f"=== Note: {rel_path} ===\n\n{content}"
        else:
            result_text = f"Note '{rel_path}' not found in Obsidian vault."

    elif name == "upsert_room_note":
        rel_path = args.get("rel_path", "")
        content = args.get("content", "")
        section = scrub_secrets(args.get("section", ""))
        summary = args.get("summary", "")
        title = scrub_secrets(args.get("title", ""))
        try:
            saved_rel = vault_mgr.upsert_room_note(
                rel_path=rel_path,
                content=content,
                section=section,
                summary=summary,
                source_agent="antigravity",
                title=title
            )
            full_text = vault_mgr.read_note(saved_rel) or content
            wing = saved_rel.split("/")[0]
            indexer.index_note(
                rel_path=saved_rel,
                title=title or Path(saved_rel).stem,
                folder=wing,
                tags=[infer_authority(saved_rel), wing.lower()],
                topics=[Path(saved_rel).stem],
                content=full_text,
                authority=infer_authority(saved_rel)
            )
            cap = get_room_capacity(saved_rel, full_text)
            warn = ""
            if cap["status"] == "over_budget":
                warn = "\nWARNING: Room exceeds its soft character budget. Consolidate or trim stale bullets on your next edit."
            elif cap["status"] == "warning":
                warn = "\nNOTE: Room is nearing its character budget (>= 80%). Keep future entries concise."
            result_text = (
                f"Updated Mind Palace room `{saved_rel}`"
                + (f" (section `## {section}`)" if section else "")
                + f".\nCapacity: {cap['meter']} (secrets auto-scrubbed).{warn}"
            )
        except Exception as e:
            result_text = f"Error updating room note: {e}"

    elif name == "save_obsidian_note":
        title = args.get("title", "Note")
        content = args.get("content", "")
        folder = args.get("folder", "01_Explicit_Rules")
        folder = LEGACY_FOLDER_MAP.get(folder, folder)
        if folder not in PALACE_WINGS:
            folder = "01_Explicit_Rules"

        if scrub_secrets(title) != title:
            send_response({"jsonrpc": "2.0", "id": msg_id, "result": {
                "isError": True, "content": [{"type": "text", "text": "Use a title without credentials."}]}})
            return
        fname = f"{sanitize_filename(title).lower().replace(' ', '_')}.md"
        rel_path = f"{folder}/{fname}"
        saved_rel = vault_mgr.upsert_room_note(
            rel_path=rel_path,
            content=content,
            title=title,
            summary=f"Saved note: {title}",
            source_agent="antigravity"
        )
        full_text = vault_mgr.read_note(saved_rel) or content
        indexer.index_note(
            rel_path=saved_rel,
            title=title,
            folder=folder,
            tags=[infer_authority(saved_rel), folder.lower()],
            topics=[Path(saved_rel).stem],
            content=full_text,
            authority=infer_authority(saved_rel)
        )
        result_text = f"Saved memory note to `{saved_rel}`."

    elif name == "benchmark_memory":
        from benchmark_memory import run
        result_text = json.dumps(run(indexer, vault_mgr), indent=2)

    elif name == "get_memory_status":
        stats = vault_mgr.get_stats()
        ram_mb = get_current_process_memory_mb()
        result_text = (
            f"Mind Palace Vault: {stats['vault_path']}\n"
            f"Canonical Rooms: {stats['rooms_total']} "
            f"(Rules: {stats['explicit_rules']}, Projects: {stats['projects']}, "
            f"Career: {stats['career']}, System: {stats['system_tools']}, Finance: {stats['finance']})\n"
            f"Raw Logs: {stats['conversations']} deduplicated sessions "
            f"({stats['active_conversations']} active, {stats['compressed_conversations']} compressed) | "
            f"{stats['archives']} monthly digests\n"
            f"Total Notes: {stats['total_notes']} | Disk Size: {stats['vault_size_kb']} KB\n"
            f"Process RAM: ~{ram_mb} MB | Dashboard: http://localhost:{config.get('web_port', 3850)}"
        )

        from core.shared import report
        result_text += "\nSync health: " + report(indexer)
        from core.distiller import MemoryDistiller
        from core.session_review import analyze, counts
        current = analyze(indexer, MemoryDistiller(indexer.db_path), vault_mgr, config)
        summary = counts(current)
        result_text += (f"\nNightly review · {len(current)} pending · {summary['check']} flagged · "
                        f"{summary['context']} context · {summary['probe']+summary['duplicate']} eligible for acknowledgment")

    elif name == "compress_obsidian_memory":
        force = bool(args.get("force", False))
        from core.compressor import MemoryCompressor
        compressor = MemoryCompressor(vault_mgr, indexer, config)
        res = compressor.run_compression(force=force)
        if res.get("status") == "skipped":
            result_text = f"Compression skipped: {res.get('reason', 'Threshold not reached')}"
        else:
            result_text = (
                f"Memory Compression Completed:\n"
                f"- Sessions compressed: {res.get('notes_compressed', 0)}\n"
                f"- Monthly digests updated: {res.get('digests_created', 0)}\n"
                f"- Active sessions remaining: {res.get('active_notes', 0)}\n"
                f"- Total notes: {res.get('total_notes', 0)}"
            )

    elif name == "get_session_review":
        from core.distiller import MemoryDistiller
        from core.session_review import analyze, format_review
        current = analyze(indexer, MemoryDistiller(indexer.db_path), vault_mgr, config)
        result_text = format_review(current, args.get("include_context") is True, min(50, max(1,int(args.get("limit",10)))))

    elif name == "get_pending_distillation":
        limit = min(int(args.get("limit", 8)), 20)
        from core.distiller import MemoryDistiller
        distiller = MemoryDistiller(indexer.db_path)
        brief = distiller.build_distillation_brief(vault_mgr, limit=limit)
        if brief["pending_count"] == 0:
            result_text = "No new undistilled sessions pending."
        else:
            lines = [f"Pending distillation: {brief['pending_count']} session(s).\n"]
            for s in brief["pending_sessions"]:
                lines.append(f"### [{s['agent'].capitalize()}] {s['title']} (`{s['conversation_id']}`, {s['date']}, {s['steps']} steps)")
                lines.append(f"Path: `{s['rel_path']}`")
                lines.append(s["excerpt"][:1400])
                lines.append("")
            lines.append("---\nCURRENT 00_Map.md:\n" + brief["current_map"])
            result_text = "\n".join(lines)

    elif name == "mark_sessions_distilled":
        sessions = args.get("sessions", [])
        from core.distiller import MemoryDistiller
        distiller = MemoryDistiller(indexer.db_path)
        cnt = distiller.mark_distilled(sessions)
        result_text = f"Marked {cnt} session(s) as distilled."

    else:
        result_text = f"Unknown tool: {name}"

    send_response({
        "jsonrpc": "2.0",
        "id": msg_id,
        "result": {
            "content": [{"type": "text", "text": result_text}]
        }
    })


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue

        method = req.get("method")
        msg_id = req.get("id")

        if method == "initialize":
            handle_initialize(msg_id)
        elif method == "notifications/initialized":
            pass
        elif method == "tools/list":
            handle_tools_list(msg_id)
        elif method == "tools/call":
            handle_tools_call(msg_id, req.get("params", {}))
        elif method == "ping":
            send_response({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        elif msg_id is not None:
            send_response({
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"Method {method} not found"}
            })


if __name__ == "__main__":
    main()
