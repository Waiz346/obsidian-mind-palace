import os
import json
import sqlite3
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Any, Optional

from .base import BaseAgentParser, clean_text, extract_topics, extract_preferences
from ..vault_manager import scrub_secrets

class AntigravityParser(BaseAgentParser):
    def __init__(self, antigravity_dir: Optional[str] = None):
        self.antigravity_dir = Path(antigravity_dir or (Path.home() / ".gemini" / "antigravity"))

    @property
    def agent_name(self) -> str:
        return "antigravity"

    def is_available(self) -> bool:
        return (self.antigravity_dir / "brain").exists()

    def list_sessions(self) -> List[Dict[str, Any]]:
        if not self.is_available():
            return []

        brain_dir = self.antigravity_dir / "brain"
        summaries_db = self.antigravity_dir / "conversation_summaries.db"
        titles = {}
        workspaces = {}

        if summaries_db.exists():
            try:
                con = sqlite3.connect(str(summaries_db))
                cur = con.cursor()
                rows = cur.execute("SELECT conversation_id, title, workspace_uris FROM conversation_summaries;").fetchall()
                for cid, t, w in rows:
                    if t and t.strip():
                        titles[cid] = t.strip()
                    if w:
                        try:
                            uris = json.loads(w)
                            if uris and isinstance(uris, list):
                                workspaces[cid] = uris[0]
                        except Exception:
                            pass
                con.close()
            except Exception:
                pass

        sessions = []
        for folder in brain_dir.iterdir():
            if not folder.is_dir() or folder.name == "tempmediaStorage":
                continue
            cid = folder.name
            tpath = folder / ".system_generated" / "logs" / "transcript.jsonl"
            if tpath.exists():
                sessions.append({
                    "id": cid,
                    "agent": "antigravity",
                    "transcript_path": str(tpath),
                    "title": titles.get(cid, ""),
                    "workspace": workspaces.get(cid, "")
                })
        return sessions

    def parse_session(self, session_meta: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        transcript_path = session_meta.get("transcript_path", "")
        cid = session_meta.get("id", "")
        if not os.path.exists(transcript_path):
            return None

        turns = []
        user_requests = []
        agent_responses = []
        files_touched = set()
        commands_run = []
        first_timestamp = None
        last_timestamp = None
        step_count = 0

        try:
            with open(transcript_path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if not line.strip():
                        continue
                    step_count += 1
                    try:
                        step = json.loads(line)
                    except Exception:
                        continue

                    ts = step.get("created_at")
                    if ts:
                        if not first_timestamp:
                            first_timestamp = ts
                        last_timestamp = ts

                    stype = step.get("type")
                    content = step.get("content", "")

                    if stype == "USER_INPUT":
                        cleaned = clean_text(content)
                        if cleaned:
                            user_requests.append(cleaned)
                            turns.append((ts, "user", cleaned))
                    elif stype == "PLANNER_RESPONSE":
                        if content and content.strip():
                            turns.append((ts, "assistant", content.strip()))
                            agent_responses.append(content.strip())

                    tool_calls = step.get("tool_calls", [])
                    for tc in tool_calls:
                        fname = tc.get("function_name") or tc.get("name") or ""
                        args = tc.get("arguments") or tc.get("args") or {}
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except Exception:
                                args = {}
                        if "file" in fname.lower() or "TargetFile" in args or "AbsolutePath" in args:
                            p = args.get("TargetFile") or args.get("AbsolutePath") or ""
                            if p:
                                files_touched.add(os.path.basename(p))
                        if fname == "run_command":
                            cmd = args.get("CommandLine", "")
                            if cmd:
                                cmd_short = cmd.strip().split("\n")[0][:60]
                                if cmd_short not in commands_run:
                                    commands_run.append(cmd_short)
        except Exception as e:
            raise

        title = session_meta.get("title")
        if not title and user_requests:
            first_q = scrub_secrets(user_requests[0]).split("\n")[0].strip()
            title = first_q[:60] if first_q else f"Session {cid[:8]}"
        if not title:
            title = f"Conversation {cid[:8]}"

        date_str = ""
        if first_timestamp:
            try:
                dt = datetime.fromisoformat(first_timestamp.replace("Z", "+00:00"))
                date_str = dt.strftime("%Y-%m-%d")
            except Exception:
                date_str = datetime.now().strftime("%Y-%m-%d")
        else:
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
        summary = " | ".join(summary_parts) if summary_parts else "Discussion and code assistance."

        return {
            "conversation_id": cid,
            "agent": "antigravity",
            "title": title,
            "date": date_str,
            "workspace": session_meta.get("workspace", ""),
            "turns": turns,
            "step_count": step_count,
            "user_requests": user_requests,
            "summary": summary,
            "topics": topics,
            "preferences": preferences,
            "files_touched": list(files_touched)[:10],
            "commands_run": commands_run[:8],
            "created_at": first_timestamp or datetime.now().isoformat(),
            "last_updated": last_timestamp or datetime.now().isoformat()
        }
