"""Verify the complete offline evidence inventory, including original capture bytes."""

import hashlib
import json
from pathlib import Path


def inventory(root):
    return {
        path.relative_to(root).as_posix(): {
            "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        for path in sorted(root.rglob("*"))
        if path.is_file() and path != root / "manifest.json" and "__pycache__" not in path.parts
    }


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    manifest = json.loads((here / "manifest.json").read_bytes())
    actual = inventory(here)
    if actual != manifest["files"] or not actual:
        raise ValueError("missing, unexpected or modified files")
    print(f"Verified all {len(actual)} evidence files")
