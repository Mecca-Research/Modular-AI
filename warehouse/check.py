"""Offline checks of archive identities, corpus inventory and deployable data."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "warehouse"
STUDIES = "BCIR Model Training/Unicode Language Processing"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def require(test, path):
    if not test:
        raise ValueError(f"warehouse identity mismatch: {path}")


def check_moves():
    # Directory identities include every descendant, file mode and filename.
    moves = json.loads((DATA / "relocation.json").read_bytes())
    total = 0
    for old, row in moves["roots"].items():
        path = row["to"].rstrip("/")
        require(not git("ls-tree", "HEAD", "--", old.rstrip("/")), old)
        require(git("rev-parse", "HEAD:" + path).decode().strip() == row["oid"], path)
        total += row["files"]
    print(f"Unchanged archived objects: {total}")


def check_import():
    # Audit what crossed the repository boundary, even after the live
    # verification scripts evolve. Reading tree identities needs no blobs.
    imported = "294bdc305271679f75a09bd97d31edf1c0bceb35"
    entries = {}
    for item in git("ls-tree", "-r", "-z", imported, "--", "coding").split(b"\0"):
        if item:
            meta, name = item.decode().split("\t", 1)
            entries[name.removeprefix("coding/")] = meta.split()[-1]
    inventory = json.loads((DATA / "import.json").read_bytes())
    files = [
        k for k, (location, _) in inventory["files"].items() if location == "warehouse"
    ]
    for path in files:
        src = ROOT / "coding" / path
        require(src.is_file() and not src.is_symlink(), path)
        require(inventory["files"][path][1] == entries.get(path), path)
    print(f"BCIR corpus imported: {len(files)} files")


def model_path(name):
    name = name.removeprefix("model/")
    if name == "reader.json":
        return f"{STUDIES}/bcir-offline-rag-slm67/{name}"
    base = f"{STUDIES}/bcir-uc9-hangul"
    if name.startswith("Hang/"):
        return f"{base}/prealign/{name}"
    return f"{base}/results/hangul-storage-v1/transfer/{name}"


def check_packs():
    root = DATA / "v1"
    packs = json.loads((root / "index.json").read_bytes())["packs"]
    require({p.stem for p in root.glob("*.zip")} == set(packs), "bundle inventory")
    seen = set()
    for key, row in packs.items():
        path = root / (key + ".zip")
        require(path.stat().st_size == row["download"], path)
        require(hashlib.sha256(path.read_bytes()).hexdigest() == row["sha256"], path)
        with ZipFile(path) as archive:
            require(len(archive.namelist()) == row["files"], key)
            require(
                sum(i.file_size for i in archive.infolist()) == row["installed"], key
            )
            for name in archive.namelist():
                require(name not in seen, name)
                seen.add(name)
                raw = archive.read(name)
                if name.startswith("sources/"):
                    src = (
                        ROOT / "coding/formats/unicode" / name.removeprefix("sources/")
                    )
                    require(src.read_bytes() == raw, name)
                elif name.startswith("model/"):
                    oid = hashlib.sha1(
                        f"blob {len(raw)}\0".encode() + raw, usedforsecurity=False
                    ).hexdigest()
                    require(
                        git("rev-parse", "HEAD:" + model_path(name)).decode().strip()
                        == oid,
                        name,
                    )
                else:
                    require(name.startswith("catalog/"), name)
    print(f"Verified {len(packs)} archives, {len(seen)} files")


if __name__ == "__main__":
    check_moves()
    if "--migration" in sys.argv:
        check_import()
    check_packs()
