"""Cross-platform installer, scheduler, and health check CLI for Obsidian Mind Palace."""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
STARTER_VAULT_DIR = REPO_ROOT / "examples" / "starter-vault"
CODEX_SYNC_SRC = REPO_ROOT / "integrations" / "codex" / "obsidian_sync.py"
CODEX_AGENTS_SNIPPET = REPO_ROOT / "integrations" / "codex" / "AGENTS_SNIPPET.md"

PLUGIN_ITEMS = [
    "plugin.json",
    "hooks.json",
    "mcp_config.json",
    "mcp_server.py",
    "run_distiller.py",
    "benchmark_memory.py",
    "README.md",
    "LICENSE",
    "assets",
    "core",
    "hooks",
    "rules",
    "skills",
    "scripts",
    "web",
]


def default_python_cmd() -> str:
    if sys.platform == "win32":
        return sys.executable or "python"
    return sys.executable or ("python3" if shutil.which("python3") else "python")


def init_vault(vault_path: Path) -> None:
    sys.path.insert(0, str(REPO_ROOT))
    from core.vault_manager import VaultManager, MAP_FILENAME

    vm = VaultManager(str(vault_path))
    seeded = 0
    if STARTER_VAULT_DIR.is_dir():
        for src_file in STARTER_VAULT_DIR.rglob("*.md"):
            rel = src_file.relative_to(STARTER_VAULT_DIR)
            if rel.as_posix() == MAP_FILENAME:
                continue
            dest = vault_path / rel
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dest)
                seeded += 1
    vm.update_map()
    print(f"[install] Vault initialized at {vault_path} ({seeded} starter room(s) seeded).")


def read_settings(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise ValueError(f"Cannot read existing {path.name}. Repair it before installing.") from None
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object in {path.name}. Existing file preserved.")
    return data


def read_hooks(path: Path) -> dict:
    data = read_settings(path)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict) or not isinstance(hooks.setdefault("Stop", []), list):
        raise ValueError("Unexpected hooks.json structure. Existing file preserved.")
    return data


def install_antigravity(target_dir: Path, vault_path: Path, py_cmd: str) -> None:
    if target_dir.resolve() == REPO_ROOT:
        raise ValueError("Choose a plugin installation directory separate from the source directory.")
    cfg_file = target_dir / "config.json"
    existing_cfg = read_settings(cfg_file)
    target_dir.mkdir(parents=True, exist_ok=True)
    for name in PLUGIN_ITEMS:
        src = REPO_ROOT / name
        dst = target_dir / name
        if not src.exists():
            continue
        if src.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            shutil.copy2(src, dst)

    # Write cross-platform python command into mcp_config.json and hooks.json
    py_bin = "python3" if (sys.platform != "win32" and shutil.which("python3")) else "python"
    mcp_cfg = {
        "mcpServers": {
            "obsidian-memory": {
                "command": py_bin,
                "type": "stdio",
                "args": ["-B", "mcp_server.py"],
            }
        }
    }
    hooks_cfg = {
        "obsidian-memory": {
            "SessionStart": [{"type": "command", "command": f"{py_bin} hooks/session_start.py"}],
            "Stop": [{"type": "command", "command": f"{py_bin} hooks/on_stop.py"}],
        }
    }
    (target_dir / "mcp_config.json").write_text(json.dumps(mcp_cfg, indent=2) + "\n", encoding="utf-8")
    (target_dir / "hooks.json").write_text(json.dumps(hooks_cfg, indent=2) + "\n", encoding="utf-8")

    # Preserve existing user config.json while updating vault_path if requested
    existing_cfg["vault_path"] = str(vault_path)
    cfg_file.write_text(json.dumps(existing_cfg, indent=2) + "\n", encoding="utf-8")
    print(f"[install] Installed Antigravity plugin at {target_dir}")


