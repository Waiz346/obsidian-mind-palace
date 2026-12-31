"""Local MiniLM passage embeddings with reciprocal rank fusion."""
import hashlib
import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Optional

from .config import load_config
from .shared import status

DEFAULT_MODEL_CACHE = Path.home() / ".cache" / "obsidian-memory" / "models" / "all-MiniLM-L6-v2" / "onnx"
CHROMA_MODEL_CACHE = Path.home() / ".cache" / "chroma" / "onnx_models" / "all-MiniLM-L6-v2" / "onnx"


def resolve_model_dir(config: Optional[dict] = None) -> Path:
    cfg = config or load_config()
    candidates = []
    env_dir = os.environ.get("OBSIDIAN_MEMORY_MODEL_DIR", "").strip()
    cfg_dir = str(cfg.get("onnx_model_dir") or "").strip()
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    if cfg_dir:
        candidates.append(Path(cfg_dir).expanduser())
    candidates.append(DEFAULT_MODEL_CACHE)
    candidates.append(CHROMA_MODEL_CACHE)

    for candidate in candidates:
        if (candidate / "model.onnx").is_file() and (candidate / "tokenizer.json").is_file():
            return candidate
        if (candidate / "onnx" / "model.onnx").is_file() and (candidate / "onnx" / "tokenizer.json").is_file():
            return candidate / "onnx"
    return candidates[0]


@lru_cache(maxsize=1)
def model():
    cfg = load_config()
    extra_sp = os.environ.get("OBSIDIAN_MEMORY_SITE_PACKAGES", "").strip() or str(cfg.get("extra_site_packages") or "").strip()
    if extra_sp and extra_sp not in sys.path:
        sys.path.append(str(Path(extra_sp).expanduser()))

    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    root = resolve_model_dir(cfg)
    tok = Tokenizer.from_file(str(root / "tokenizer.json"))
    tok.enable_truncation(max_length=192)
    tok.enable_padding()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    session = ort.InferenceSession(str(root / "model.onnx"), options, providers=["CPUExecutionProvider"])
    return np, tok, session


def encode(texts):
    np, tok, session = model()
    tokens = tok.encode_batch(texts)
    ids = np.array([t.ids for t in tokens], dtype=np.int64)
    mask = np.array([t.attention_mask for t in tokens], dtype=np.int64)
    vectors = session.run(None, dict(input_ids=ids, attention_mask=mask, token_type_ids=np.zeros_like(ids)))[0]
    pooled = (vectors * mask[:, :, None]).sum(1).astype("float32")
    return pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9)


def passages_for(row):
    from .vault_manager import parse_frontmatter
    title, path = row["title"], row["rel_path"]
    content = re.sub(r"(?s)^---.*?\n---", "", row["content"]).strip()
    chunks = [content[i:i+580] for i in range(0, len(content), 480)] or [title]
    passages = [title + " " + c for c in chunks]
    key = title + content
    if row["authority"] in ("distilled", "explicit") and path != "00_Map.md":
        meta, _ = parse_frontmatter(row["content"])
        summary = str(meta.get("summary") or "").strip()
        if summary:
            chunks.append(summary)
            passages.append(Path(path).stem.replace("_", " ") + " " + title + " " + summary)
        for section in re.split(r"(?m)^## ", content):
            if len(section.strip()) > 20:
                chunks.append(section.strip()[:580])
                passages.append(chunks[-1])
        key = "room-v2\0" + "\0".join(passages)
    return hashlib.sha256(key.encode()).hexdigest(), chunks, passages


