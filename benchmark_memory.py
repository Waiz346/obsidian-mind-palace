"""Reproducible 14-query retrieval benchmark (synthetic fixture + optional user-vault mode)."""
import argparse
import json
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

from core.config import load_config
from core.indexer import MemoryIndexer
from core.shared import status
from core.vault_manager import VaultManager, parse_frontmatter

SYNTHETIC_ROOMS = {
    "document_rag_service": (
        "Document RAG Search Service",
        "FastAPI retrieval-augmented generation service combining ChromaDB vectors and BM25 with inline academic citations.",
        "## Architecture\n- Hybrid ChromaDB dense vectors + BM25 Reciprocal Rank Fusion over PDF and ArXiv papers.\n- Verified 0.89 MRR@5 with inline source citations.",
    ),
    "biosignal_fatigue_detector": (
        "Biosignal Fatigue & Drowsiness Classifier",
        "Wearable EEG and passive-BCI pipeline classifying alert, distracted, and drowsy operator states.",
        "## Methods\n- Butterworth bandpass filtering and covariance tangent-space features on 128 Hz EEG channels.\n- Nested leave-one-subject-out validation for drowsiness detection.",
    ),
    "particle_track_vision": (
        "Subatomic Particle Track Vision Pipeline",
        "OpenCV + Gaussian Mixture Model clustering for ionization trails and detector noise filtering.",
        "## Deliverables\n- CLAHE contrast normalization, contour extraction, and unsupervised GMM classification of subatomic particle tracks in chamber images.",
    ),
    "supply_chain_sql_bi": (
        "Supply Chain & Inventory SQL Analytics",
        "Warehouse SQL analytics covering 3-year demand trends, stockout risk, and supplier defect liability.",
        "## Queries\n- Executive SQL dashboards tracking inventory turnover, safety-stock shortages, and vendor defect rates.",
    ),
    "obsidian_memory": (
        "Obsidian Mind Palace Shared Memory",
        "Local-only shared conversation history and Mind Palace vault for Antigravity and Codex assistants.",
        "## Architecture\n- Two-level Obsidian vault with explicit rules, distilled project rooms, turn-cited histories, and hybrid MiniLM + BM25 search across multiple coding assistants.",
    ),
    "cloud_k8s_architecture": (
        "Cloud Infrastructure & AWS Presentation",
        "18-slide AWS multi-AZ reference architecture presentation deck with Terraform and Kubernetes speaker notes.",
        "## Overview\n- Two-availability-zone AWS VPC, ALB, ECS/EKS, and RDS failover architecture slide deck.",
    ),
    "engineering_eval_harness": (
        "Engineering Benchmark Evaluation Harness",
        "Dockerized verification harness and rule-based physical constraint checker for multi-discipline engineering tasks.",
        "## Verification\n- Deterministic geometry, clash, and schedule ledger checks running inside isolated evaluation containers.",
    ),
}

SYNTHETIC_CASES: List[Tuple[str, str]] = [
    ("EEG", "biosignal_fatigue_detector"),
    ("detecting drowsiness from brain signals", "biosignal_fatigue_detector"),
    ("particle tracks", "particle_track_vision"),
    ("classifying subatomic trails in images", "particle_track_vision"),
    ("ChromaDB", "document_rag_service"),
    ("searching academic documents with citations", "document_rag_service"),
    ("stockout", "supply_chain_sql_bi"),
    ("supplier quality and inventory shortages", "supply_chain_sql_bi"),
    ("Mind Palace", "obsidian_memory"),
    ("shared conversation history for multiple assistants", "obsidian_memory"),
    ("Kubernetes", "cloud_k8s_architecture"),
    ("AWS presentation slides", "cloud_k8s_architecture"),
    ("evaluation harness", "engineering_eval_harness"),
    ("dockerized physical constraint checker", "engineering_eval_harness"),
]


def _score_cases(index: MemoryIndexer, cases: List[Tuple[str, str]]) -> dict:
    metrics = {}
    backend_counts = {"minilm": 0, "bm25_fallback": 0}
    for name, search_fn in [("bm25", index.lexical), ("hybrid", index.search)]:
        ranks = []
        options = {"backend_counts": backend_counts} if name == "hybrid" else {}
        for query, target in cases:
            paths = [r["rel_path"] for r in search_fn(query, 5, "projects", **options)]
            expected = f"02_Projects/{target}.md"
            ranks.append(paths.index(expected) + 1 if expected in paths else 0)
        total = max(1, len(cases))
        metrics[name] = dict(
            cases=len(cases),
            recall5=round(sum(bool(r) for r in ranks) / total, 4),
            mrr5=round(sum(1 / r for r in ranks if r) / total, 4),
            misses=[q for (q, _), r in zip(cases, ranks) if not r],
        )
    metrics["hybrid"]["backend_queries"] = backend_counts
    return metrics


def _vault_cases(vault: VaultManager) -> List[Tuple[str, str]]:
    cases: List[Tuple[str, str]] = []
    proj_dir = vault.vault_path / "02_Projects"
    if not proj_dir.is_dir():
        return cases
    for f in sorted(proj_dir.glob("*.md")):
        raw = f.read_text(encoding="utf-8", errors="replace")
        meta, _ = parse_frontmatter(raw)
        queries = meta.get("benchmark_queries") or []
        if isinstance(queries, str):
            queries = [q.strip() for q in queries.split(",") if q.strip()]
        for q in queries:
            if str(q).strip():
                cases.append((str(q).strip(), f.stem))
    return cases


def run_synthetic() -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = VaultManager(str(root / "vault"))
        idx = MemoryIndexer(str(root / "bench.db"))
        for slug, (title, summary, body) in SYNTHETIC_ROOMS.items():
            rel = f"02_Projects/{slug}.md"
            vault.upsert_room_note(rel_path=rel, title=title, summary=summary, content=f"# {title}\n\n{body}\n")
        idx.reindex_vault(vault)
        res = _score_cases(idx, SYNTHETIC_CASES)
        res["mode"] = "synthetic-14"
        return res


def run(index: Optional[MemoryIndexer] = None, vault: Optional[VaultManager] = None) -> dict:
    if index is not None:
        cfg = load_config()
        vm = vault or VaultManager(cfg["vault_path"])
        custom = _vault_cases(vm)
        if custom:
            metrics = _score_cases(index, custom)
            metrics["mode"] = "vault-frontmatter"
        else:
            metrics = run_synthetic()
        status(index, "benchmark", json.dumps(metrics))
        return metrics
    return run_synthetic()


def main():
    parser = argparse.ArgumentParser(description="Run Mind Palace BM25 vs Hybrid retrieval benchmark.")
    parser.add_argument("--synthetic", action="store_true", help="Force the 14-query synthetic benchmark.")
    args = parser.parse_args()
    out = run_synthetic() if args.synthetic else run(MemoryIndexer())
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
