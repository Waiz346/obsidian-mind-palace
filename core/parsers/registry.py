from typing import List, Dict, Any
from .base import BaseAgentParser
from .antigravity import AntigravityParser
from .codex import CodexParser

def get_registered_parsers(antigravity_dir: str = "", codex_dir: str = "") -> List[BaseAgentParser]:
    parsers = []
    
    ag_parser = AntigravityParser(antigravity_dir) if antigravity_dir else AntigravityParser()
    if ag_parser.is_available():
        parsers.append(ag_parser)

    cdx_parser = CodexParser(codex_dir) if codex_dir else CodexParser()
    if cdx_parser.is_available():
        parsers.append(cdx_parser)

    return parsers

def discover_all_sessions(parsers: List[BaseAgentParser]) -> List[Dict[str, Any]]:
    all_sessions = []
    for p in parsers:
        try:
            sess_list = p.list_sessions()
            all_sessions.extend(sess_list)
        except Exception as e:
            print(f"[registry] Error discovering sessions for {p.agent_name}: {e}")
    return all_sessions
