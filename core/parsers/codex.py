import os
import json
import sqlite3
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Any, Optional

from .base import BaseAgentParser, clean_text, extract_topics, extract_preferences
from ..policy import REVIEW_PREFIX, internal_message, review_session
from ..vault_manager import scrub_secrets

class CodexParser(BaseAgentParser):
    def __init__(self, codex_dir: Optional[str] = None):
        self.codex_dir = Path(codex_dir or (Path.home() / ".codex"))

    @property
    def agent_name(self) -> str:
        return "codex"

    def is_available(self) -> bool:
        return (self.codex_dir / "session_index.jsonl").exists() and (self.codex_dir / "thread_history_1.sqlite").exists()

    def _load_state_threads(self) -> Dict[str, Dict[str, Any]]:
        """Read thread workspaces and internal subagent/guardian flags from Codex state_*.sqlite when available."""
        info: Dict[str, Dict[str, Any]] = {}
        state_dbs = sorted(self.codex_dir.glob("state_*.sqlite"), reverse=True)
        if not state_dbs:
            return info
        from contextlib import closing
        try:
            with closing(sqlite3.connect(state_dbs[0].resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as con:
                con.row_factory = sqlite3.Row
                tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "threads" not in tables:
                    return info
                cols = {r[1] for r in con.execute("PRAGMA table_info(threads)")}
                wanted = [c for c in ("id", "cwd", "title", "source", "thread_source") if c in cols]
                if "id" not in wanted:
                    return info
                for row in con.execute(f"SELECT {', '.join(wanted)} FROM threads"):
                    d = dict(row)
                    tid = d.get("id")
                    if not tid:
                        continue
                    cwd = str(d.get("cwd") or "")
                    if cwd.startswith("\\\\?\\"):
                        cwd = cwd[4:]
                    tsrc = str(d.get("thread_source") or "").lower()
                    src = str(d.get("source") or "").lower()
                    is_internal = (
                        tsrc in ("guardian_review", "subagent", "onboarding_checklist")
                        or '"guardian"' in src
                        or '"thread_spawn"' in src
                    )
                    info[tid] = {
                        "cwd": cwd,
                        "title": d.get("title") or "",
                        "internal": is_internal,
                    }
        except Exception:
            pass
        return info

    def list_sessions(self) -> List[Dict[str, Any]]:
        if not self.is_available():
            return []

        s_index_path = self.codex_dir / "session_index.jsonl"
        global_state_path = self.codex_dir / ".codex-global-state.json"

        workspace_hints = {}
        if global_state_path.exists():
            try:
                with open(global_state_path, "r", encoding="utf-8", errors="replace") as f:
                    gs = json.load(f)
                    workspace_hints = gs.get("thread-workspace-root-hints", {})
            except Exception:
                pass

        state_threads = self._load_state_threads()

        sessions = {}
        try:
            with open(s_index_path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            obj = json.loads(line)
                            tid = obj.get("id")
                            if tid:
                                st = state_threads.get(tid, {})
                                if st.get("internal"):
                                    continue
                                sessions[tid] = {
                                    "id": tid,
                                    "agent": "codex",
                                    "title": obj.get("thread_name") or st.get("title") or f"Codex Thread {tid[:8]}",
                                    "updated_at": obj.get("updated_at", ""),
                                    "workspace": st.get("cwd") or workspace_hints.get(tid, "")
                                }
                        except Exception:
                            pass
        except Exception as e:
            print(f"[codex_parser] Error reading session_index: {e}")

        return [s for s in sessions.values() if not review_session(s)]

    def parse_session(self, session_meta: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        tid = session_meta.get("id")
        if not tid or review_session({**session_meta, "agent": "codex"}):
            return None

        st = self._load_state_threads().get(tid, {})
        if st.get("internal"):
            return None
        if not session_meta.get("workspace") and st.get("cwd"):
            session_meta = {**session_meta, "workspace": st["cwd"]}
        if not session_meta.get("title") and st.get("title"):
            session_meta = {**session_meta, "title": st["title"]}
        if review_session({**session_meta, "agent": "codex"}):
            return None

        th_db_path = self.codex_dir / "thread_history_1.sqlite"
        if not th_db_path.exists():
            return None

        turns = []
        user_requests = []
        agent_responses = []
        files_touched = set()
        commands_run = []
        first_ts = None
        last_ts = None
        item_count = 0

        try:
            from contextlib import closing
            with closing(sqlite3.connect(th_db_path.resolve().as_uri() + "?mode=ro", uri=True)) as con:
                items = con.execute("""
                    SELECT item_type, CASE WHEN item_type IN ('userMessage','agentMessage',
                        'assistantMessage','fileChange') THEN item_json END, created_at_ms
                    FROM thread_items
                    WHERE thread_id = ?
                    ORDER BY created_at_ms ASC, rowid ASC;
                """, (tid,)).fetchall()

            item_count = len(items)
            for itype, ijson, ts_ms in items:
                if ts_ms:
                    if not first_ts:
                        first_ts = ts_ms
                    last_ts = ts_ms

                if not ijson:
                    continue
                try:
                    data = json.loads(ijson)
                except Exception:
                    continue

                if itype == "userMessage":
                    text = ""
                    for c in data.get("content", []):
                        if c.get("type") == "text":
                            text += c.get("text", "")
                    if not text and "text" in data:
                        text = data["text"]
                    cleaned = clean_text(text)
                    if not user_requests and cleaned.startswith(REVIEW_PREFIX):
                        return None
                    if cleaned:
                        # Preserve historical turn offsets even across old UI control messages.
                        turns.append((datetime.fromtimestamp(ts_ms/1000).astimezone().isoformat() if ts_ms else None, "user", cleaned))
                    if cleaned and not internal_message(cleaned) and cleaned not in user_requests:
                        user_requests.append(cleaned)

                elif itype in ("agentMessage", "assistantMessage"):
                    txt = data.get("text", "")
                    if not txt:
                        for c in data.get("content", []):
                            if c.get("type") == "text":
                                txt += c.get("text", "")
                    txt_clean = txt.strip()
                    if txt_clean and data.get("phase") in (None, "final_answer"):
                        turns.append((datetime.fromtimestamp(ts_ms/1000).astimezone().isoformat() if ts_ms else None, "assistant", txt_clean))
                        agent_responses.append(txt_clean)

                elif itype == "fileChange":
                    changes = data.get("changes", [])
                    for ch in changes:
                        path = ch.get("path") or ch.get("filePath") or ""
                        if path:
                            files_touched.add(os.path.basename(path))

        except Exception as e:
            raise

        title = session_meta.get("title") or f"Codex Thread {tid[:8]}"
        updated_at = session_meta.get("updated_at", "")

        date_str = ""
        if updated_at:
            try:
                dt = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
                date_str = dt.strftime("%Y-%m-%d")
            except Exception:
                pass
        if not date_str and first_ts:
            date_str = datetime.fromtimestamp(first_ts / 1000.0).strftime("%Y-%m-%d")
        if not date_str:
            date_str = datetime.now().strftime("%Y-%m-%d")

        full_user_text = " ".join(user_requests[:5])
        topics = extract_topics(full_user_text + " " + title)
        preferences = extract_preferences(user_requests)

        summary_parts = []
        if user_requests:
            summary_parts.append(f"User requested: {scrub_secrets(user_requests[0])[:150]}")
        if len(user_requests) > 1:
            summary_parts.append(f"Follow-ups included: {scrub_secrets(user_requests[1])[:100]}")
        if agent_responses:
            summary_parts.append(f"Outcome: {scrub_secrets(agent_responses[-1])[:200]}")
        summary = " | ".join(summary_parts) if summary_parts else f"Codex session: {title}"

        return {
            "conversation_id": tid,
            "agent": "codex",
            "title": title,
            "date": date_str,
            "workspace": session_meta.get("workspace", ""),
            "turns": turns,
            "step_count": item_count,
            "user_requests": user_requests,
            "summary": summary,
            "topics": topics,
            "preferences": preferences,
            "files_touched": list(files_touched)[:10],
            "commands_run": commands_run[:8],
            "created_at": datetime.fromtimestamp(first_ts / 1000.0).isoformat() if first_ts else datetime.now().isoformat(),
            "last_updated": updated_at or (datetime.fromtimestamp(last_ts / 1000.0).isoformat() if last_ts else datetime.now().isoformat())
        }
