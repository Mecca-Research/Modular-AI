"""The Modular AI trainer must see every tracked corpus document."""

import json
import subprocess
import sys
from pathlib import Path

files = {row["path"] for row in json.loads(Path(sys.argv[1]).read_bytes())["files"]}
tracked = subprocess.check_output(
    ["git", "ls-files", "-z", "--", "training", "database", "docs"]
)
documents = {p for p in tracked.decode().split("\0") if p.endswith(".md")}
missing = sorted(documents - files)
if missing or not any(f.startswith("training/llvm/") for f in documents):
    raise SystemExit(f"Empty or incomplete corpus: {missing[:10]}")
print(f"Training covered {len(documents)} documents")
