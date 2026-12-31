import os
import sys
import json
import urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from typing import Dict, Any

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.config import load_config, save_config
from core.vault_manager import (
    VaultManager,
    PALACE_WINGS,
    MAP_FILENAME,
    parse_frontmatter,
    infer_authority,
    scrub_secrets,
)
from core.indexer import MemoryIndexer
from core.daemon import get_current_process_memory_mb

STATIC_DIR = PROJECT_ROOT / "web" / "static"

class MemoryAPIHandler(BaseHTTPRequestHandler):
    def validate_request_security(self) -> bool:
        config = load_config()
        port = config.get("web_port", 3850)
        allowed_hosts = {f"localhost:{port}", f"127.0.0.1:{port}", "localhost", "127.0.0.1"}

        host = self.headers.get("Host", "").strip()
        if host and host not in allowed_hosts:
            self.send_error(403, "Forbidden: Invalid Host header (DNS rebinding protection)")
            return False

        origin = self.headers.get("Origin", "").strip()
        if origin:
            allowed_origins = {f"http://localhost:{port}", f"http://127.0.0.1:{port}"}
            if origin not in allowed_origins:
                self.send_error(403, "Forbidden: Cross-origin access denied")
                return False

        return True

    def end_headers(self):
        config = load_config()
        port = config.get("web_port", 3850)
        origin = self.headers.get("Origin", "").strip()
        if origin in {f"http://localhost:{port}", f"http://127.0.0.1:{port}"}:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")

        # Strict air-gapped security headers (no external CDN or font requests)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'; img-src 'self' data:;")
        super().end_headers()

    def do_OPTIONS(self):
        if not self.validate_request_security():
            return
        self.send_response(200)
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def send_json(self, data: Any, status: int = 200):
        body = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, message: str, status: int = 400):
        self.send_json({"error": message, "success": False}, status=status)

    def read_post_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", 0))
        if length > 0:
            raw = self.rfile.read(length).decode("utf-8")
            try:
                return json.loads(raw)
            except Exception:
                return {}
        return {}

    def do_GET(self):
        if not self.validate_request_security():
            return
        parsed_url = urllib.parse.urlparse(self.path)
        path = parsed_url.path
        query = urllib.parse.parse_qs(parsed_url.query)

        config = load_config()
        vault_mgr = VaultManager(config["vault_path"])
        indexer = MemoryIndexer()

        # API Routes
        if path == "/api/status":
            stats = vault_mgr.get_stats()
            mem_mb = get_current_process_memory_mb()
            db_kb = round(Path(indexer.db_path).stat().st_size / 1024, 1) if Path(indexer.db_path).exists() else 0.0

            from core.compressor import MemoryCompressor
            compressor = MemoryCompressor(vault_mgr, indexer, config)
            should_comp, comp_reason, eligible = compressor.should_compress()

            from core.distiller import MemoryDistiller
            from core.session_review import analyze, counts
            review_items = analyze(indexer, MemoryDistiller(indexer.db_path), vault_mgr, config)
            review_counts = counts(review_items)

            return self.send_json({
                "status": "online",
                "vault_stats": stats,
                "db_size_kb": db_kb,
                "ram_usage_mb": mem_mb,
                "config": config,
                "review": {
                    "pending": len(review_items),
                    "counts": review_counts,
                },
                "compression": {
                    "enabled": config.get("compression_enabled", True),
                    "threshold_notes": config.get("compression_threshold_notes", 25),
                    "older_than_days": config.get("compression_older_than_days", 14),
                    "compressed_count": stats.get("compressed_conversations", 0),
                    "active_count": stats.get("active_conversations", 0),
                    "eligible_count": len(eligible),
                    "status_message": comp_reason
                }
            })

        elif path == "/api/notes":
            include_raw = query.get("include_raw", ["0"])[0] == "1"
            notes = vault_mgr.list_notes(include_internal=False)
            if not include_raw:
                notes = [
                    n for n in notes
                    if n["folder"] not in ("90_Logs/Turns", "90_Logs/WebChats", "90_Logs/Cloud", "Palace")
                ]
            return self.send_json({"notes": notes, "total": len(notes)})

        elif path == "/api/review":
            include_ctx = query.get("include_context", ["1"])[0] != "0"
            limit = max(1, min(50, int(query.get("limit", [25])[0])))
            from core.distiller import MemoryDistiller
            from core.session_review import analyze, counts, format_review
            from core.shared import report
            items = analyze(indexer, MemoryDistiller(indexer.db_path), vault_mgr, config)
            return self.send_json({
                "pending": len(items),
                "counts": counts(items),
                "items": items[:limit],
                "markdown": format_review(items, include_context=include_ctx, limit=limit),
                "health": json.loads(report(indexer)),
            })

        elif path.startswith("/api/note/"):
            rel_path = urllib.parse.unquote(path[len("/api/note/"):])
            content = vault_mgr.read_note(rel_path)
            if content is not None:
                return self.send_json({"rel_path": rel_path, "content": content})
            return self.send_error_json("Note not found", 404)

        elif path == "/api/distill/pending":
            limit = int(query.get("limit", [10])[0])
            from core.distiller import MemoryDistiller
            distiller = MemoryDistiller()
            brief = distiller.build_distillation_brief(vault_mgr, limit=limit)
            return self.send_json(brief)

        elif path == "/api/search":
            q = query.get("q", [""])[0]
            limit = int(query.get("limit", [10])[0])
            scope = query.get("scope", ["all"])[0]
            results = indexer.search(q, limit=limit, scope=scope)
            return self.send_json({"query": q, "scope": scope, "results": results, "count": len(results)})

        elif path == "/api/graph":
            nodes = []
            links = []
            node_map = {}

            # Focus graph on Mind Palace map, canonical rooms, project histories, digests, and sessions
            all_notes = vault_mgr.list_notes(include_internal=False)
            notes = [
                n for n in all_notes
                if n["folder"] not in ("90_Logs/Turns", "90_Logs/WebChats", "90_Logs/Cloud", "Palace")
            ]
            for n in notes:
                nid = n["rel_path"]
                folder = n["folder"]
                if nid == MAP_FILENAME or folder == "Root":
                    ntype = "dashboard"
                    size = 20
                elif folder == "01_Explicit_Rules":
                    ntype = "preference"
                    size = 16
                elif folder in PALACE_WINGS:
                    ntype = "topic"
                    size = 16
                elif folder == "02_Projects/History":
                    ntype = "history"
                    size = 13
                elif folder == "90_Logs/Archives":
                    ntype = "archive"
                    size = 13
                elif folder == "90_Logs/Sessions":
                    ntype = "codex" if n.get("agent") == "codex" else "antigravity"
                    size = 10
                else:
                    ntype = "archive"
                    size = 10

                nodes.append({
                    "id": nid,
                    "label": n["title"],
                    "type": ntype,
                    "folder": folder,
                    "authority": n.get("authority", "log"),
                    "agent": n.get("agent", "shared"),
                    "size": size
                })
                node_map[nid] = True

            import re
            wikilink_pattern = re.compile(r'\[\[(.*?)\]\]')
            seen_edges = set()
            for n in notes:
                src_id = n["rel_path"]
                cnt = vault_mgr.read_note(src_id) or ""
                matches = wikilink_pattern.findall(cnt)
                for m in matches:
                    target_part = m.split("|")[0].split("#")[0].strip().replace("\\", "/")
                    if not target_part or target_part.startswith("90_Logs/Turns/"):
                        continue
                    if not target_part.endswith(".md"):
                        target_part += ".md"

                    resolved = None
                    if target_part in node_map:
                        resolved = target_part
                    else:
                        for candidate in node_map:
                            if candidate.endswith("/" + target_part) or candidate == target_part:
                                resolved = candidate
                                break
                    if resolved and resolved != src_id and (src_id, resolved) not in seen_edges:
                        seen_edges.add((src_id, resolved))
                        links.append({"source": src_id, "target": resolved})

            return self.send_json({"nodes": nodes, "links": links})

        # Static files serving
        self.serve_static(path)

    def do_POST(self):
        if not self.validate_request_security():
            return
        parsed_url = urllib.parse.urlparse(self.path)
        path = parsed_url.path
        body = self.read_post_body()

        config = load_config()
        vault_mgr = VaultManager(config["vault_path"])
        indexer = MemoryIndexer()

        if path == "/api/sync":
            res = indexer.sync_all(vault_mgr, config.get("antigravity_dir", ""), config.get("codex_dir", ""))
            return self.send_json({"success": True, "result": res})

        elif path == "/api/note":
            rel_path = body.get("rel_path")
            content = body.get("content")
            if not rel_path or content is None:
                return self.send_error_json("Missing rel_path or content")

            clean_rel = str(rel_path).lstrip("/\\").replace("\\", "/")
            if scrub_secrets(clean_rel) != clean_rel:
                return self.send_error_json("Use a filename without credentials.")
            target = (vault_mgr.vault_path / clean_rel).resolve()
            try:
                target.relative_to(vault_mgr.vault_path.resolve())
            except (ValueError, RuntimeError):
                return self.send_error_json("Access denied: Path outside vault", 403)

            safe_content = scrub_secrets(content)
            target.parent.mkdir(parents=True, exist_ok=True)
            from core.shared import atomic
            atomic(target, safe_content)

            meta, _ = parse_frontmatter(safe_content)
            parts = Path(clean_rel).parts
            folder = "Root" if len(parts) == 1 else (f"{parts[0]}/{parts[1]}" if len(parts) >= 3 else parts[0])
            tags = meta.get("tags") or [infer_authority(clean_rel), folder.lower()]
            if isinstance(tags, str):
                tags = [tags]
            topics = meta.get("topics") or [target.stem]
            if isinstance(topics, str):
                topics = [topics]

            indexer.index_note(
                rel_path=clean_rel,
                title=str(meta.get("title") or target.stem),
                folder=folder,
                tags=tags,
                topics=topics,
                content=safe_content,
                authority=infer_authority(clean_rel),
            )
            if folder in PALACE_WINGS:
                vault_mgr.update_map()
                map_text = vault_mgr.read_note(MAP_FILENAME)
                if map_text:
                    indexer.index_note(
                        rel_path=MAP_FILENAME,
                        title="Agent Mind Palace Map",
                        folder="Root",
                        tags=["moc", "mind-palace"],
                        topics=["map"],
                        content=map_text,
                        authority="distilled",
                    )
            return self.send_json({"success": True, "rel_path": clean_rel})

        elif path == "/api/config":
            # Sanitize configuration parameters
            safe_conf = {}
            if "web_port" in body and isinstance(body["web_port"], int) and 1024 <= body["web_port"] <= 65535:
                safe_conf["web_port"] = body["web_port"]
            if "vault_path" in body and isinstance(body["vault_path"], str):
                vp = Path(body["vault_path"]).expanduser().resolve()
                # Disallow system directories
                if len(vp.parts) > 1 and not str(vp).lower().startswith(r"c:\windows"):
                    safe_conf["vault_path"] = str(vp)
            if "auto_sync_on_prompt" in body:
                safe_conf["auto_sync_on_prompt"] = bool(body["auto_sync_on_prompt"])
            if "compression_enabled" in body:
                safe_conf["compression_enabled"] = bool(body["compression_enabled"])
            if "compression_threshold_notes" in body and isinstance(body["compression_threshold_notes"], int):
                safe_conf["compression_threshold_notes"] = max(5, body["compression_threshold_notes"])
            if "compression_older_than_days" in body and isinstance(body["compression_older_than_days"], int):
                safe_conf["compression_older_than_days"] = max(1, body["compression_older_than_days"])
            saved = save_config(safe_conf)
            return self.send_json({"success": True, "config": saved})

        elif path == "/api/compress":
            force = body.get("force", False)
            from core.compressor import MemoryCompressor
            compressor = MemoryCompressor(vault_mgr, indexer, config)
            res = compressor.run_compression(force=force)
            return self.send_json({"success": True, "result": res})

        return self.send_error_json("Endpoint not found", 404)

    def serve_static(self, path: str):
        if path == "/" or path == "":
            path = "/index.html"
        clean_path = path.lstrip("/").replace("\\", "/")
        file_path = (STATIC_DIR / clean_path).resolve()

        # Path traversal boundary check for static files
        try:
            file_path.relative_to(STATIC_DIR.resolve())
        except (ValueError, RuntimeError):
            self.send_error(403, "Forbidden")
            return

        if file_path.exists() and file_path.is_file():
            # Determine content type
            ext = file_path.suffix.lower()
            mime_types = {
                ".html": "text/html; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
                ".json": "application/json; charset=utf-8",
                ".svg": "image/svg+xml",
                ".png": "image/png",
                ".ico": "image/x-icon"
            }
            ctype = mime_types.get(ext, "application/octet-stream")
            content = file_path.read_bytes()

            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(content)
        else:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not Found")

    def log_message(self, format, *args):
        # Quiet logger to keep terminal and background logs clean
        pass

