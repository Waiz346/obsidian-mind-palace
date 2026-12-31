"""Shared, local memory ingestion. Only public user and assistant messages enter the journal."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Dict, Optional, Tuple
from urllib.parse import unquote

from .vault_manager import LOGS_SESSIONS_REL, parse_frontmatter, scrub_secrets
from .policy import HISTORY, REVIEW_PREFIX, internal_message, review_ids, review_session

BUILTIN_PROJECTS: Dict[str, str] = {
    "obsidian_memory": r"obsidian[-_ ]?memory|obsidian[-_ ]?mind[-_ ]?palace|mind[-_ ]?palace|memory[-_ ]?palace|memory vault|antigravitymemory",
}
BUILTIN_WORKSPACES: Dict[str, str] = {
    "obsidian_memory": r"obsidian-memory|obsidian-mind-palace|antigravitymemory",
}
OTHER_BUCKET = re.compile(r"other_[0-9a-f]{10}")
OFF = re.compile(r"^\s*\[memory off\](?:\s|$)", re.I)
CLAIM = re.compile(r"^(?:fact|decision|correction)\s*:\s*([^=\n]{1,70})\s*=\s*(.{1,300})$", re.I)
METRIC = re.compile(r"\b(macro[- ]?f1|mrr@5|recall@[15]|silhouette|accuracy)\s*(?:is|was|=|:|to)\s*(\d+(?:\.\d+)?%?)", re.I)


def _as_list(val) -> list:
    if not val:
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    return [s.strip() for s in str(val).split(",") if s.strip()]


def discover_project_rules(
    vault=None,
    extra_projects: Optional[Dict[str, str]] = None,
    extra_workspaces: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, str], Dict[str, str]]:
    """
    Build prompt and workspace routing patterns dynamically from `02_Projects/*.md`
    YAML frontmatter (`keywords`, `workspaces`) plus optional config rules.
    """
    prompt_rules: Dict[str, str] = dict(BUILTIN_PROJECTS)
    ws_rules: Dict[str, str] = dict(BUILTIN_WORKSPACES)

    if vault is not None:
        proj_dir = Path(vault.vault_path) / "02_Projects"
        if proj_dir.is_dir():
            for f in sorted(proj_dir.glob("*.md")):
                slug = f.stem
                try:
                    raw = f.read_text(encoding="utf-8", errors="replace")
                    meta, _ = parse_frontmatter(raw)
                except Exception:
                    meta = {}

                kw_parts = []
                if slug in prompt_rules:
                    kw_parts.append(prompt_rules[slug])
                if len(slug) >= 4:
                    kw_parts.append(re.escape(slug))
                    kw_parts.append(re.escape(slug.replace("_", " ")))
                    kw_parts.append(re.escape(slug.replace("_", "-")))
                for kw in _as_list(meta.get("keywords")):
                    kw_parts.append(kw)
                if kw_parts:
                    prompt_rules[slug] = "|".join(dict.fromkeys(kw_parts))

                ws_parts = []
                if slug in ws_rules:
                    ws_parts.append(ws_rules[slug])
                if len(slug) >= 4:
                    ws_parts.append(re.escape(slug))
                    ws_parts.append(re.escape(slug.replace("_", "-")))
                for ws in _as_list(meta.get("workspaces")):
                    ws_parts.append(re.escape(ws))
                if ws_parts:
                    ws_rules[slug] = "|".join(dict.fromkeys(ws_parts))

    if extra_projects:
        for k, v in extra_projects.items():
            if k and v:
                prompt_rules[str(k)] = str(v)
    if extra_workspaces:
        for k, v in extra_workspaces.items():
            if k and v:
                ws_rules[str(k)] = str(v)

    return prompt_rules, ws_rules


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and path.read_text(encoding="utf-8", errors="replace") == content:
        return
    tmp = NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(content)
        Path(tmp.name).replace(path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def status(index, channel, state):
    with index.get_connection() as db:
        db.execute("CREATE TABLE IF NOT EXISTS health(channel TEXT PRIMARY KEY, stamp TEXT, state TEXT)")
        db.execute("INSERT OR REPLACE INTO health VALUES(?,?,?)", (channel, now(), state))


def report(index):
    with index.get_connection() as db:
        db.execute("CREATE TABLE IF NOT EXISTS health(channel TEXT PRIMARY KEY, stamp TEXT, state TEXT)")
        rows = [dict(r) for r in db.execute("SELECT * FROM health ORDER BY channel")]
        missing = db.execute("SELECT count(*) FROM sync_history s LEFT JOIN notes n ON n.rel_path=s.rel_path WHERE n.rel_path IS NULL").fetchone()[0]
        from .policy import REVIEW_IDS
        counts = {r[0]: r[1] for r in db.execute("SELECT authority,count(*) FROM notes GROUP BY authority")}
        internal = db.execute(f"SELECT count(*) FROM ({REVIEW_IDS})").fetchone()[0]
        return json.dumps(dict(events=rows, missing_index_entries=missing, indexed_by_authority=counts,
                               excluded_review_ids=internal, database=db.execute("PRAGMA quick_check").fetchone()[0]))


def project_for(data, vault=None, rules: Optional[Dict[str, str]] = None, workspace_rules: Optional[Dict[str, str]] = None):
    requests = data.get("user_requests") or []
    text = " ".join([str(data.get("title") or ""), *requests[:2]])
    first = next(iter(requests), "")
    override = re.search(r"(?im)^[ \t]*(?:/plan[ \t]+)?\[project: *([a-z0-9_-]{1,50})\][ \t]*\r?$", first)
    if override:
        return override[1].lower()

    prompt_map, ws_map = discover_project_rules(vault=vault, extra_projects=rules, extra_workspaces=workspace_rules)
    for name, pattern in prompt_map.items():
        try:
            if re.search(r"\b(?:" + re.escape(name) + "|" + pattern + r")\b", text, re.I):
                return name
        except re.error:
            if name.lower() in text.lower():
                return name

    ws_context = unquote(" ".join([str(data.get("workspace") or ""), *(data.get("files_touched") or [])]))
    if ws_context.strip():
        for name, pattern in ws_map.items():
            try:
                if re.search(pattern, ws_context, re.I):
                    return name
            except re.error:
                continue

    return "other_" + hashlib.sha256(str(data["conversation_id"]).encode()).hexdigest()[:10]


def extract(text):
    clean = scrub_secrets(re.sub(r'(?s)\x60\x60\x60.*?(?:\x60\x60\x60|$)', ' ', text))
    lines = [s.strip(" -*#\t") for s in clean.splitlines() if s.strip()]
    selected = []
    claims = []
    for line in lines:
        match = CLAIM.fullmatch(line)
        if match:
            claims.append([match[1].strip().casefold(), match[2].strip(), bool(re.match(r"correction\s*:", line, re.I))])
        else:
            for key, value in METRIC.findall(line):
                label = key.lower().replace(" ", "-")
                claims.append([label, value, False])
        if not selected or match or METRIC.search(line) or re.search(r"(?i)\b(decided|fixed|changed|failed|passed|rejected|verified|pending|instead|use|prefer|because|result|next)\b", line):
            selected.append(line[:350])
    return " • ".join(selected)[:1000], claims


def history_lines(index, db, project, compact=False):
    rows = db.execute("SELECT * FROM turns WHERE project=? ORDER BY stamp, cid, pos", (project,)).fetchall()
    if not rows:
        return None
    excluded = review_ids(index)
    excluded.update(row["cid"] for row in rows if row["agent"] == "codex"
                    and row["role"] == "user" and row["summary"].startswith(REVIEW_PREFIX))
    facts = {}
    recent = {}
    milestones = []
    for row in rows:
        if row["cid"] in excluded or internal_message(row["summary"]):
            continue
        source = f"{row['stamp']} {row['agent']} {row['role']} [[90_Logs/Turns/{row['cid']}#T{row['pos']}]]"
        recent[row["cid"]] = (row["stamp"], source, row["summary"])
        if re.search(r"\b(decided|fixed|changed|failed|passed|rejected|verified|pending|completed|implemented|deployed)\b", row["summary"], re.I):
            milestones.append((source, row["summary"]))
        for key, val, correction in json.loads(row["claims"]):
            history = facts.setdefault(key, [])
            if correction and row["role"] == "user":
                for item in history:
                    item[0] = "superseded"
            history.append(["reported", val, source])
    lines = [f"# {project} — generated updates", "", "Reported by chats. Check the cited turn before relying on a claim."]
    if not recent:
        return lines + ["", "No public turns in this project."]
    claims = []
    for key, history in facts.items():
        active = {val for state, val, src in history if state != "superseded"}
        for state, val, src in reversed(history):
            if len(active) > 1 and state == "reported":
                state = "conflict — review"
            if not compact or state != "superseded":
                claims.append(f"- **{key}** = {val} ({state}) — {src}")
    latest = sorted(recent.values(), reverse=True)
    if compact:
        latest = latest[:4]
    seen = set()
    lines += ["", "## Latest per session"]
    for stamp, source, summary in latest:
        seen.add(source)
        lines.append(f"- {summary[:320] if compact else summary} — {source}")
    lines += ["", "## Recent milestones"]
    remaining = [(s, t) for s, t in milestones if s not in seen]
    for source, summary in reversed(remaining[-(3 if compact else 12):]):
        lines.append(f"- {summary[:300 if compact else 360]} — {source}")
    lines += ["", "## Claims and conflicts"]
    if compact:
        claims.sort(key=lambda s: "conflict — review" not in s)
        if len(claims) > 6:
            claims = claims[:6] + [f"More claims in {HISTORY}{project}.md"]
    return lines + claims


def read_history(index, project, compact=False):
    """Read a filtered projection without editing the vault, sync ledger or journal."""
    path = Path(index.db_path + ".journal.sqlite")
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='turns'").fetchone():
            return None
        lines = history_lines(index, db, project, compact)
        return "\n".join(lines) if lines else None


def project_context(index, vault, project):
    if not isinstance(project, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", project):
        return "Use a project identifier from the map."
    path = f"02_Projects/{project}.md"
    note = vault.read_note(path)
    try:
        history = read_history(index, project, compact=True)
    except sqlite3.Error:
        history = "The local journal is unavailable. Retry the history lookup."
    if not note and not history:
        return f"No local context found for {project}."
    if note and len(note) > 5500:
        note = note[:5500] + "\n[Excerpt ends. Open the room for the full text.]"
    return (f"## Curated room · {path}\n\n" + (note or "No curated room yet.")
            + f"\n\n---\n\n## Evidence · {HISTORY}{project}.md\n\n"
            + (history or "No journal updates available."))


def render(index, vault, db, project):
    if OTHER_BUCKET.fullmatch(project or ""):
        return
    lines = history_lines(index, db, project)
    if lines is not None:
        publish(index, vault, f"{HISTORY}{project}.md", project + " updates", lines, project)


def publish(index, vault, path, title, lines, project):
    from .vault_manager import serialize_frontmatter
    meta = {"title": title, "authority": "log", "topics": [project], "tags": ["generated"]}
    content = serialize_frontmatter(meta) + "\n\n" + "\n".join(lines) + "\n"
    atomic(vault.vault_path / path, content)
    index.index_note(path, title, path.rsplit("/", 1)[0], ["generated"], [project], content, "log")


def ingest(index, vault, data, channel, config: Optional[dict] = None):
    if review_session(data) or (data.get("agent") == "codex" and any(
            x.lstrip().startswith(REVIEW_PREFIX) for x in data.get("user_requests", [])[:1])):
        return False
    agent = data["agent"]
    cid = data["conversation_id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", cid):
        raise ValueError("Invalid thread identifier")

    if config is None:
        from .config import load_config
        config = load_config()

    with closing(sqlite3.connect(index.db_path + ".journal.sqlite", timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS turns(cid TEXT,pos INTEGER,project TEXT,stamp TEXT,agent TEXT,role TEXT,summary TEXT,claims TEXT,PRIMARY KEY(cid,pos))")
        db.execute("CREATE TABLE IF NOT EXISTS paused(cid TEXT PRIMARY KEY)")
        db.execute("CREATE INDEX IF NOT EXISTS turns_by_project ON turns(project, stamp, cid, pos)")
        if any(OFF.match(x) for x in data["user_requests"]):
            db.execute("INSERT OR IGNORE INTO paused VALUES(?)", (cid,))
        if db.execute("SELECT 1 FROM paused WHERE cid=?", (cid,)).fetchone():
            status(index, channel, "opted out")
            return False
        prev = index.get_sync_record(cid)
        count = data["step_count"]
        if not data["user_requests"] or not data["turns"]:
            return False
        if prev and prev["step_count"] > count:
            return False
        if channel == "background" and prev and prev["step_count"] == count and prev["rel_path"] and (vault.vault_path / prev["rel_path"]).exists():
            return False

        project = project_for(
            data,
            vault=vault,
            rules=config.get("project_rules"),
            workspace_rules=config.get("workspace_rules"),
        )
        existing = db.execute("SELECT project, max(pos) AS last FROM turns WHERE cid=?", (cid,)).fetchone()
        prev_proj = existing["project"]
        if prev_proj and not OTHER_BUCKET.fullmatch(prev_proj):
            project = prev_proj
        elif prev_proj and OTHER_BUCKET.fullmatch(prev_proj) and not OTHER_BUCKET.fullmatch(project):
            db.execute("UPDATE turns SET project=? WHERE cid=?", (project, cid))
        elif prev_proj:
            project = prev_proj

        for pos, (stamp, role, text) in enumerate(data["turns"], 1):
            if pos < (existing["last"] or 0) or role not in ("user", "assistant") or internal_message(text):
                continue
            summary, claims = extract(text)
            if not summary and text.strip():
                summary = "Code block omitted"
            if not summary:
                continue
            dt = datetime.fromisoformat(str(stamp or data["created_at"]).replace("Z", "+00:00"))
            db.execute("INSERT OR REPLACE INTO turns VALUES(?,?,?,?,?,?,?,?)",
                       (cid, pos, project, dt.astimezone(timezone.utc).isoformat(), agent, role, summary, json.dumps(claims)))
        lines = [f"# {project} · {agent} · {cid}"]
        for row in db.execute("SELECT * FROM turns WHERE cid=? ORDER BY pos", (cid,)):
            lines += ["", f"## T{row['pos']}", f"{row['stamp']} · {row['role']}", row["summary"]]
            for key, value, _ in json.loads(row["claims"]):
                lines.append(f"- {key} = {value}")
        publish(index, vault, f"90_Logs/Turns/{cid}.md", project + " turns", lines, project)
        render(index, vault, db, project)
        data = dict(data, title=scrub_secrets(data["title"]), commands_run=[])
        path, old = vault.write_conversation_note(data, existing_rel_path=prev["rel_path"] if prev else None)
        index.index_note(path, data["title"], LOGS_SESSIONS_REL, ["log", "session", "agent/"+agent], data["topics"],
                         (vault.vault_path / path).read_text(encoding="utf-8"), "log")
        if old and old != path:
            index.delete_note(old)
        db.commit()
        index.record_sync(cid, count, rel_path=path)
    status(index, channel, f"synced {len(data['turns'])} messages")
    return True
