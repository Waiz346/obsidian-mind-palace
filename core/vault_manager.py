import os
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple

PALACE_WINGS: Dict[str, Dict[str, str]] = {
    "01_Explicit_Rules": {
        "label": "Explicit Rules & Constraints",
        "authority": "explicit",
        "description": "User-stated rules, tone constraints, and protocols. Highest authority; never auto-scraped."
    },
    "02_Projects": {
        "label": "Projects (Canonical State)",
        "authority": "distilled",
        "description": "One canonical note per project with verified metrics, architecture, and local paths."
    },
    "03_Career": {
        "label": "Career & Applications",
        "authority": "distilled",
        "description": "Verified resume data, skills, AI proficiency, and internship/job preparation."
    },
    "04_System_and_Tools": {
        "label": "System & Local Agent Setup",
        "authority": "distilled",
        "description": "PC environment, Antigravity/Codex shared config, local LLMs, and tooling."
    },
    "05_Finance": {
        "label": "Finance & Portfolio",
        "authority": "distilled",
        "description": "Portfolio research, market notes, and financial strategy isolated from engineering context."
    }
}

LOGS_SESSIONS_REL = "90_Logs/Sessions"
LOGS_ARCHIVES_REL = "90_Logs/Archives"
MAP_FILENAME = "00_Map.md"

# Soft character budgets per wing (Hermes-inspired capacity discipline without silent drops)
WING_CHAR_LIMITS: Dict[str, int] = {
    "01_Explicit_Rules": 3000,
    "02_Projects": 5000,
    "03_Career": 4500,
    "04_System_and_Tools": 4000,
    "05_Finance": 4000,
    "Root": 4500,
}

_SECRET_PATTERNS = [
    # Scrub all lines of a key, including a preview truncated before the end marker.
    (re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----.*?"
                r"(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----|\Z)", re.S), "[REDACTED]"),
    # Bearer / Authorization tokens
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]{12,}=*", re.IGNORECASE), r"\1[REDACTED]"),
    # Well-known API key prefixes (OpenAI, Gemini/Google, GitHub, AWS, Slack, Stripe)
    (re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{16,}|AIza[0-9A-Za-z_\-]{25,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9\-]{10,}|(?:sk|pk)_(?:live|test)_[A-Za-z0-9]{16,})\b"), "[REDACTED_KEY]"),
    # URL query-string credential parameters (?api_key=..., &token=..., &X-Amz-Signature=...)
    (re.compile(r"([?&](?:api[_-]?key|access[_-]?token|auth[_-]?token|token|secret|password|passwd|sig|signature|x-amz-signature|x-amz-security-token|key)=)([^&\s\"')]+)", re.IGNORECASE), r"\1[REDACTED]"),
    # URL userinfo (https://user:pass@host)
    (re.compile(r"(https?://)([^/\s:@]+:[^/\s@]+)(@)", re.IGNORECASE), r"\1[REDACTED]\3"),
]

# Match quoted keys and values containing spaces or escapes. Leave the rest of
# a JSON object intact. Bare assignments stop at a delimiter or whitespace.
_ASSIGNMENT = re.compile(
    r"""(\b(?:[a-z0-9]+[_-]){0,8}(?:api[_-]?key|(?:access|auth|refresh)?token|"""
    r"""(?:client|jwt)?secret|secret[_-]?(?:access[_-]?)?key|"""
    r"""private[_-]?key|password|passwd)\b["']?[ \t]*[:=][ \t]*)"""
    r"""(?:"(?:\\.|[^"\\\r\n])*(?:"|(?=\r?\n|\Z))|'(?:\\.|[^'\\\r\n])*(?:'|(?=\r?\n|\Z))|[^\s"',;}{&]+)""",
    re.I,
)


def _mask_assignment(match):
    prefix = match[1]
    first = match[0][len(prefix)]
    quote = first if first in ("'", '"') else ""
    return prefix + quote + "[REDACTED]" + quote


def scrub_secrets(text: str) -> str:
    """Masks API keys, Bearer tokens, URL credential params, and key=value secrets before disk storage."""
    if not text:
        return text
    cleaned = text
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return _ASSIGNMENT.sub(_mask_assignment, cleaned)


