"""Download and verify the local ONNX all-MiniLM-L6-v2 embedding model."""
import argparse
import hashlib
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ARCHIVE_URL = "https://chroma-onnx-models.s3.amazonaws.com/all-MiniLM-L6-v2/onnx.tar.gz"
EXPECTED_SHA256 = "913d7300ceae3b2dbc2c50d1de4baacab4be7b9380491c27fab7418616a16ec3"
DEFAULT_TARGET = Path.home() / ".cache" / "obsidian-memory" / "models" / "all-MiniLM-L6-v2" / "onnx"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        while chunk := fp.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def safe_extract(tar: tarfile.TarFile, dest: Path) -> None:
    dest_resolved = dest.resolve()
    for member in tar.getmembers():
        member_path = (dest_resolved / member.name).resolve()
        if not member_path.is_relative_to(dest_resolved):
            raise RuntimeError(f"Blocked unsafe tar member path: {member.name}")
        if member.issym() or member.islnk():
            raise RuntimeError(f"Blocked symbolic/hard link in model archive: {member.name}")
    tar.extractall(dest_resolved)


def download_model(target_dir: Path = DEFAULT_TARGET, force: bool = False) -> Path:
    model_file = target_dir / "model.onnx"
    tok_file = target_dir / "tokenizer.json"
    if model_file.is_file() and tok_file.is_file() and not force:
        print(f"[download_model] Model already present at {target_dir}")
        return target_dir

    print(f"[download_model] Downloading all-MiniLM-L6-v2 ONNX archive (~79 MB)...")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        archive_path = tmp_root / "onnx.tar.gz"
        urllib.request.urlretrieve(ARCHIVE_URL, archive_path)
        digest = sha256_file(archive_path)
        if digest.lower() != EXPECTED_SHA256.lower():
            raise RuntimeError(f"SHA-256 mismatch: expected {EXPECTED_SHA256}, got {digest}")

        extract_dir = tmp_root / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive_path, "r:gz") as tar:
            safe_extract(tar, extract_dir)

        src_onnx = extract_dir / "onnx" if (extract_dir / "onnx" / "model.onnx").is_file() else extract_dir
        if not (src_onnx / "model.onnx").is_file() or not (src_onnx / "tokenizer.json").is_file():
            raise RuntimeError("Archive extracted cleanly, but model.onnx or tokenizer.json was missing.")

        target_dir.mkdir(parents=True, exist_ok=True)
        for item in src_onnx.iterdir():
            if item.is_file():
                shutil.copy2(item, target_dir / item.name)

    print(f"[download_model] Verified and installed ONNX model at {target_dir}")
    return target_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Download and verify ONNX all-MiniLM-L6-v2 for hybrid search.")
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET, help="Target directory for model.onnx and tokenizer.json.")
    parser.add_argument("--force", action="store_true", help="Re-download even if files already exist.")
    args = parser.parse_args()
    path = download_model(args.target.expanduser(), force=args.force)

    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import os
        os.environ["OBSIDIAN_MEMORY_MODEL_DIR"] = str(path)
        from core.hybrid import encode
        vec = encode(["Obsidian Mind Palace local embedding smoke check"])
        print(f"[download_model] Embedding smoke test passed (dim={vec.shape[1]}).")
    except ImportError:
        print("[download_model] Optional Python packages not installed yet. Run: pip install '.[embeddings]'")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