def dense(index, query, scope):
    np, _, _ = model()
    target = encode([query])[0]
    dim = target.size
    clause, params = index.scope_filter(scope)
    with index.get_connection() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS mini_vectors("
            "path TEXT PRIMARY KEY, digest TEXT, vectors BLOB, note_updated_at TEXT)"
        )
        vcols = {r["name"] for r in db.execute("PRAGMA table_info(mini_vectors)").fetchall()}
        if "note_updated_at" not in vcols:
            db.execute("ALTER TABLE mini_vectors ADD COLUMN note_updated_at TEXT")

        scan_rows = db.execute(f"""
            SELECT n.rel_path, n.updated_at, v.note_updated_at, v.digest, v.vectors
            FROM notes n LEFT JOIN mini_vectors v ON v.path = n.rel_path
            WHERE {clause}
        """, params).fetchall()

        fresh_hits = []
        stale_map = {}
        for r in scan_rows:
            blob = r["vectors"]
            if (
                blob
                and r["note_updated_at"]
                and r["note_updated_at"] == r["updated_at"]
                and len(blob) % (dim * 4) == 0
            ):
                vectors = np.frombuffer(blob, dtype=np.float32).reshape(-1, dim)
                scores = vectors @ target
                best = int(scores.argmax())
                if scores[best] >= 0.32:
                    fresh_hits.append((float(scores[best]), r["rel_path"], best))
            else:
                stale_map[r["rel_path"]] = (r["digest"], blob, r["updated_at"])

        results = []
        pending_upserts = []
        pending_stamps = []

        if stale_map:
            stale_paths = list(stale_map.keys())
            for i in range(0, len(stale_paths), 200):
                batch = stale_paths[i : i + 200]
                ph = ",".join("?" for _ in batch)
                full_rows = db.execute(f"""
                    SELECT rel_path, title, content, topics, tags, authority, folder, updated_at
                    FROM notes WHERE rel_path IN ({ph})
                """, batch).fetchall()
                for row in full_rows:
                    path = row["rel_path"]
                    old_digest, blob, _ = stale_map[path]
                    digest, chunks, passages = passages_for(row)
                    if digest == old_digest and blob and len(blob) == len(chunks) * dim * 4:
                        vectors = np.frombuffer(blob, dtype=np.float32).reshape(-1, dim)
                        pending_stamps.append((row["updated_at"], path))
                    else:
                        vectors = np.vstack([encode(passages[j : j + 12]) for j in range(0, len(passages), 12)])
                        pending_upserts.append((path, digest, vectors.tobytes(), row["updated_at"]))
                    scores = vectors @ target
                    best = int(scores.argmax())
                    if scores[best] >= 0.32:
                        item = {k: row[k] for k in ("title", "authority", "folder", "rel_path")}
                        item.update(
                            snippet=chunks[best][:450],
                            topics=(row["topics"] or "").split(),
                            tags=(row["tags"] or "").split(),
                        )
                        results.append((float(scores[best]), item))

        if fresh_hits:
            hit_paths = [p for _, p, _ in fresh_hits]
            hydrated = {}
            for i in range(0, len(hit_paths), 200):
                batch = hit_paths[i : i + 200]
                ph = ",".join("?" for _ in batch)
                for row in db.execute(f"""
                    SELECT rel_path, title, content, topics, tags, authority, folder
                    FROM notes WHERE rel_path IN ({ph})
                """, batch).fetchall():
                    hydrated[row["rel_path"]] = row
            for score, path, best in fresh_hits:
                row = hydrated.get(path)
                if not row:
                    continue
                _, chunks, _ = passages_for(row)
                idx_best = min(best, len(chunks) - 1)
                item = {k: row[k] for k in ("title", "authority", "folder", "rel_path")}
                item.update(
                    snippet=chunks[idx_best][:450],
                    topics=(row["topics"] or "").split(),
                    tags=(row["tags"] or "").split(),
                )
                results.append((score, item))

        if pending_upserts:
            db.executemany(
                "INSERT OR REPLACE INTO mini_vectors(path, digest, vectors, note_updated_at) VALUES(?,?,?,?)",
                pending_upserts,
            )
        if pending_stamps:
            db.executemany("UPDATE mini_vectors SET note_updated_at=? WHERE path=?", pending_stamps)

    return [item for _, item in sorted(results, key=lambda pair: -pair[0])]


def hybrid(index, query, limit, scope, *, backend_counts=None):
    if not query.strip() or limit < 1:
        return []
    lexical = index.lexical(query, max(20, limit), scope)
    partial = []
    if not lexical and scope != "logs":
        partial = index.lexical(query, 4, "rooms" if scope == "all" else scope, relaxed=True)
    try:
        semantic = dense(index, query, scope)
        status(index, "vectors", "MiniLM online")
    except Exception as exc:
        status(index, "vectors", "BM25 fallback: " + type(exc).__name__)
        if backend_counts is not None:
            backend_counts["bm25_fallback"] += 1
        return (lexical or partial)[:limit]
    if backend_counts is not None:
        backend_counts["minilm"] += 1
    scores, items = {}, {}
    for weight, ranked in [(1.2, lexical), (1, semantic), (0.35, partial)]:
        for rank, item in enumerate(ranked):
            path = item["rel_path"]
            items.setdefault(path, item)
            scores[path] = scores.get(path, 0) + weight / (10 + rank)
    matched = {row["rel_path"] for row in lexical + semantic}

    def ranking(path):
        authority = {"explicit": 2, "distilled": 1}.get(items[path]["authority"], 0)
        return path in matched, authority, scores[path]

    return [items[k] for k in sorted(scores, key=ranking, reverse=True)[:limit]]
