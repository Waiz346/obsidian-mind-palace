import re
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Any, Optional, Tuple

from .config import load_config
from .vault_manager import VaultManager, LOGS_SESSIONS_REL, LOGS_ARCHIVES_REL, parse_frontmatter, scrub_secrets
from .indexer import MemoryIndexer
from .policy import review_session
from .shared import atomic


class MemoryCompressor:
    def __init__(self, vault_mgr: VaultManager, indexer: MemoryIndexer, config: Optional[dict] = None):
        self.vault_mgr = vault_mgr
        self.indexer = indexer
        self.config = config or load_config()

    def should_compress(self) -> Tuple[bool, str, List[Path]]:
        if not self.config.get("compression_enabled", True):
            return False, "Compression disabled in config.", []

        conv_dir = self.vault_mgr.sessions_dir
        if not conv_dir.exists():
            return False, "Sessions folder does not exist.", []

        threshold_notes = self.config.get("compression_threshold_notes", 25)
        older_than_days = self.config.get("compression_older_than_days", 14)
        keep_recent = self.config.get("compression_keep_recent", 12)

        conv_files = sorted(list(conv_dir.glob("*.md")), key=lambda p: p.name)
        total_convs = len(conv_files)

        uncompressed = []
        now = datetime.now()

        for f in conv_files:
            try:
                cnt = f.read_text(encoding="utf-8", errors="replace")
                meta, _ = parse_frontmatter(cnt)
                if review_session(meta):
                    total_convs -= 1
                    continue
                if meta.get("compressed") in ("true", True):
                    continue

                date_val = meta.get("date")
                if not date_val:
                    match = re.match(r"^(\d{4}-\d{2}-\d{2})", f.name)
                    if match:
                        date_val = match.group(1)

                age_days = 0
                if date_val:
                    try:
                        note_dt = datetime.strptime(str(date_val)[:10], "%Y-%m-%d")
                        age_days = (now - note_dt).days
                    except Exception:
                        age_days = 0

                uncompressed.append({
                    "path": f,
                    "date": str(date_val or "1970-01-01"),
                    "age_days": age_days,
                    "meta": meta
                })
            except Exception:
                continue

        uncompressed.sort(key=lambda x: x["date"])

        eligible = []
        if len(uncompressed) > keep_recent:
            candidates = uncompressed[:-keep_recent]
            for c in candidates:
                if total_convs >= threshold_notes or c["age_days"] >= older_than_days:
                    eligible.append(c["path"])

        if eligible:
            reason = f"Found {len(eligible)} eligible sessions (total {total_convs} >= {threshold_notes} or age >= {older_than_days} days)."
            return True, reason, eligible

        return False, f"Within limits ({len(uncompressed)} active sessions, threshold {threshold_notes}).", []

    def compress_note(self, file_path: Path) -> Dict[str, Any]:
        raw_content = file_path.read_text(encoding="utf-8", errors="replace")
        meta, body = parse_frontmatter(raw_content)

        cid = meta.get("id", file_path.stem)
        agent = meta.get("agent", "antigravity")
        title = meta.get("title", file_path.stem)
        date_str = str(meta.get("date", file_path.name[:10]))[:10]
        steps = meta.get("steps", 0)

        topics = meta.get("topics", [])
        if isinstance(topics, str):
            topics = [topics]

        summary_match = re.search(r"> \*\*Summary\*\*:\s*(.*?)(?=\n\n|\Z)", body, re.DOTALL)
        summary = summary_match.group(1).strip() if summary_match else ""

        files_touched = re.findall(r"`([^`]+)`", body)

        user_requests_match = re.search(r"## (?:💬 )?User Requests(?: & Intent)?\n(.*?)(?=\n##|\Z)", body, re.DOTALL)
        user_requests = []
        if user_requests_match:
            for line in user_requests_match.group(1).splitlines():
                line = line.strip()
                if re.match(r"^\d+\.\s*", line):
                    req = re.sub(r"^\d+\.\s*", "", line).strip()
                    if req:
                        user_requests.append(req)

        synthesis_bullets = []
        if user_requests:
            synthesis_bullets.append(f"**Intent:** {'; '.join(r[:90] for r in user_requests[:3])}")
        if summary:
            if "Outcome:" in summary:
                outcome = summary.split("Outcome:", 1)[1].strip()
                synthesis_bullets.append(f"**Outcome:** {outcome[:240]}")
            else:
                synthesis_bullets.append(f"**Focus:** {summary[:240]}")
        if files_touched:
            synthesis_bullets.append(f"**Artifacts:** {', '.join(f'`{f}`' for f in files_touched[:6])}")

        yaml_lines = [
            "---",
            f'id: "{cid}"',
            f'agent: "{agent}"',
            'authority: "log"',
            f'title: "{str(title).replace(chr(34), "")}"',
            f'date: "{date_str}"',
            f"steps: {steps}",
            "compressed: true",
            f'compressed_at: "{datetime.now().isoformat()}"',
            "tags:",
            '  - "log"',
            '  - "session"',
            f'  - "agent/{agent}"',
            '  - "status/compressed"',
        ]
        for t in topics:
            yaml_lines.append(f'  - "topic/{t}"')
        if topics:
            yaml_lines.append("topics:")
            for t in topics:
                yaml_lines.append(f'  - "{t}"')
        yaml_lines.append("---")

        agent_label = agent.capitalize()
        body_lines = [
            f"# [{agent_label}] {title}",
            "",
            f"> Compressed session log ({steps} steps).",
            "",
            "## Synthesis",
        ]
        for b in synthesis_bullets:
            body_lines.append(f"- {b}")
        body_lines.append("")
        body_lines.append(f"*Compressed on {datetime.now().strftime('%Y-%m-%d')} from {agent_label} session `{cid}`.*")

        compressed_content = scrub_secrets("\n".join(yaml_lines) + "\n\n" + "\n".join(body_lines) + "\n")
        atomic(file_path, compressed_content)

        return {
            "file_path": file_path,
            "rel_path": str(file_path.relative_to(self.vault_mgr.vault_path)).replace("\\", "/"),
            "title": title,
            "agent": agent,
            "date": date_str,
            "month": date_str[:7] if len(date_str) >= 7 else "Unknown",
            "topics": topics,
            "summary": summary
        }

    def generate_monthly_digests(self) -> Dict[str, Path]:
        archives_dir = self.vault_mgr.archives_dir
        archives_dir.mkdir(parents=True, exist_ok=True)

        all_sessions = list(self.vault_mgr.sessions_dir.glob("*.md"))
        month_groups: Dict[str, List[Dict[str, Any]]] = {}

        for f in all_sessions:
            try:
                cnt = f.read_text(encoding="utf-8", errors="replace")
                meta, _ = parse_frontmatter(cnt)
                if review_session(meta):
                    continue
                if meta.get("compressed") in ("true", True):
                    date_val = str(meta.get("date", f.name[:10]))[:10]
                    month = date_val[:7] if len(date_val) >= 7 else "Unknown"
                    month_groups.setdefault(month, [])
                    topics = meta.get("topics", [])
                    if isinstance(topics, str):
                        topics = [topics]
                    month_groups[month].append({
                        "rel_path": f"{LOGS_SESSIONS_REL}/{f.name}",
                        "title": str(meta.get("title", f.stem)),
                        "agent": str(meta.get("agent", "antigravity")),
                        "date": date_val,
                        "topics": topics
                    })
            except Exception:
                continue

        created_digests: Dict[str, Path] = {}
        for month, items in sorted(month_groups.items()):
            if not items:
                continue
            items.sort(key=lambda x: x["date"])
            try:
                month_display = datetime.strptime(month, "%Y-%m").strftime("%B %Y")
            except Exception:
                month_display = month

            digest_path = archives_dir / f"{month} - Monthly Digest.md"
            ag_count = len([it for it in items if it["agent"] == "antigravity"])
            cdx_count = len([it for it in items if it["agent"] == "codex"])
            all_topics = sorted({t for it in items for t in it["topics"]})

            lines = [
                "---",
                f'title: "{month_display} Memory Digest"',
                f'month: "{month}"',
                'authority: "log"',
                f'updated_at: "{datetime.now().strftime("%Y-%m-%d")}"',
                "tags:",
                '  - "archive"',
                '  - "digest"',
                "---",
                "",
                f"# Memory Digest: {month_display}",
                "",
                f"> Consolidated log covering **{len(items)} sessions** ({ag_count} Antigravity, {cdx_count} Codex).",
                "",
                "| Date | Agent | Session | Topics |",
                "| :--- | :--- | :--- | :--- |",
            ]
            for it in items:
                badge = "Antigravity" if it["agent"] == "antigravity" else "Codex"
                topic_str = ", ".join(it["topics"][:3])
                title_clean = it["title"].replace("|", "-")
                lines.append(f"| `{it['date']}` | {badge} | [[{it['rel_path']}|{title_clean}]] | {topic_str} |")
            lines.append("")

            content = "\n".join(lines)
            atomic(digest_path, content)
            created_digests[month] = digest_path

            self.indexer.index_note(
                rel_path=f"{LOGS_ARCHIVES_REL}/{digest_path.name}",
                title=f"{month_display} Memory Digest",
                folder=LOGS_ARCHIVES_REL,
                tags=["archive", "digest"] + all_topics,
                topics=all_topics,
                content=content,
                authority="log"
            )

        return created_digests

    def run_compression(self, force: bool = False) -> Dict[str, Any]:
        should_run, reason, eligible = self.should_compress()
        if not should_run and not force:
            return {"status": "skipped", "reason": reason, "compressed_count": 0}

        if force and not eligible:
            for f in self.vault_mgr.sessions_dir.glob("*.md"):
                cnt = f.read_text(encoding="utf-8", errors="replace")
                meta, _ = parse_frontmatter(cnt)
                if not review_session(meta) and meta.get("compressed") not in ("true", True):
                    eligible.append(f)

        compressed_meta = []
        for file_p in eligible:
            try:
                res = self.compress_note(file_p)
                compressed_meta.append(res)
                cnt = file_p.read_text(encoding="utf-8", errors="replace")
                self.indexer.index_note(
                    rel_path=res["rel_path"],
                    title=res["title"],
                    folder=LOGS_SESSIONS_REL,
                    tags=res["topics"] + ["log", "session", f"agent/{res['agent']}", "status/compressed"],
                    topics=res["topics"],
                    content=cnt,
                    authority="log"
                )
            except Exception as e:
                print(f"[compressor] Error compressing {file_p}: {e}")

        digests = self.generate_monthly_digests()
        self.vault_mgr.update_map()
        stats = self.vault_mgr.get_stats()
        return {
            "status": "success",
            "reason": reason,
            "compressed_count": len(compressed_meta),
            "notes_compressed": len(compressed_meta),
            "monthly_digests": [p.name for p in digests.values()],
            "digests_created": len(digests),
            "active_notes": stats.get("active_conversations", 0),
            "total_notes": stats.get("total_notes", 0),
            "timestamp": datetime.now().isoformat()
        }

    def auto_compress_if_needed(self) -> Optional[Dict[str, Any]]:
        should_run, _, eligible = self.should_compress()
        if should_run and eligible:
            return self.run_compression()
        return None
