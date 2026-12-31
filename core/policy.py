"""Rules shared by import, project views, distillation and both search engines."""
import re

REVIEW_TITLE = "guardian review"
REVIEW_PREFIX = "The following is the Codex agent history added since your last approval assessment"
HISTORY = "02_Projects/History/"


def review_session(meta):
    return (str(meta.get("agent", "")).lower() == "codex"
            and str(meta.get("title", "")).strip().casefold() == REVIEW_TITLE)


def internal_message(text):
    return text.lstrip().startswith(("<send_user_message_question_reply>", REVIEW_PREFIX))


def normalized_query(text):
    return re.sub(r"\bmind[-_ ]?palace\b", "mind palace", text, flags=re.I).strip()


# Old versions imported review threads as if they were ordinary Codex chats.
# Keep the original journal, Markdown and T numbers intact. A single old
# session file can be linked to several different review IDs.
REVIEW_IDS = """
    SELECT s.conversation_id FROM sync_history s
    JOIN notes r ON r.rel_path = s.rel_path
    WHERE r.rel_path GLOB '90_Logs/Sessions/*'
      AND lower(trim(r.title)) = 'guardian review'
      AND (r.rel_path LIKE '%[Codex]%' OR r.tags LIKE '%agent/codex%')
"""


def review_ids(index):
    with index.get_connection() as con:
        return {r[0] for r in con.execute(REVIEW_IDS)}


def scope_sql(scope, wings):
    """Return SQL and bound parameters for the notes alias n. Never trust a log's YAML."""
    scope = (scope or "all").strip().lower()
    if scope in wings and scope != "logs":
        prefixes = wings[scope]
        # Only top-level notes are rooms. History is a projection of turn evidence.
        return "(" + " OR ".join("(n.rel_path GLOB ? AND n.rel_path NOT GLOB ?)" for _ in prefixes) + ")", [
            pattern for prefix in prefixes for pattern in (prefix + "*.md", prefix + "*/*")]
    if scope not in ("all", "logs"):
        return "0", []
    # Find individual turns, not another copy of every turn in History.
    # Archives with review links are old tables of contents, not primary sources.
    parts = [
        "n.rel_path NOT GLOB '02_Projects/History/*'",
        "NOT (n.rel_path GLOB '90_Logs/Sessions/*' AND lower(trim(n.title)) = 'guardian review' "
        "AND (n.rel_path LIKE '%[Codex]%' OR n.tags LIKE '%agent/codex%'))",
        f"n.rel_path NOT IN (SELECT '90_Logs/Turns/' || conversation_id || '.md' FROM ({REVIEW_IDS}))",
        "NOT (n.rel_path GLOB '90_Logs/Archives/*' AND instr(n.content,'Guardian review') > 0)",
        "NOT (n.rel_path GLOB '90_Logs/Turns/*' AND instr(n.content,?) > 0)",
    ]
    if scope == "logs":
        parts.append("(n.rel_path GLOB '90_Logs/*' OR n.rel_path GLOB 'Palace/*')")
    return " AND ".join(parts), [REVIEW_PREFIX]