def install_codex(codex_dir: Path, plugin_dir: Path, py_cmd: str) -> None:
    hooks_file = codex_dir / "hooks.json"
    hooks_data = read_hooks(hooks_file)
    codex_dir.mkdir(parents=True, exist_ok=True)
    sync_dst = codex_dir / "obsidian_sync.py"
    shutil.copy2(CODEX_SYNC_SRC, sync_dst)

    # Idempotently append Mind Palace snippet to ~/.codex/AGENTS.md
    agents_md = codex_dir / "AGENTS.md"
    snippet = CODEX_AGENTS_SNIPPET.read_text(encoding="utf-8").strip()
    current_agents = agents_md.read_text(encoding="utf-8") if agents_md.is_file() else ""
    if "get_memory_map" not in current_agents:
        sep = "\n\n" if current_agents.strip() else ""
        agents_md.write_text(current_agents.rstrip() + sep + snippet + "\n", encoding="utf-8")
        print(f"[install] Updated {agents_md}")

    # Safely merge Stop hook into ~/.codex/hooks.json without clobbering existing hooks
    stop_list = hooks_data["hooks"]["Stop"]
    sync_posix = sync_dst.as_posix()
    py_bin = "python3" if (sys.platform != "win32" and shutil.which("python3")) else "python.exe" if sys.platform == "win32" else "python"
    hook_cmd = f'{py_bin} -B "{sync_posix}"'
    already = any("obsidian_sync.py" in json.dumps(entry) for entry in stop_list)
    if not already:
        stop_list.insert(0, {"hooks": [{"type": "command", "command": hook_cmd, "timeout": 20}]})
        hooks_file.write_text(json.dumps(hooks_data, indent=2) + "\n", encoding="utf-8")
        print(f"[install] Registered Stop hook in {hooks_file}")

    # Register MCP server in ~/.codex/config.toml if absent
    toml_file = codex_dir / "config.toml"
    mcp_script = (plugin_dir / "mcp_server.py").as_posix()
    toml_block = (
        f"\n[mcp_servers.obsidian-memory]\n"
        f'command = "{py_bin}"\n'
        f'args = ["-B", "{mcp_script}"]\n'
    )
    if toml_file.is_file():
        toml_text = toml_file.read_text(encoding="utf-8")
        if "[mcp_servers.obsidian-memory]" not in toml_text:
            toml_file.write_text(toml_text.rstrip() + "\n" + toml_block, encoding="utf-8")
            print(f"[install] Added [mcp_servers.obsidian-memory] to {toml_file}")
    else:
        toml_file.write_text(toml_block.lstrip(), encoding="utf-8")
        print(f"[install] Created {toml_file} with [mcp_servers.obsidian-memory]")


def install_schedule(plugin_dir: Path, apply_schedule: bool = False) -> None:
    distiller_script = plugin_dir / "run_distiller.py"
    py_cmd = default_python_cmd()

    if sys.platform == "win32":
        pyw = shutil.which("pythonw") or py_cmd
        task_name = "AntigravityMindPalaceDistiller"
        cmd = ["schtasks", "/Create", "/F", "/SC", "DAILY", "/ST", "23:00", "/TN", task_name, "/TR", f'"{pyw}" "{distiller_script}"']
        if apply_schedule:
            subprocess.run(cmd, check=True)
            print(f"[schedule] Registered Windows Scheduled Task '{task_name}' at 23:00 daily.")
        else:
            print("[schedule] To register nightly review on Windows, run:")
            print("  " + " ".join(cmd))
    elif sys.platform == "darwin":
        plist_path = Path.home() / "Library" / "LaunchAgents" / "com.obsidian-mind-palace.distiller.plist"
        plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.obsidian-mind-palace.distiller</string>
  <key>ProgramArguments</key>
  <array>
    <string>{py_cmd}</string>
    <string>{distiller_script}</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>23</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>{plugin_dir / 'distiller.log'}</string>
  <key>StandardErrorPath</key><string>{plugin_dir / 'distiller.log'}</string>