def get_room_capacity(rel_path: str, content: str) -> Dict[str, Any]:
    """Computes character budget usage for a Mind Palace room or 00_Map.md."""
    norm = rel_path.replace("\\", "/").lstrip("/")
    wing = norm.split("/")[0] if "/" in norm else "Root"
    limit = WING_CHAR_LIMITS.get(wing, 5000)
    chars = len(content or "")
    pct = round((chars / limit) * 100) if limit > 0 else 0
    if pct > 100:
        status = "over_budget"
    elif pct >= 80:
        status = "warning"
    else:
        status = "ok"
    return {
        "wing": wing,
        "chars": chars,
        "limit": limit,
        "pct": pct,
        "status": status,
        "meter": f"[{pct}% — {chars:,}/{limit:,} chars]",
    }


def sanitize_filename(name: str) -> str:
    clean = re.sub(r'[\\/*?:"<>|]', "", name)
    clean = clean.replace("\n", " ").replace("\r", " ").strip()
    return clean[:70] if clean else "Untitled"


def infer_authority(rel_path: str) -> str:
    norm = rel_path.replace("\\", "/").lstrip("/")
    if norm.count("/") > 1:
        return "log"
    if norm.startswith("01_Explicit_Rules/"):
        return "explicit"
    for wing in ("02_Projects/", "03_Career/", "04_System_and_Tools/", "05_Finance/"):
        if norm.startswith(wing):
            return "distilled"
    if norm == MAP_FILENAME:
        return "distilled"
    return "log"


