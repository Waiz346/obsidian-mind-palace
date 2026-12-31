import re
from abc import ABC, abstractmethod
from typing import Dict, List, Any, Optional


def clean_text(text: str) -> str:
    if not text:
        return ""
    text = re.sub(r'<USER_REQUEST>\s*', '', text)
    text = re.sub(r'\s*</USER_REQUEST>', '', text)
    text = re.sub(r'<ADDITIONAL_METADATA>[\s\S]*?</ADDITIONAL_METADATA>', '', text)
    text = re.sub(r'<USER_SETTINGS_CHANGE>[\s\S]*?</USER_SETTINGS_CHANGE>', '', text)
    return text.strip()


def extract_topics(text: str) -> List[str]:
    keywords = [
        "python", "javascript", "typescript", "rust", "go", "java", "react", "html", "css",
        "sql", "sqlite", "postgres", "redis", "docker", "kubernetes", "terraform", "fastapi",
        "graphql", "websocket", "git", "bash", "powershell", "obsidian", "antigravity", "codex",
        "mcp", "agent", "subagent", "rag", "embeddings", "onnx", "clustering", "classification",
        "regression", "machine-learning", "deep-learning", "gpu", "cuda", "optimization",
        "testing", "security", "audit", "ci", "frontend", "backend", "database", "cloud",
    ]
    lower = text.lower()
    found = []
    for kw in keywords:
        if re.search(r'\b' + re.escape(kw) + r'\b', lower):
            found.append(kw)
    return found[:8]


def extract_preferences(user_inputs: List[str]) -> List[str]:
    prefs = []
    pref_patterns = [
        r"(?:i prefer|i want|please always|don't|do not|never|always use|remember to)\s+([^.!?\n]{10,120})",
        r"(?:my preference is|keep it|make sure to)\s+([^.!?\n]{10,120})",
    ]
    for inp in user_inputs:
        for pat in pref_patterns:
            for m in re.findall(pat, inp, re.IGNORECASE):
                clean_pref = m.strip()
                if clean_pref and clean_pref not in prefs:
                    prefs.append(clean_pref)
    return prefs[:5]


class BaseAgentParser(ABC):
    @property
    @abstractmethod
    def agent_name(self) -> str:
        pass

    @abstractmethod
    def is_available(self) -> bool:
        pass

    @abstractmethod
    def list_sessions(self) -> List[Dict[str, Any]]:
        pass

    @abstractmethod
    def parse_session(self, session_meta: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        pass
