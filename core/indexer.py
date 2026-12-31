import os
import re
import sqlite3
from contextlib import nullcontext
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Any, Optional

from .config import load_config, DB_FILE_PATH
from .vault_manager import (
    VaultManager,
    PALACE_WINGS,
    LOGS_SESSIONS_REL,
    LOGS_ARCHIVES_REL,
    MAP_FILENAME,
    infer_authority,
    parse_frontmatter,
)
from .parsers import get_registered_parsers
from .policy import normalized_query, scope_sql

SCOPE_PREFIXES: Dict[str, List[str]] = {
    "rules": ["01_Explicit_Rules/"],
    "projects": ["02_Projects/"],
    "career": ["03_Career/"],
    "system": ["04_System_and_Tools/"],
    "finance": ["05_Finance/"],
    "rooms": [f"{w}/" for w in PALACE_WINGS],
    "logs": ["90_Logs/", "Palace/"],
}

_STOPWORDS = {
    "a", "about", "an", "and", "are", "as", "at", "be", "by", "can", "did", "do",
    "does", "for", "from", "get", "had", "has", "have", "her", "his", "how", "in",
    "into", "is", "it", "its", "let", "may", "not", "of", "on", "or", "our", "out",
    "put", "say", "see", "she", "some", "that", "the", "their", "them", "then",
    "there", "these", "this", "to", "too", "use", "was", "way", "were", "what",
    "when", "where", "which", "who", "will", "with", "you", "your",
}


def _fts_term(word: str) -> str:
    """Return an FTS5 token or safe morphological stem prefix without over-broadening short acronyms."""
    if len(word) <= 3 or word.isdigit():
        return f'"{word}"'
    stem = word
    for suffix in ("iness", "ying", "ment", "tion", "ions", "ing", "ies", "ed", "es"):
        if stem.endswith(suffix) and len(stem) - len(suffix) >= 4:
            stem = stem[: -len(suffix)]
            return f'"{stem}"*'
    if stem.endswith("s") and not stem.endswith(("ss", "us", "is")) and len(stem) >= 5:
        return f'"{stem[:-1]}"*'
    return f'"{stem}"*' if len(stem) >= 5 else f'"{stem}"'


class ManagedConnection(sqlite3.Connection):
    """A single transaction per context. Release Windows file handles on exit."""
    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self.close()


