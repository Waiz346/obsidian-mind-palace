"""Nightly local sync, compression and review. No remote model or auto-promotion."""

import argparse
import sys
from datetime import datetime
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core.config import load_config
from core.vault_manager import VaultManager
from core.indexer import MemoryIndexer
from core.compressor import MemoryCompressor
from core.distiller import MemoryDistiller
from core.session_review import run_review, analyze, counts
from core.shared import status

LOG_FILE = PLUGIN_ROOT / "distiller.log"


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n"
    if LOG_FILE.exists() and LOG_FILE.stat().st_size > 65536:
        tail = LOG_FILE.read_text(encoding="utf-8", errors="replace")[-32768:]
        LOG_FILE.write_text(tail + line, encoding="utf-8")
    else:
        with LOG_FILE.open("a", encoding="utf-8") as output:
            output.write(line)
    if sys.stdout:
        print(line.strip())


def run_distillation(dry_run=False, limit=10, review_only=False):
    config = load_config()
    vault = VaultManager(config["vault_path"])
    index = MemoryIndexer()
    distiller = MemoryDistiller(index.db_path)
    if dry_run:
        pending = analyze(index, distiller, vault, config)
        return dict(status="dry_run", pending=len(pending), counts=counts(pending),
                    sessions=[s["category"] for s in pending[:max(0,limit)]])
    try:
        synced = 0
        if not review_only:
            result = index.sync_all(vault, config.get("antigravity_dir", ""), config.get("codex_dir", ""))
            synced = result["indexed_conversations"]
            if config.get("compression_enabled", True):
                MemoryCompressor(vault, index, config).auto_compress_if_needed()
        report = run_review(index, distiller, vault, config)
        state = (f"Local review · {synced} synced · {report['reviewed']} reviewed · "
                 f"{report['acknowledged']} acknowledged · {report['pending']} pending · "
                 f"{report['flagged']} flagged · {report['context']} context")
        status(index, "nightly", state)
        log(state)
        return dict(status="local_review", updated_rooms=[], **report)
    except Exception as exc:
        state = "Local review failed · " + type(exc).__name__
        status(index, "nightly", state)
        log(state)
        raise


def main():
    parser = argparse.ArgumentParser(description="Sync Mind Palace and prepare local review.")
    parser.add_argument("--dry-run", action="store_true", help="Count a preview without syncing or acknowledging entries.")
    parser.add_argument("--limit", type=int, default=10, help="Preview size for --dry-run.")
    parser.add_argument("--review-only", action="store_true", help="Review current captures without syncing or compressing.")
    args = parser.parse_args()
    result = run_distillation(args.dry_run, args.limit, args.review_only)
    if args.dry_run and sys.stdout:
        print(f"Local review preview: {result['pending']} pending. {result['counts']}")



if __name__ == "__main__":
    main()
