import sys
import os
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.config import load_config
from core.vault_manager import VaultManager, LOGS_SESSIONS_REL
from core.indexer import MemoryIndexer
from core.parsers.antigravity import AntigravityParser
from core.compressor import MemoryCompressor


def main():
    payload = {}
    try:
        if not sys.stdin.isatty():
            raw_input = sys.stdin.read()
            if raw_input.strip():
                payload = json.loads(raw_input)
    except Exception:
        payload = {}

    cid = payload.get("conversationId")
    transcript_path = payload.get("transcriptPath")

    try:
        config = load_config()
        if config.get("auto_sync_on_prompt", True):
            vault_mgr = VaultManager(config["vault_path"])
            indexer = MemoryIndexer()

            if cid and transcript_path and os.path.exists(transcript_path):
                parser = AntigravityParser(antigravity_dir=config.get("antigravity_dir"))
                parsed = parser.parse_session({
                    "id": cid,
                    "transcript_path": transcript_path
                })

                if parsed:
                    from core.shared import ingest
                    if ingest(indexer, vault_mgr, parsed, "antigravity"):
                        vault_mgr.update_map()
            else:
                indexer.sync_all(vault_mgr)

            compressor = MemoryCompressor(vault_mgr, indexer, config)
            compressor.auto_compress_if_needed()
    except Exception as exc:
        from core.shared import status
        status(MemoryIndexer(), "antigravity", "error " + type(exc).__name__)

    print(json.dumps({}))


if __name__ == "__main__":
    main()
