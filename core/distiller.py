import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional

from .config import DB_FILE_PATH
from .indexer import ManagedConnection
from .policy import review_session, internal_message
from .vault_manager import VaultManager, parse_frontmatter, MAP_FILENAME, get_room_capacity


class MemoryDistiller:
    """
    Deterministic state tracker for Layer 3 asynchronous memory distillation.
    Tracks which 90_Logs/Sessions/ notes have already been distilled into
    canonical Mind Palace rooms (02_Projects, 03_Career, 04_System_and_Tools, 05_Finance)
    for a local review queue. Acknowledging a session does not edit a room.
    """

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = str(db_path or DB_FILE_PATH)
        self._init_table()

    def _get_conn(self):
        con = sqlite3.connect(self.db_path, timeout=10, factory=ManagedConnection)
        con.row_factory = sqlite3.Row
        return con

    def _init_table(self):
        with self._get_conn() as con:
            con.execute("""
                CREATE TABLE IF NOT EXISTS distillation_history (
                    conversation_id TEXT PRIMARY KEY,
                    step_count INTEGER DEFAULT 0,
                    distilled_at TEXT,
                    notes TEXT DEFAULT ''
                );
            """)
            con.commit()

    def get_distilled_map(self) -> Dict[str, int]:
        with self._get_conn() as con:
            rows = con.execute("SELECT conversation_id, step_count FROM distillation_history;").fetchall()
            return {r["conversation_id"]: (r["step_count"] or 0) for r in rows}

    def _journal(self):
        """Keep cited updates available even when a session preview is compressed."""
        path = Path(self.db_path + ".journal.sqlite")
        if not path.is_file():
            return {}, set()
        previews = {}
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            paused = {r[0] for r in db.execute("SELECT cid FROM paused")} if "paused" in tables else set()
            if "turns" not in tables:
                return {}, paused
            for cid, pos, stamp, role, summary, claims in db.execute(
                "SELECT cid,pos,stamp,role,summary,claims FROM turns ORDER BY cid,pos"
            ):
                if cid in paused or role not in ("user", "assistant") or internal_message(summary):
                    continue
                entry = previews.setdefault(cid, {})
                item = (pos, stamp, role, summary)
                entry[role] = item
                if claims != "[]" and role == "user":
                    entry["claim"] = item
        return previews, paused

    def get_pending_sessions(
        self,
        vault_mgr: VaultManager,
        limit: int = 10,
        min_steps: int = 1,
        only_uncompressed: bool = False
    ) -> List[Dict[str, Any]]:
        """
        Returns sessions in 90_Logs/Sessions/ that have not been distilled yet
        with new public messages or an unreviewed local summary, newest first.
        """
        distilled = self.get_distilled_map()
        previews, paused = self._journal()
        pending: List[Dict[str, Any]] = []

        if not vault_mgr.sessions_dir.exists():
            return pending

        files = sorted(vault_mgr.sessions_dir.glob("*.md"), key=lambda p: p.name, reverse=True)
        for f in files:
            try:
                raw = f.read_text(encoding="utf-8", errors="replace")
                meta, body = parse_frontmatter(raw)
                if review_session(meta):
                    continue
                cid = str(meta.get("id") or f.stem)
                if cid in paused:
                    continue
                if meta.get("compressed") in ("true", True) and (only_uncompressed or cid not in previews):
                    continue
                try:
                    steps = int(meta.get("steps", 0))
                except Exception:
                    steps = 0

                if steps < min_steps:
                    continue

                prev_steps = distilled.get(cid)
                if prev_steps is not None and steps <= prev_steps:
                    continue
                excerpt = body[:1600]
                stamp = str(meta.get("updated_at") or meta.get("date") or f.name[:10])
                if cid in previews:
                    evidence = sorted(set(previews[cid].values()))
                    excerpt = "\n".join(f"[[90_Logs/Turns/{cid}#T{pos}]] {role} · {text[:330]}"
                                        for pos, _, role, text in evidence)
                    stamp = evidence[-1][1]
                pending.append({
                    "conversation_id": cid,
                    "rel_path": f"90_Logs/Sessions/{f.name}",
                    "title": str(meta.get("title") or f.stem),
                    "agent": str(meta.get("agent") or "antigravity"),
                    "date": str(meta.get("date") or f.name[:10]),
                    "steps": steps,
                    "previous_distilled_steps": prev_steps,
                    "excerpt": excerpt,
                    "stamp": stamp,
                })
            except (OSError, ValueError):
                continue
        return sorted(pending, key=lambda item: item["stamp"], reverse=True)[:max(0, limit)]

    def mark_distilled(self, records: List[Dict[str, Any]]) -> int:
        """
        Marks sessions as distilled. Each item may be a dict with
        {'conversation_id': str, 'steps': int, 'notes': str} or a plain conversation_id string.
        """
        now = datetime.now().isoformat()
        count = 0
        with self._get_conn() as con:
            for item in records:
                if isinstance(item, str):
                    cid, steps, notes = item, 0, ""
                else:
                    cid = str(item.get("conversation_id", "")).strip()
                    steps = int(item.get("steps", 0) or 0)
                    notes = str(item.get("notes", ""))
                if not cid:
                    continue
                if not steps:
                    row = con.execute("SELECT step_count FROM sync_history WHERE conversation_id=?", (cid,)).fetchone()
                    if not row:
                        continue
                    steps = row["step_count"]
                con.execute("""
                    INSERT INTO distillation_history (conversation_id, step_count, distilled_at, notes)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(conversation_id) DO UPDATE SET
                        step_count=MAX(distillation_history.step_count, excluded.step_count),
                        distilled_at=excluded.distilled_at,
                        notes=excluded.notes;
                """, (cid, steps, now, notes))
                count += 1
            con.commit()
        return count

    def build_distillation_brief(self, vault_mgr: VaultManager, limit: int = 8) -> Dict[str, Any]:
        """Build a local review brief without changing the review ledger."""
        pending = self.get_pending_sessions(vault_mgr, limit=limit)
        map_text = vault_mgr.read_note(MAP_FILENAME) or ""
        return {
            "pending_count": len(pending),
            "pending_sessions": pending,
            "current_map": map_text,
            "map_capacity": get_room_capacity(MAP_FILENAME, map_text),
            "generated_at": datetime.now().isoformat(),
        }

    def get_status(self, vault_mgr: VaultManager) -> Dict[str, Any]:
        with self._get_conn() as con:
            row = con.execute(
                "SELECT COUNT(*) as cnt, MAX(distilled_at) as last_run FROM distillation_history;"
            ).fetchone()
        pending = self.get_pending_sessions(vault_mgr, limit=2**31-1)
        return {
            "distilled_sessions_total": row["cnt"] if row else 0,
            "last_distilled_at": row["last_run"] if row else None,
            "pending_sessions_count": len(pending),
        }
