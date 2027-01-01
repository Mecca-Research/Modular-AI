"""Publish independent, data-only BCIR bundles from a sparse warehouse checkout."""

import argparse
import hashlib
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "coding/formats/unicode"
STUDIES = ROOT / "BCIR Model Training/Unicode Language Processing"


def bundle(dest, name, members):
    path = dest / (name + ".zip")
    with zipfile.ZipFile(path, "x") as out:
        for target, src in sorted(members.items()):
            if src.is_symlink() or not src.is_file():
                raise ValueError(f"missing input {src}")
            info = zipfile.ZipInfo(target)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            out.writestr(info, src.read_bytes(), zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(path) as archive:
        return {
            "files": len(members),
            "installed": sum(i.file_size for i in archive.infolist()),
            "download": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bcir", type=Path, required=True)
    p.add_argument("--studies", type=Path, default=STUDIES)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    tools = args.bcir.resolve() / "database/tools"
    sys.path[:0] = [str(tools / "unicode"), str(tools), str(args.bcir.resolve())]
    os.environ["BCIR_UNICODE_ROOT"] = str(SOURCES)
    import fetch
    import generation
    from bcir.hosted.training.unicode_profiles import HANGUL

    args.out.mkdir(parents=True)
    packs = {}
    for name, directory in sorted(fetch.ROOTS.items()):
        raw, _ = fetch.verified(profile=name)
        if raw != (tools.parent / f"pins/{name}.json").read_bytes():
            raise ValueError(f"pin drift {name}")
        files = {
            f"sources/{path.relative_to(SOURCES).as_posix()}": path
            for path in directory.rglob("*")
            if path.is_file()
        }
        packs[name] = bundle(args.out, name, files)
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "catalog"
        shot = generation.publish(db, profile=HANGUL.profile)
        if shot.digest != HANGUL.generation:
            raise ValueError("unrecognized catalog")
        files = {
            path.relative_to(tmp).as_posix(): path
            for path in db.rglob("*")
            if path.is_file()
        }
        packs["catalog"] = bundle(args.out, "catalog", files)
    study = args.studies / "bcir-uc9-hangul"
    results = study / "results" / HANGUL.profile / "transfer"
    model = {"model/reader.json": args.studies / "bcir-offline-rag-slm67/reader.json"}
    for name in ("features.safetensors", "scalar.json", "categories.q8.json"):
        model["model/" + name] = results / name
    comparison = {}
    for path in sorted((study / "prealign/Hang").iterdir()):
        if path.suffix not in {".json", ".safetensors"}:
            continue
        selected = path.name == "targets.json" or path.stem == "101-true-direct"
        (model if selected else comparison)["model/Hang/" + path.name] = path
    if len(model) != 7 or len(comparison) != 16:
        raise ValueError("expected nine fits and their ledgers")
    packs["model"] = bundle(args.out, "model", model)
    packs["comparisons"] = bundle(args.out, "comparisons", comparison)
    index = {
        "schema": 1,
        "unicode": fetch.VERSION,
        "profile": HANGUL.profile,
        "generation": shot.digest,
        "packs": packs,
    }
    (args.out / "index.json").write_text(
        json.dumps(index, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


if __name__ == "__main__":
    main()