def parse_frontmatter(content: str) -> Tuple[Dict[str, Any], str]:
    if not content.startswith("---"):
        return {}, content
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}, content
    yaml_text = parts[1]
    body = parts[2].lstrip("\r\n")
    meta: Dict[str, Any] = {}
    current_list = None
    for line in yaml_text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("- ") and current_list is not None:
            meta[current_list].append(s[2:].strip().strip('"').strip("'"))
        elif ":" in s:
            k, v = s.split(":", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if not v:
                meta[k] = []
                current_list = k
            else:
                meta[k] = v
                current_list = None
    return meta, body


def serialize_frontmatter(meta: Dict[str, Any]) -> str:
    lines = ["---"]
    for k, v in meta.items():
        if isinstance(v, list):
            lines.append(f"{k}:")
            for item in v:
                safe_item = str(item).replace('"', '\\"')
                lines.append(f'  - "{safe_item}"')
        elif isinstance(v, bool):
            lines.append(f"{k}: {'true' if v else 'false'}")
        elif isinstance(v, (int, float)):
            lines.append(f"{k}: {v}")
        else:
            safe_val = str(v).replace('"', '\\"').replace("\n", " ").strip()
            lines.append(f'{k}: "{safe_val}"')
    lines.append("---")
    return "\n".join(lines)


class VaultManager:
    def __init__(self, vault_path: str):
        self.vault_path = Path(vault_path)
        self.ensure_structure()

    def ensure_structure(self):
        self.vault_path.mkdir(parents=True, exist_ok=True)
        for wing in PALACE_WINGS:
            (self.vault_path / wing).mkdir(parents=True, exist_ok=True)
        (self.vault_path / LOGS_SESSIONS_REL).mkdir(parents=True, exist_ok=True)
        (self.vault_path / LOGS_ARCHIVES_REL).mkdir(parents=True, exist_ok=True)
        (self.vault_path / ".obsidian").mkdir(parents=True, exist_ok=True)

    @property
    def sessions_dir(self) -> Path:
        return self.vault_path / LOGS_SESSIONS_REL

    @property
    def archives_dir(self) -> Path:
        return self.vault_path / LOGS_ARCHIVES_REL

    def _find_existing_session_file(self, cid: str) -> Optional[Path]:
        if not cid:
            return None
        needle = f'id: "{cid}"'
        for f in self.sessions_dir.glob("*.md"):
            try:
                with open(f, "r", encoding="utf-8", errors="replace") as fp:
                    head = "".join(fp.readline() for _ in range(10))
                    if needle in head:
                        return f
            except Exception:
                continue
        return None

    def write_conversation_note(
        self,
        data: Dict[str, Any],
        existing_rel_path: Optional[str] = None
    ) -> Tuple[str, Optional[str]]:
        """
        Writes a deduplicated session log under 90_Logs/Sessions/.
        Returns (new_rel_path, removed_old_rel_path_or_None).
        Never auto-creates Preferences/ or Topics/ files.
        """
        cid = data.get("conversation_id", "")
        agent = data.get("agent", "antigravity")
        title = scrub_secrets(data.get("title", "Conversation"))
        date_str = data.get("date", datetime.now().strftime("%Y-%m-%d"))
        summary = scrub_secrets(data.get("summary", ""))
        topics = data.get("topics", [])
        user_requests = [scrub_secrets(r) for r in data.get("user_requests", [])]
        files_touched = [scrub_secrets(f) for f in data.get("files_touched", [])]
        commands_run = [scrub_secrets(c) for c in data.get("commands_run", [])]
        step_count = data.get("step_count", 0)

        safe_title = sanitize_filename(title)
        agent_clean = agent.capitalize()
        filename = f"{date_str} - [{agent_clean}] {safe_title}.md"
        new_rel = f"{LOGS_SESSIONS_REL}/{filename}"
        file_path = self.vault_path / new_rel

        # Preserve links and disambiguate threads with identical titles.
        removed_old_rel = None
        found = self._find_existing_session_file(cid)
        if found:
            file_path = found
        elif file_path.exists():
            file_path = file_path.with_name(file_path.stem + " " + cid + ".md")
        new_rel = file_path.relative_to(self.vault_path).as_posix()

        tags = ["log", "session", f"agent/{agent}"] + [f"topic/{t}" for t in topics]
        meta = {
            "id": cid,
            "agent": agent,
            "authority": "log",
            "title": safe_title,
            "date": date_str,
            "updated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "steps": step_count,
            "tags": tags,
        }
        if topics:
            meta["topics"] = topics

        body_lines = [
            f"# [{agent_clean}] {safe_title}",
            "",
            f"> **Summary**: {summary}",
            "",
            "## User Requests",
        ]
        if user_requests:
            for i, req in enumerate(user_requests[:6]):
                preview = req.split("\n")[0][:140]
                body_lines.append(f"{i+1}. {preview}")
        else:
            body_lines.append("*No user prompt recorded.*")
        body_lines.append("")

        if files_touched or commands_run:
            body_lines.append("## Artifacts & Commands")
            if files_touched:
                body_lines.append("**Files:** " + ", ".join(f"`{f}`" for f in files_touched[:10]))
            if commands_run:
                body_lines.append("**Commands:**")
                for c in commands_run[:6]:
                    body_lines.append(f"- `{c}`")
            body_lines.append("")

        body_lines.append(f"*Raw session log from {agent_clean} (`{cid}`). Distill durable facts into `02_Projects/` or `03_Career/`.*")

        full_content = serialize_frontmatter(meta) + "\n\n" + "\n".join(body_lines) + "\n"
        file_path.parent.mkdir(parents=True, exist_ok=True)
        from .shared import atomic
        atomic(file_path, full_content)

        return new_rel, removed_old_rel

    def upsert_room_note(
        self,
        rel_path: str,
        content: str,
        section: str = "",
        summary: str = "",
        source_agent: str = "antigravity",
        title: str = ""
    ) -> str:
        """
        Creates or updates a canonical Mind Palace room note (01_Explicit_Rules through 05_Finance).
        If `section` is provided, replaces or appends under `## {section}`.
        """
        clean_rel = rel_path.replace("\\", "/").lstrip("/")
        if not clean_rel.endswith(".md"):
            clean_rel += ".md"
        if scrub_secrets(clean_rel[:-3]) != clean_rel[:-3]:
            raise ValueError("Use a room filename without credentials.")
        title = scrub_secrets(title)
        section = scrub_secrets(section)

        wing = clean_rel.split("/")[0] if "/" in clean_rel else ""
        if wing not in PALACE_WINGS or clean_rel.count("/") != 1:
            raise ValueError(f"Room must be inside one of: {', '.join(PALACE_WINGS.keys())}")

        target = (self.vault_path / clean_rel).resolve()
        target.relative_to(self.vault_path.resolve())  # boundary check
        target.parent.mkdir(parents=True, exist_ok=True)

        authority = PALACE_WINGS[wing]["authority"]
        now_date = datetime.now().strftime("%Y-%m-%d")

        if target.exists():
            raw = target.read_text(encoding="utf-8", errors="replace")
            meta, body = parse_frontmatter(raw)
        else:
            meta = {
                "title": title or target.stem.replace("_", " ").title(),
                "wing": wing,
                "authority": authority,
                "summary": summary or f"{wing} memory room",
                "tags": [authority, wing.lower()],
            }
            body = f"# {meta['title']}\n"

        meta["authority"] = authority
        meta["wing"] = wing
        meta["updated_at"] = now_date
        meta["source_agent"] = source_agent
        safe_content = scrub_secrets(content)
        safe_summary = scrub_secrets(summary) if summary else ""
        if safe_summary:
            meta["summary"] = safe_summary
        if title:
            meta["title"] = title

        if section:
            sec_header = f"## {section.strip()}"
            pattern = re.compile(
                r"(^##\s+" + re.escape(section.strip()) + r"\s*$)(.*?)(?=^##\s+|\Z)",
                re.MULTILINE | re.DOTALL
            )
            replacement = f"{sec_header}\n\n{safe_content.strip()}\n\n"
            if pattern.search(body):
                body = pattern.sub(lambda _: replacement, body, count=1)
            else:
                body = body.rstrip() + f"\n\n{replacement}"
        else:
            # Replace full body
            body = safe_content.strip() + "\n"

        final_text = serialize_frontmatter(meta) + "\n\n" + body.lstrip("\r\n")
        from .shared import atomic
        atomic(target, final_text)
        self.update_map()
        return clean_rel

    def update_map(self):
        """Generates the compact root Mind Palace index at 00_Map.md with room capacity meters."""
        stats = self.get_stats()
        body_lines = [
            "# Mind Palace Map",
            "",
            "> Read this map first to pick a room. Use `search_obsidian_memory` only as a fallback across logs or multi-room queries.",
            "> **Conflict resolution:** Current prompt > `01_Explicit_Rules` > newer `02–05` distilled rooms > `90_Logs`.",
            ""
        ]

        for wing, info in PALACE_WINGS.items():
            wing_dir = self.vault_path / wing
            files = sorted(wing_dir.glob("*.md")) if wing_dir.exists() else []
            limit = WING_CHAR_LIMITS.get(wing, 5000)
            body_lines.append(f"## {wing} — {info['label']} (budget: {limit:,} chars/room)")
            if not files:
                body_lines.append("*(empty)*")
            else:
                for f in files:
                    rel = f"{wing}/{f.name}"
                    try:
                        raw_text = f.read_text(encoding="utf-8", errors="replace")
                        meta, _ = parse_frontmatter(raw_text)
                    except Exception:
                        raw_text = ""
                        meta = {}
                    cap = get_room_capacity(rel, raw_text)
                    badge = f"⚠ {cap['pct']}%" if cap["status"] != "ok" else f"{cap['pct']}%"
                    summ = meta.get("summary") or f.stem.replace("_", " ")
                    upd = meta.get("updated_at") or datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d")
                    body_lines.append(f"- [[{rel}|{f.stem}]] ({upd} | {badge}): {summ}")
            body_lines.append("")

        # Compact log footer
        archives = sorted(self.archives_dir.glob("*.md"), reverse=True) if self.archives_dir.exists() else []
        body_lines.append("## 90_Logs — Raw Sessions & Monthly Archives (Search Only)")
        body_lines.append(
            f"- **Sessions (`90_Logs/Sessions/`):** {stats['conversations']} deduplicated sessions "
            f"({stats['active_conversations']} active, {stats['compressed_conversations']} compressed | "
            f"{stats['antigravity_conversations']} Antigravity, {stats['codex_conversations']} Codex)"
        )
        if archives:
            arch_links = ", ".join(f"[[{LOGS_ARCHIVES_REL}/{a.name}|{a.stem}]]" for a in archives[:6])
            body_lines.append(f"- **Archives (`90_Logs/Archives/`):** {arch_links}")
        body_lines.append("")

        header = [
            "---",
            'title: "Agent Mind Palace Map"',
            'authority: "distilled"',
            f'updated_at: "{datetime.now().strftime("%Y-%m-%d")}"',
            "tags:",
            '  - "moc"',
            '  - "mind-palace"',
            "---",
            "",
        ]
        body_lines.append("\nGenerated project updates: 02_Projects/History/ · Cited messages: 90_Logs/Turns/ · Check conflicts against sources.")
        draft = "\n".join(header + body_lines)
        map_cap = get_room_capacity(MAP_FILENAME, draft)
        body_lines.insert(4, f"> **Map Capacity:** `{map_cap['meter']}`")
        final_map = "\n".join(header + body_lines)

        map_path = self.vault_path / MAP_FILENAME
        from .shared import atomic
        atomic(map_path, final_map)

    # Alias for backward compatibility with hooks/indexer/compressor
    def update_dashboard(self):
        self.update_map()

    def get_stats(self) -> Dict[str, Any]:
        wing_counts: Dict[str, int] = {}
        rooms_total = 0
        for wing in PALACE_WINGS:
            p = self.vault_path / wing
            cnt = len(list(p.glob("*.md"))) if p.exists() else 0
            wing_counts[wing] = cnt
            rooms_total += cnt

        raw_session_files = list(self.sessions_dir.glob("*.md")) if self.sessions_dir.exists() else []
        from .policy import review_session
        session_files = []
        compressed_count = 0
        for c in raw_session_files:
            try:
                with open(c, "r", encoding="utf-8", errors="replace") as fp:
                    head = "".join(fp.readline() for _ in range(18))
                meta, _ = parse_frontmatter(head + "\n---\n") if head.startswith("---") else ({}, "")
                if review_session(meta) or "[Codex] Guardian review" in c.name:
                    continue
                session_files.append(c)
                if "compressed: true" in head:
                    compressed_count += 1
            except Exception:
                session_files.append(c)

        conv_count = len(session_files)
        ag_count = len([c for c in session_files if "[Antigravity]" in c.name])
        cdx_count = len([c for c in session_files if "[Codex]" in c.name])
        archive_count = len(list(self.archives_dir.glob("*.md"))) if self.archives_dir.exists() else 0

        total_bytes = 0
        total_md = 0
        for root, _, files in os.walk(self.vault_path):
            if ".obsidian" in root:
                continue
            for f in files:
                if f.endswith(".md"):
                    total_md += 1
                    try:
                        total_bytes += os.path.getsize(os.path.join(root, f))
                    except Exception:
                        pass

        return {
            "vault_path": str(self.vault_path),
            "rooms_total": rooms_total,
            "wings": wing_counts,
            "explicit_rules": wing_counts.get("01_Explicit_Rules", 0),
            "projects": wing_counts.get("02_Projects", 0),
            "career": wing_counts.get("03_Career", 0),
            "system_tools": wing_counts.get("04_System_and_Tools", 0),
            "finance": wing_counts.get("05_Finance", 0),
            # Legacy-compatible keys for web dashboard
            "conversations": conv_count,
            "active_conversations": conv_count - compressed_count,
            "compressed_conversations": compressed_count,
            "antigravity_conversations": ag_count,
            "codex_conversations": cdx_count,
            "archives": archive_count,
            "topics": wing_counts.get("02_Projects", 0) + wing_counts.get("03_Career", 0) + wing_counts.get("04_System_and_Tools", 0) + wing_counts.get("05_Finance", 0),
            "preferences": wing_counts.get("01_Explicit_Rules", 0),
            "total_notes": total_md,
            "vault_size_kb": round(total_bytes / 1024, 2)
        }

    def list_notes(self, include_internal: bool = True) -> List[Dict[str, Any]]:
        notes = []
        for root, _, files in os.walk(self.vault_path):
            if ".obsidian" in root:
                continue
            for f in files:
                if not f.endswith(".md"):
                    continue
                full_p = Path(root) / f
                rel_p = full_p.relative_to(self.vault_path)
                rel_str = str(rel_p).replace("\\", "/")
                parts = rel_p.parts
                if len(parts) == 1:
                    folder = "Root"
                elif len(parts) >= 3 and parts[0] in ("90_Logs", "02_Projects", "Palace"):
                    folder = f"{parts[0]}/{parts[1]}"
                else:
                    folder = parts[0]

                if not include_internal:
                    if folder == "90_Logs/Sessions" and "[Codex] Guardian review" in f:
                        continue
                    if folder == "02_Projects/History" and re.fullmatch(r"other_[0-9a-f]{10}\.md", f):
                        continue

                authority = infer_authority(rel_str)
                is_compressed = False
                if folder == "90_Logs/Archives":
                    agent = "archive"
                elif "[Codex]" in f:
                    agent = "codex"
                elif "[Antigravity]" in f:
                    agent = "antigravity"
                elif folder == "Root":
                    agent = "hub"
                else:
                    agent = "shared"

                if folder == "90_Logs/Sessions":
                    try:
                        with open(full_p, "r", encoding="utf-8", errors="replace") as nf:
                            head = "".join(nf.readline() for _ in range(15))
                            if "compressed: true" in head:
                                is_compressed = True
                    except Exception:
                        pass

                notes.append({
                    "filename": f,
                    "rel_path": rel_str,
                    "title": full_p.stem,
                    "folder": folder,
                    "authority": authority,
                    "agent": agent,
                    "compressed": is_compressed,
                    "size": full_p.stat().st_size,
                    "updated_at": datetime.fromtimestamp(full_p.stat().st_mtime).isoformat()
                })
        return sorted(notes, key=lambda x: x["updated_at"], reverse=True)

    def read_note(self, rel_path: str) -> Optional[str]:
        target = (self.vault_path / rel_path.lstrip("/\\")).resolve()
        try:
            target.relative_to(self.vault_path.resolve())
        except (ValueError, RuntimeError):
            return None
        if target.exists() and target.is_file():
            return target.read_text(encoding="utf-8", errors="replace")
        return None