</dict>
</plist>
"""
        if apply_schedule:
            plist_path.parent.mkdir(parents=True, exist_ok=True)
            plist_path.write_text(plist, encoding="utf-8")
            subprocess.run(["launchctl", "load", "-w", str(plist_path)], check=False)
            print(f"[schedule] Installed macOS LaunchAgent at {plist_path}")
        else:
            print(f"[schedule] Re-run with --apply-schedule to write LaunchAgent {plist_path}")
    else:
        cron_line = f'0 23 * * * "{py_cmd}" "{distiller_script}" >> "{plugin_dir / "distiller.log"}" 2>&1'
        print("[schedule] Add this line to `crontab -e` for nightly 23:00 local review:")
        print("  " + cron_line)


def run_doctor(plugin_dir: Path, vault_path: Path) -> int:
    print("=== Obsidian Mind Palace Doctor ===")
    ok = True
    print(f"1. Python runtime: {sys.version.split()[0]} ({sys.executable})")
    if sys.version_info < (3, 10):
        print("   [FAIL] Python 3.10+ is required.")
        ok = False

    try:
        con = sqlite3.connect(":memory:")
        con.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        con.close()
        print("2. SQLite FTS5: available")
    except sqlite3.Error as exc:
        print(f"   [FAIL] SQLite FTS5 unavailable: {exc}")
        ok = False

    print(f"3. Vault path: {vault_path} ({'exists' if vault_path.is_dir() else 'will be created on init'})")

    sys.path.insert(0, str(plugin_dir if (plugin_dir / "core").is_dir() else REPO_ROOT))
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
        import tokenizers  # noqa: F401
        from core.hybrid import resolve_model_dir
        mdir = resolve_model_dir()
        has_onnx = (mdir / "model.onnx").is_file() and (mdir / "tokenizer.json").is_file()
        print(f"4. Hybrid MiniLM embeddings: packages installed | model={'found at ' + str(mdir) if has_onnx else 'MISSING (run scripts/download_model.py)'}")
    except ImportError:
        print("4. Hybrid MiniLM embeddings: optional packages not installed (running in zero-dependency BM25 mode; install with `pip install .[embeddings]`)")

    from core.daemon import is_server_running
    print(f"5. Web dashboard (127.0.0.1:3850): {'online' if is_server_running() else 'stopped (auto-starts on SessionStart)'}")
    return 0 if ok else 1


def main() -> int:
    default_plugin = Path.home() / ".gemini" / "config" / "plugins" / "obsidian-memory"
    default_vault = Path(os.environ.get("OBSIDIAN_MEMORY_VAULT", str(Path.home() / "Documents" / "ObsidianVault" / "AntigravityMemory")))
    default_codex = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))

    parser = argparse.ArgumentParser(description="Install or diagnose Obsidian Mind Palace for Antigravity and Codex.")
    parser.add_argument("--vault", type=Path, default=default_vault, help="Obsidian vault directory.")
    parser.add_argument("--plugin-dir", type=Path, default=default_plugin, help="Antigravity plugin install directory.")
    parser.add_argument("--codex-dir", type=Path, default=default_codex, help="Codex home directory (~/.codex).")
    parser.add_argument("--init-vault", action="store_true", help="Create vault structure and seed starter rooms if empty.")
    parser.add_argument("--antigravity", action="store_true", help="Install plugin into Antigravity plugins directory.")
    parser.add_argument("--codex", action="store_true", help="Configure Codex MCP entry, AGENTS.md snippet, and Stop hook.")
    parser.add_argument("--all", action="store_true", help="Run --init-vault, --antigravity, and --codex.")
    parser.add_argument("--download-model", action="store_true", help="Download and verify the local ONNX MiniLM model.")
    parser.add_argument("--schedule", action="store_true", help="Show nightly local review schedule command.")
    parser.add_argument("--apply-schedule", action="store_true", help="Register the nightly 23:00 task with OS scheduler.")
    parser.add_argument("--doctor", action="store_true", help="Run environment and dependency diagnostics.")
    args = parser.parse_args()

    vault_path = args.vault.expanduser().resolve()
    plugin_dir = args.plugin_dir.expanduser().resolve()
    codex_dir = args.codex_dir.expanduser().resolve()
    py_cmd = default_python_cmd()

    if not any([args.init_vault, args.antigravity, args.codex, args.all, args.download_model, args.schedule, args.apply_schedule, args.doctor]):
        parser.print_help()
        return 0

    # Preflight both destinations before --all changes either of them.
    if args.all:
        read_settings(plugin_dir / "config.json")
        read_hooks(codex_dir / "hooks.json")
    if args.all or args.init_vault:
        init_vault(vault_path)
    if args.all or args.antigravity:
        install_antigravity(plugin_dir, vault_path, py_cmd)
    if args.all or args.codex:
        target_for_codex = plugin_dir if (args.all or args.antigravity or plugin_dir.is_dir()) else REPO_ROOT
        install_codex(codex_dir, target_for_codex, py_cmd)
    if args.download_model:
        from scripts.download_model import download_model
        download_model()
    if args.schedule or args.apply_schedule:
        target_for_sched = plugin_dir if plugin_dir.is_dir() else REPO_ROOT
        install_schedule(target_for_sched, apply_schedule=args.apply_schedule)
    if args.doctor:
        return run_doctor(plugin_dir, vault_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