class MemoryIndexer:
    def __init__(self, db_path: Optional[str] = None):
        self.db_path = str(db_path or DB_FILE_PATH)
        self.init_db()

    def get_connection(self):
        con = sqlite3.connect(self.db_path, timeout=10, factory=ManagedConnection)
        con.row_factory = sqlite3.Row
        return con

    def init_db(self):
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS notes (
                    rowid INTEGER PRIMARY KEY AUTOINCREMENT,
                    rel_path TEXT UNIQUE,
                    title TEXT,
                    folder TEXT,
                    authority TEXT DEFAULT 'log',
                    tags TEXT,
                    topics TEXT,
                    content TEXT,
                    updated_at TEXT
                );
            """)
            # Safe schema migration for existing DBs
            cols = {r["name"] for r in cur.execute("PRAGMA table_info(notes);").fetchall()}
            if "authority" not in cols:
                cur.execute("ALTER TABLE notes ADD COLUMN authority TEXT DEFAULT 'log';")

            cur.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
                    title,
                    content,
                    tags,
                    topics,
                    content='notes',
                    content_rowid='rowid'
                );
            """)
            cur.execute("""
                CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
                    INSERT INTO notes_fts(rowid, title, content, tags, topics)
                    VALUES (new.rowid, new.title, new.content, new.tags, new.topics);
                END;
            """)
            cur.execute("""
                CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
                    INSERT INTO notes_fts(notes_fts, rowid, title, content, tags, topics)
                    VALUES ('delete', old.rowid, old.title, old.content, old.tags, old.topics);
                END;
            """)
            cur.execute("""
                CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE ON notes BEGIN
                    INSERT INTO notes_fts(notes_fts, rowid, title, content, tags, topics)
                    VALUES ('delete', old.rowid, old.title, old.content, old.tags, old.topics);
                    INSERT INTO notes_fts(rowid, title, content, tags, topics)
                    VALUES (new.rowid, new.title, new.content, new.tags, new.topics);
                END;
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sync_history (
                    conversation_id TEXT PRIMARY KEY,
                    step_count INTEGER,
                    last_synced TEXT,
                    rel_path TEXT
                );
            """)
            sh_cols = {r["name"] for r in cur.execute("PRAGMA table_info(sync_history);").fetchall()}
            if "rel_path" not in sh_cols:
                cur.execute("ALTER TABLE sync_history ADD COLUMN rel_path TEXT;")
            con.commit()

    def index_note(
        self,
        rel_path: str,
        title: str,
        folder: str,
        tags: List[str],
        topics: List[str],
        content: str,
        authority: Optional[str] = None,
        *, connection=None
    ):
        norm_rel = rel_path.replace("\\", "/")
        ceiling = infer_authority(norm_rel)
        auth = "log" if ceiling == "log" or authority == "log" else ceiling
        updated_at = datetime.now().isoformat()
        tags_str = " ".join(tags)
        topics_str = " ".join(topics)
        with (self.get_connection() if connection is None else nullcontext(connection)) as con:
            cur = con.cursor()
            cur.execute("""
                INSERT INTO notes (rel_path, title, folder, authority, tags, topics, content, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rel_path) DO UPDATE SET
                    title=excluded.title,
                    folder=excluded.folder,
                    authority=excluded.authority,
                    tags=excluded.tags,
                    topics=excluded.topics,
                    content=excluded.content,
                    updated_at=excluded.updated_at
                WHERE (notes.title,notes.folder,notes.authority,notes.tags,notes.topics,notes.content)
                   IS NOT (excluded.title,excluded.folder,excluded.authority,excluded.tags,excluded.topics,excluded.content);
            """, (norm_rel, title, folder, auth, tags_str, topics_str, content, updated_at))

    def delete_note(self, rel_path: str):
        norm_rel = rel_path.replace("\\", "/")
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("DELETE FROM notes WHERE rel_path = ? OR rel_path = ?;", (norm_rel, norm_rel.replace("/", "\\")))
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='mini_vectors'").fetchone():
                con.execute("DELETE FROM mini_vectors WHERE path=?", (norm_rel,))
            con.commit()

    def get_sync_record(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        with self.get_connection() as con:
            cur = con.cursor()
            row = cur.execute(
                "SELECT conversation_id, step_count, last_synced, rel_path FROM sync_history WHERE conversation_id = ?;",
                (conversation_id,)
            ).fetchone()
            return dict(row) if row else None

    def record_sync(self, conversation_id: str, step_count: int, rel_path: Optional[str] = None):
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("""
                INSERT INTO sync_history (conversation_id, step_count, last_synced, rel_path)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(conversation_id) DO UPDATE SET
                    step_count=MAX(sync_history.step_count, excluded.step_count),
                    last_synced=excluded.last_synced,
                    rel_path=COALESCE(excluded.rel_path, sync_history.rel_path)
                WHERE excluded.step_count >= sync_history.step_count;
            """, (conversation_id, step_count, datetime.now().isoformat(), rel_path))
            con.commit()

    def prune_missing_notes(self, vault_mgr: VaultManager) -> int:
        removed = 0
        with self.get_connection() as con:
            cur = con.cursor()
            rows = cur.execute("SELECT rel_path FROM notes;").fetchall()
            for r in rows:
                rp = r["rel_path"].replace("\\", "/")
                if not (vault_mgr.vault_path / rp).exists():
                    cur.execute("DELETE FROM notes WHERE rel_path = ?;", (r["rel_path"],))
                    removed += 1
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='mini_vectors'").fetchone():
                con.execute("DELETE FROM mini_vectors WHERE path NOT IN (SELECT rel_path FROM notes)")
            con.commit()
        return removed

    def reindex_vault(self, vault_mgr: VaultManager) -> int:
        """Publish one complete view. An interrupted rebuild retains the old index."""
        with self.get_connection() as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("CREATE TEMP TABLE seen(path TEXT PRIMARY KEY)")
            notes = vault_mgr.list_notes()
            for n in notes:
                rel = n["rel_path"]
                content = vault_mgr.read_note(rel)
                if content is None:
                    raise OSError(f"Note disappeared during rebuild: {rel}")
                meta, _ = parse_frontmatter(content)
                tags, topics = meta.get("tags", []), meta.get("topics", [])
                self.index_note(rel, str(meta.get("title") or n["title"]), n["folder"],
                                [tags] if isinstance(tags, str) else tags,
                                [topics] if isinstance(topics, str) else topics,
                                content, meta.get("authority") or n["authority"], connection=con)
                con.execute("INSERT INTO seen VALUES (?)", (rel,))
            con.execute("DELETE FROM notes WHERE rel_path NOT IN (SELECT path FROM seen)")
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='mini_vectors'").fetchone():
                con.execute("DELETE FROM mini_vectors WHERE path NOT IN (SELECT path FROM seen)")
            return len(notes)

    def scope_filter(self, scope):
        return scope_sql(scope, SCOPE_PREFIXES)

    def search(self, query, limit=10, scope="all", *, backend_counts=None):
        from .hybrid import hybrid
        return hybrid(self, normalized_query(query), limit, (scope or "all").strip().lower(),
                      backend_counts=backend_counts)

    def _run_fts(self, fts_expr: str, scope: str, limit: int) -> List[Dict[str, Any]]:
        clause, params = self.scope_filter(scope)
        sql = f"""
            SELECT n.rel_path, n.title, n.folder, n.authority, n.topics, n.tags,
                   snippet(notes_fts, 1, '<b>', '</b>', '...', 18) AS snippet,
                   bm25(notes_fts) + CASE n.authority WHEN 'explicit' THEN -12.0
                                       WHEN 'distilled' THEN -6.0 ELSE 0.0 END AS weighted_rank
            FROM notes_fts JOIN notes n ON n.rowid = notes_fts.rowid
            WHERE notes_fts MATCH ? AND ({clause})
            ORDER BY weighted_rank, n.rel_path LIMIT ?
        """
        with self.get_connection() as con:
            rows = con.execute(sql, [fts_expr, *params, limit]).fetchall()
        return [dict(rel_path=r["rel_path"], title=r["title"], folder=r["folder"],
                     authority=r["authority"] or infer_authority(r["rel_path"]),
                     snippet=r["snippet"], topics=(r["topics"] or "").split(),
                     tags=(r["tags"] or "").split()) for r in rows]

    def lexical(self, query: str, limit: int = 10, scope: str = "all", *, relaxed=False) -> List[Dict[str, Any]]:
        """Literal/stemmed FTS terms, preserving 3-letter acronyms and recovering multi-word room queries."""
        raw_words = list(dict.fromkeys(re.findall(r"[^\W_]+", normalized_query(query).casefold())))[:32]
        if not raw_words or limit < 1:
            return []
        norm_scope = (scope or "all").strip().lower()
        if relaxed:
            words = [w for w in raw_words if len(w) >= 3 and w not in _STOPWORDS]
            if len(words) < 2:
                return []
            return self._run_fts(" OR ".join(_fts_term(w) for w in words), norm_scope, limit)

        content_words = [w for w in raw_words if w not in _STOPWORDS] or raw_words
        strict_hits = self._run_fts(" AND ".join(_fts_term(w) for w in content_words), norm_scope, limit)
        if len(strict_hits) >= limit or len(content_words) < 3 or norm_scope in ("all", "logs"):
            return strict_hits

        # Scoped room/project fallback for natural-language multi-term queries
        disc_words = [w for w in content_words if len(w) >= 3]
        if len(disc_words) < 2:
            return strict_hits
        seen = {r["rel_path"] for r in strict_hits}
        fallback_hits = self._run_fts(" OR ".join(_fts_term(w) for w in disc_words), norm_scope, limit)
        combined = list(strict_hits)
        for hit in fallback_hits:
            if hit["rel_path"] not in seen:
                combined.append(hit)
                seen.add(hit["rel_path"])
                if len(combined) >= limit:
                    break
        return combined

    def sync_all(self, vault_mgr: VaultManager, antigravity_dir: str = "", codex_dir: str = "") -> Dict[str, Any]:
        """Synchronizes Antigravity & Codex sessions into 90_Logs/Sessions/ (deduplicated) and indexes all palace rooms."""
        config = load_config()
        ag_dir = antigravity_dir or config.get("antigravity_dir", "")
        cdx_dir = codex_dir or config.get("codex_dir", "")

        parsers = get_registered_parsers(antigravity_dir=ag_dir, codex_dir=cdx_dir)

        from .shared import ingest, status
        failures = 0
        indexed_count = 0
        skipped_count = 0
        agent_breakdown = {}

        for parser in parsers:
            aname = parser.agent_name
            agent_breakdown[aname] = {"indexed": 0, "skipped": 0}
            sessions = parser.list_sessions()

            for s in sessions:
                try:
                    parsed = parser.parse_session(s)
                    changed = parsed and ingest(self, vault_mgr, parsed, "background")
                except Exception as exc:
                    failures += 1
                    status(self, aname + " import", type(exc).__name__)
                    continue
                if changed:
                    indexed_count += 1
                    agent_breakdown[aname]["indexed"] += 1
                else:
                    skipped_count += 1
                    agent_breakdown[aname]["skipped"] += 1
        status(self, "background", f"{indexed_count} synced, {failures} errors")

        # Index all Mind Palace rooms (01_Explicit_Rules .. 05_Finance) + 00_Map.md + Archives
        for wing, info in PALACE_WINGS.items():
            wing_dir = vault_mgr.vault_path / wing
            if wing_dir.exists():
                for f in wing_dir.glob("*.md"):
                    rel = f"{wing}/{f.name}"
                    cnt = f.read_text(encoding="utf-8", errors="replace")
                    meta, _ = parse_frontmatter(cnt)
                    tags = meta.get("tags", [info["authority"], wing.lower()])
                    if isinstance(tags, str):
                        tags = [tags]
                    self.index_note(
                        rel_path=rel,
                        title=str(meta.get("title") or f.stem),
                        folder=wing,
                        tags=tags,
                        topics=[f.stem],
                        content=cnt,
                        authority=info["authority"]
                    )

        vault_mgr.update_map()
        map_path = vault_mgr.vault_path / MAP_FILENAME
        if map_path.exists():
            self.index_note(
                rel_path=MAP_FILENAME,
                title="Agent Mind Palace Map",
                folder="Root",
                tags=["moc", "mind-palace"],
                topics=["map"],
                content=map_path.read_text(encoding="utf-8", errors="replace"),
                authority="distilled"
            )

        self.prune_missing_notes(vault_mgr)

        return {
            "indexed_conversations": indexed_count,
            "skipped_conversations": skipped_count,
            "agents": agent_breakdown,
            "timestamp": datetime.now().isoformat()
        }
