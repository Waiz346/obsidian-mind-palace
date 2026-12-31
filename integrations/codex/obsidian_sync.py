"""Codex Stop-hook bridge for Obsidian Mind Palace."""
import json
import os
import sys
from pathlib import Path
from uuid import UUID

PLUGIN_DIR = Path(
    os.environ.get(
        "OBSIDIAN_MEMORY_PLUGIN_DIR",
        str(Path.home() / ".gemini" / "config" / "plugins" / "obsidian-memory"),
    )
).expanduser()
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from core.config import load_config
from core.indexer import MemoryIndexer
from core.parsers.codex import CodexParser
from core.shared import ingest, now, status
from core.vault_manager import VaultManager, scrub_secrets


def sync(event: dict) -> None:
    if event.get("agent_id") or event.get("hook_event_name") != "Stop":
        return
    raw_sid = event.get("session_id")
    if not raw_sid:
        return
    tid = str(UUID(str(raw_sid)))
    cfg = load_config()
    parser = CodexParser(cfg.get("codex_dir"))
    session = next((s for s in parser.list_sessions() if s["id"] == tid), {"id": tid})
    data = parser.parse_session(session)
    if not data or not data["user_requests"]:
        return
    answer = event.get("last_assistant_message")
    if answer:
        data["summary"] = data["summary"].split(" | Outcome:")[0] + " | Outcome: " + scrub_secrets(str(answer))[:600]
        if data["turns"] and data["turns"][-1][1] == "user":
            data["turns"].append((now(), "assistant", str(answer)))
    vault = VaultManager(cfg["vault_path"])
    if ingest(MemoryIndexer(), vault, data, "codex", config=cfg):
        vault.update_map()


if __name__ == "__main__":
    try:
        payload = sys.stdin.read()
        if payload.strip():
            sync(json.loads(payload))
    except Exception as exc:
        status(MemoryIndexer(), "codex", "error " + type(exc).__name__)
        raise
