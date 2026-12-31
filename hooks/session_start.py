import sys
import json
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.config import load_config
from core.vault_manager import VaultManager
from core.indexer import MemoryIndexer
from core.daemon import ensure_server_running

def main():
    try:
        config = load_config()
        # 1. Ensure the web server daemon is running in background
        ensure_server_running()

        # 2. Incremental sync of any conversations
        if config.get("auto_sync_on_start", True):
            vault_mgr = VaultManager(config["vault_path"])
            indexer = MemoryIndexer()
            indexer.sync_all(vault_mgr, config.get("antigravity_dir", ""), config.get("codex_dir", ""))

            # 3. Check threshold compression
            from core.compressor import MemoryCompressor
            compressor = MemoryCompressor(vault_mgr, indexer, config)
            compressor.auto_compress_if_needed()
    except Exception as e:
        from core.shared import status
        status(MemoryIndexer(), "startup", "error " + type(e).__name__)

    # Antigravity hook stdout contract
    print(json.dumps({}))

if __name__ == "__main__":
    main()
