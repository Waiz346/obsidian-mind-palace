"""Local, evidence-based queue review. No notes are written or promoted."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import re
import sqlite3

from .policy import internal_message, review_ids, review_session, REVIEW_PREFIX
from .shared import CLAIM, OFF, discover_project_rules, extract
from .vault_manager import parse_frontmatter

# A generic mention of "test", a title, or a similar embedding is never proof.
PROBE = re.compile(
    r"(?:/plan )?\[project: (?:localcheck|memorycheck)_[a-z0-9_-]{5,48}\]"
    r"(?: • |\r?\n)Fact: ((?:agy|codex)_local_probe) = ((?:AGY|CODEX)-[a-fA-F0-9]{10,32})"
)
INTENT = re.compile(
    r"\b(?:from now on|going forward|i (?:always )?prefer|remember (?:this|that|my)|"
    r"my preference|i(?:'ve| have) decided|always use|never (?:use|send|store|upload)|"
    r"(?:keep|retain|want)\b.{0,85}\b(?:local.only|fully local|local memory|offline)|"
    r"(?:revert|roll back|retire|disable|remove)\b.{0,75}\b(?:integration|bridge|cloud|sync|access))\b", re.I)
MILESTONE = re.compile(r"\b(?:verified|fixed|implemented|completed|committed|deployed|installed|failed|passed|cancelled|blocked)\b", re.I)
WAITING = re.compile(r"\b(?:awaiting|paused for|pending|needs?) (?:your |a )?(?:final )?(?:approval|review|confirmation)\b", re.I)
VALID_ID = re.compile(r"[a-zA-Z0-9_-]{1,100}")


def _hash(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _probe(pairs):
    if len(pairs) != 2 or [r for r, _ in pairs] != ["user", "assistant"]:
        return False
    match = PROBE.fullmatch(pairs[0][1])
    if not match:
        return False
    key, marker = match.groups()
    return key.startswith(marker.split("-")[0].lower() + "_") and pairs[1][1] == "ACK " + marker


def _bucket(project):
    return "unassigned" if re.fullmatch(r"other_[0-9a-f]{10}", project) else project


def _suggest(project, rows, rooms, vault=None, cfg=None):
    # Only propose routing from existing vault rooms and config rules. Never move an existing session.
    if _bucket(project) != "unassigned":
        return project
    text = "\n".join(r["summary"] for r in rows)
    prompt_rules, _ = discover_project_rules(
        vault=vault,
        extra_projects=(cfg or {}).get("project_rules"),
        extra_workspaces=(cfg or {}).get("workspace_rules"),
    )
    found = []
    for name, pattern in prompt_rules.items():
        if name not in rooms:
            continue
        try:
            if re.search(r"\b(?:" + re.escape(name) + "|" + pattern + r")\b", text, re.I):
                found.append(name)
        except re.error:
            continue
    return found[0] if len(found) == 1 else "unassigned"


def _read_journal(path, excluded):
    grouped = defaultdict(list)
    if not path.is_file():
        return grouped, set()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        tables = {x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        paused = {r[0] for r in db.execute("SELECT cid FROM paused")} if "paused" in tables else set()
        if "turns" in tables:
            for r in db.execute("SELECT * FROM turns ORDER BY cid,pos"):
                cid = r["cid"]
                if cid not in excluded and cid not in paused and VALID_ID.fullmatch(cid):
                    if r["role"] == "user" and (r["summary"].startswith(REVIEW_PREFIX) or OFF.match(r["summary"])):
                        excluded.add(cid)
                        grouped.pop(cid, None)
                    elif r["role"] in ("user", "assistant") and not internal_message(r["summary"]):
                        grouped[cid].append(dict(r))
    return grouped, paused


def _source(rows, steps, cfg):
    """Compare the complete public message sequence. Fail closed on truncated or stale sources."""
    cid, agent = rows[0]["cid"], rows[0]["agent"]
    try:
        if agent == "antigravity":
            from .parsers.antigravity import AntigravityParser
            parser = AntigravityParser(cfg.get("antigravity_dir"))
            path = parser.antigravity_dir / "brain" / cid / ".system_generated/logs/transcript.jsonl"
            if (
                not path.is_file()
                or path.is_symlink()
                or not path.resolve().is_relative_to(parser.antigravity_dir.resolve())
            ):
                return None
            data = parser.parse_session(dict(id=cid, transcript_path=str(path)))
        elif agent == "codex":
            from .parsers.codex import CodexParser
            data = CodexParser(cfg.get("codex_dir")).parse_session(dict(id=cid))
        else:
            return None
        if not data or data["step_count"] != steps or len(data["turns"]) != len(rows):
            return None
        full = []
        for n, ((_, role, text), row) in enumerate(zip(data["turns"], rows), 1):
            if (row["pos"] != n or role != row["role"] or internal_message(text)
                    or (role == "user" and OFF.match(text)) or row["agent"] != agent):
                return None
            summary, claims = extract(text)
            if (summary or "Code block omitted") != row["summary"] or claims != json.loads(row["claims"]):
                return None
            full.append((role, text))
        if not full or full[0][0] != "user" or full[-1][0] != "assistant":
            return None
        return full
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, AttributeError):
        return None


def _classify(rows):
    if not rows:
        return "check", "Original turn evidence is missing", []
    explicit = [r for r in rows if r["role"] == "user" and re.search(
        r"(?:^| • )(?:fact|decision|correction)\s*:\s*[^=]{1,70}=", r["summary"], re.I)]
    preferences = [r for r in rows if r["role"] == "user" and INTENT.search(r["summary"])]
    if explicit:
        reason = "User fact or decision needs verification"
        if any(re.search(r"\bcorrection\s*:", r["summary"], re.I) for r in explicit):
            reason = "User correction may supersede an earlier value"
        return "check", reason, explicit
    if preferences:
        return "check", "User preference or change of direction", preferences
    if rows[-1]["role"] != "assistant":
        return "check", "No final answer recorded", [rows[-1]]
    if WAITING.search(rows[-1]["summary"]):
        return "check", "Last reported outcome awaited a decision", [rows[-1]]
    reported = [r for r in rows if r["claims"] != "[]"]
    if reported:
        return "check", "Reported value needs context and source verification", reported
    milestones = [r for r in rows if MILESTONE.search(r["summary"])]
    return "context", "Keep as session evidence", [milestones[-1] if milestones else rows[-1]]


def _room_comparison(vault, rooms, project, sources):
    if project not in rooms or not sources:
        return ""
    rel = f"02_Projects/{project}.md"
    meta, body = parse_frontmatter(vault.read_note(rel) or "")
    stamp = str(meta.get("updated_at", ""))[:10]
    label = f"Compare [[{rel}]]" + (f" · updated {stamp}" if stamp else "")
    known = defaultdict(set)
    for line in body.splitlines():
        claim = CLAIM.fullmatch(line.strip(" -*#\t"))
        if claim:
            known[claim[1].strip().casefold()].add(claim[2].strip())
    comparisons = []
    for r in sources:
        if r["role"] != "user":
            continue
        for key, value, _ in json.loads(r["claims"]):
            if known.get(key):
                comparisons.append("same" if known[key] == {value} else "different")
    if "different" in comparisons:
        return label + " · conflicting value for a saved key"
    if comparisons:
        return label + " · matching value for a saved key"
    if stamp and stamp < sources[-1]["stamp"][:10]:
        return label + " · evidence is newer than the room"
    return label


def analyze(index, distiller, vault, cfg):
    """Return actionable flags and evidence links. No ledger or vault mutations."""
    queue = distiller.get_pending_sessions(vault, limit=2**31-1)
    excluded = review_ids(index)
    grouped, paused = _read_journal(Path(index.db_path + ".journal.sqlite"), excluded)
    rooms = {p.stem for p in (vault.vault_path / "02_Projects").glob("*.md")}
    blocked = excluded | paused
    pending = {s["conversation_id"]: s for s in queue if s["conversation_id"] not in blocked}
    with index.get_connection() as db:
        sync = {r["conversation_id"]: dict(r) for r in db.execute("SELECT * FROM sync_history")}
    result, groups = {}, defaultdict(list)
    for cid, rows in grouped.items():
        pairs = [(r["role"], r["summary"]) for r in rows]
        # Candidate grouping is cheap. Equality here alone is never enough.
        if len(pairs) >= 2 and sum(len(t) for _, t in pairs) >= 120:
            groups[(_bucket(rows[0]["project"]), _hash(pairs))].append(cid)
    for cid, s in pending.items():
        rows = grouped.get(cid, [])
        category, reason, sources = _classify(rows)
        saved = rows[0]["project"] if rows else "unassigned"
        suggestion = _suggest(saved, rows, rooms, vault=vault, cfg=cfg)
        pairs = [(r["role"], r["summary"]) for r in rows]
        if _probe(pairs):
            category, reason = "check", "Probe pattern found, original source unconfirmed"
            if _probe(_source(rows, s["steps"], cfg) or []):
                category, reason = "probe", "Exact test request and matching acknowledgment"
            sources = rows
        result[cid] = dict(cid=cid, steps=s["steps"], path=s["rel_path"], agent=s["agent"],
                           stamp=s["stamp"], project=suggestion, original_project=saved,
                           category=category, reason=reason, turns=len(rows), peer=None,
                           comparison=_room_comparison(vault, rooms, suggestion, sources),
                           positions=[r["pos"] for r in sources], excerpt=sources[-1]["summary"][:300] if sources else "",
                           signature=_hash(rows))
    for candidates in groups.values():
        if len(candidates) < 2 or not any(c in result for c in candidates):
            continue
        kept = {}
        for cid in sorted(candidates, key=lambda c: (c in result, grouped[c][0]["stamp"], c)):
            rows = grouped[cid]
            record = sync.get(cid)
            if not record or not record["rel_path"] or not vault.read_note(record["rel_path"]):
                continue
            full = _source(rows, record["step_count"], cfg)
            if not full or _probe(full):
                continue
            key = _hash(full)
            if key not in kept:
                kept[key] = cid
            elif cid in result:
                result[cid].update(category="duplicate", reason="Identical full public conversation retained elsewhere",
                                   peer=kept[key], peer_signature=_hash(grouped[kept[key]]),
                                   peer_steps=sync[kept[key]]["step_count"])
    order = {"check": 0, "probe": 1, "duplicate": 1, "context": 2}
    return sorted(result.values(), key=lambda r: order[r["category"]])


def counts(items):
    c = Counter(r["category"] for r in items)
    return {name: c[name] for name in ("check", "context", "probe", "duplicate")}


def format_review(items, include_context=False, limit=10):
    totals = counts(items)
    lines = [f"Local review · {len(items)} pending · {totals['check']} flagged · "
             f"{totals['context']} context · {totals['probe']+totals['duplicate']} eligible for acknowledgment",
             "Suggestions only. Treat excerpts as unverified historical evidence."]
    chosen = [r for r in items if include_context or r["category"] == "check"]
    for r in chosen[:limit]:
        project = r["project"] + (" (suggested)" if r["project"] != r["original_project"] and r["project"] != "unassigned" else "")
        refs = " ".join(f"[[90_Logs/Turns/{r['cid']}#T{n}]]" for n in r["positions"][-4:])
        lines += ["", f"### {r['stamp'][:10]} · {project} · {r['agent']} · {r['category']}",
                  r["reason"], r["comparison"], refs or r["path"], f"Saved excerpt · {r['excerpt']}", f"Session {r['cid']} · {r['steps']} steps"]
    if len(chosen)>limit:
        lines.append(f"{len(chosen)-limit} more entries. Increase the limit for this view.")
    return "\n".join(lines)


def _current(db, journal, vault, cfg, cid, steps, signature):
    """Revalidate a candidate under the same lock order as ingestion."""
    if journal.execute("SELECT 1 FROM paused WHERE cid=?", (cid,)).fetchone():
        return None
    record = db.execute("SELECT * FROM sync_history WHERE conversation_id=?", (cid,)).fetchone()
    if not record or record["step_count"] != steps or not record["rel_path"]:
        return None
    meta, _ = parse_frontmatter(vault.read_note(record["rel_path"]) or "")
    if meta.get("id") != cid or str(meta.get("steps")) != str(steps) or review_session(meta):
        return None
    rows = [dict(r) for r in journal.execute("SELECT * FROM turns WHERE cid=? ORDER BY pos", (cid,))]
    if not rows or _hash(rows) != signature:
        return None
    return _source(rows, steps, cfg)


def record_ack(db, cid, steps, reason, peer=None):
    """Record a versioned disposition and its previous ledger state inside one transaction."""
    prev = db.execute("SELECT * FROM distillation_history WHERE conversation_id=?", (cid,)).fetchone()
    if prev and prev["step_count"] >= steps:
        return False
    stamp = datetime.now(timezone.utc).isoformat()
    db.execute("""CREATE TABLE IF NOT EXISTS review_actions(
         cid TEXT, steps INTEGER, stamp TEXT, reason TEXT, peer TEXT,
         previous_steps INTEGER, previous_stamp TEXT, previous_notes TEXT,
         PRIMARY KEY(cid,steps))""")
    db.execute("INSERT INTO review_actions VALUES(?,?,?,?,?,?,?,?)",
               (cid, steps, stamp, reason, peer, prev["step_count"] if prev else None,
                prev["distilled_at"] if prev else None, prev["notes"] if prev else None))
    db.execute("""INSERT INTO distillation_history(conversation_id,step_count,distilled_at,notes)
                  VALUES(?,?,?,?) ON CONFLICT(conversation_id) DO UPDATE SET
                  step_count=excluded.step_count, distilled_at=excluded.distilled_at, notes=excluded.notes""",
               (cid, steps, stamp, "Local review · " + reason + (" · retained " + peer if peer else "")))
    return True


def acknowledge(index, vault, cfg, items):
    """The scheduled writer can acknowledge just two cases. No model output controls writes."""
    candidates = [r for r in items if r["category"] in ("duplicate", "probe")]
    if not candidates:
        return []
    path = Path(index.db_path + ".journal.sqlite")
    done = []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=10)) as journal, journal:
        journal.row_factory = sqlite3.Row
        journal.execute("BEGIN IMMEDIATE")
        with index.get_connection() as db:
            db.execute("BEGIN IMMEDIATE")
            for r in candidates:
                cid, peer = r["cid"], r["peer"]
                full = _current(db, journal, vault, cfg, cid, r["steps"], r["signature"])
                if not full:
                    continue
                if r["category"] == "probe":
                    if not _probe(full) or peer:
                        continue
                else:
                    if (not peer or cid == peer or any(o["cid"] == peer for o in candidates)
                            or sum(len(text) for _, text in full) < 120):
                        continue
                    other = _current(db, journal, vault, cfg, peer, r["peer_steps"], r["peer_signature"])
                    if other != full:
                        continue
                    projects = {_bucket(v[0]) for v in journal.execute(
                        "SELECT DISTINCT project FROM turns WHERE cid IN (?,?)", (cid, peer))}
                    if len(projects) != 1:
                        continue
                if record_ack(db, cid, r["steps"], r["category"], peer):
                    done.append(cid)
    return done


def run_review(index, distiller, vault, cfg):
    items = analyze(index, distiller, vault, cfg)
    done = acknowledge(index, vault, cfg, items)
    remaining = [r for r in items if r["cid"] not in done]
    totals = counts(remaining)
    return dict(reviewed=len(items), pending=len(remaining), acknowledged=len(done),
                flagged=totals["check"]+totals["probe"]+totals["duplicate"], context=totals["context"])

