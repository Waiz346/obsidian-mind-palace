import os
import json
from pathlib import Path

DEFAULT_USER_HOME = Path.home()
DEFAULT_VAULT_PATH = os.environ.get(
    "OBSIDIAN_MEMORY_VAULT",
    str(DEFAULT_USER_HOME / "Documents" / "ObsidianVault" / "AntigravityMemory"),
)
DEFAULT_APP_DATA_DIR = os.environ.get(
    "ANTIGRAVITY_DATA_DIR",
    str(DEFAULT_USER_HOME / ".gemini" / "antigravity"),
)
DEFAULT_CODEX_DIR = os.environ.get(
    "CODEX_HOME",
    str(DEFAULT_USER_HOME / ".codex"),
)
PLUGIN_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE_PATH = Path(os.environ.get("OBSIDIAN_MEMORY_CONFIG", str(PLUGIN_DIR / "config.json")))
PID_FILE_PATH = PLUGIN_DIR / "server.pid"
DB_FILE_PATH = Path(os.environ.get("OBSIDIAN_MEMORY_DB", str(PLUGIN_DIR / "memory_index.db")))

DEFAULT_CONFIG = {
    "vault_path": DEFAULT_VAULT_PATH,
    "web_port": int(os.environ.get("OBSIDIAN_MEMORY_PORT", "3850")),
    "web_host": "127.0.0.1",
    "antigravity_dir": DEFAULT_APP_DATA_DIR,
    "codex_dir": DEFAULT_CODEX_DIR,
    "onnx_model_dir": os.environ.get("OBSIDIAN_MEMORY_MODEL_DIR", ""),
    "extra_site_packages": os.environ.get("OBSIDIAN_MEMORY_SITE_PACKAGES", ""),
    "project_rules": {},
    "workspace_rules": {},
    "auto_sync_on_start": True,
    "auto_sync_on_prompt": True,
    "background_sync_interval_sec": 60,
    "max_search_results": 10,
    "max_summary_tokens": 600,
    "compression_enabled": True,
    "compression_threshold_notes": 25,
    "compression_older_than_days": 14,
    "compression_keep_recent": 12,
    "compression_create_monthly_digest": True,
}


def load_config() -> dict:
    config = dict(DEFAULT_CONFIG)
    if CONFIG_FILE_PATH.exists():
        try:
            with open(CONFIG_FILE_PATH, "r", encoding="utf-8") as f:
                user_conf = json.load(f)
                config.update(user_conf)
        except Exception as e:
            print(f"[config] Warning: Failed to load {CONFIG_FILE_PATH}: {e}")
    return config


def save_config(new_config: dict) -> dict:
    current = load_config()
    current.update(new_config)
    try:
        CONFIG_FILE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(CONFIG_FILE_PATH, "w", encoding="utf-8") as f:
            json.dump(current, f, indent=2)
    except Exception as e:
        print(f"[config] Error saving {CONFIG_FILE_PATH}: {e}")
    return current