def background_sync_worker():
    import time
    while True:
        try:
            config = load_config()
            interval = config.get("background_sync_interval_sec", 60)
            time.sleep(max(15, interval))

            if config.get("auto_sync_on_prompt", True):
                vault_mgr = VaultManager(config["vault_path"])
                indexer = MemoryIndexer()
                indexer.sync_all(vault_mgr, config.get("antigravity_dir", ""), config.get("codex_dir", ""))

                if config.get("compression_enabled", True):
                    from core.compressor import MemoryCompressor
                    compressor = MemoryCompressor(vault_mgr, indexer, config)
                    compressor.auto_compress_if_needed()
        except Exception:
            time.sleep(20)

def run_server():
    import threading
    config = load_config()
    host = config.get("web_host", "127.0.0.1")
    port = config.get("web_port", 3850)
    server_address = (host, port)
    
    # Start background auto-sync worker thread
    bg_thread = threading.Thread(target=background_sync_worker, daemon=True, name="MemoryBackgroundWorker")
    bg_thread.start()

    print(f"[obsidian-memory] Starting low-memory web server on http://{host}:{port}")
    httpd = ThreadingHTTPServer(server_address, MemoryAPIHandler)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[obsidian-memory] Stopping server...")
    finally:
        httpd.server_close()

if __name__ == "__main__":
    run_server()
