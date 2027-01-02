"""Install the locked Intel CPU components without changing the system packages."""

import argparse
import hashlib
from importlib.metadata import distributions
import json
from pathlib import Path
import subprocess
import sys


OV = {"openvino": "2026.5.1", "openvino-telemetry": "2026.5.1", "packaging": "26.4"}
BASE = "https://apt.repos.intel.com/oneapi/"


def install(kit, cache, check):
    lock = Path(__file__).with_name("oneapi.lock.json")
    packages = json.loads(lock.read_bytes())
    if not check:
        kit.mkdir(parents=True, exist_ok=False)
        cache.mkdir(parents=True, exist_ok=True)
    for name, record in packages.items():
        path = cache / Path(record["Filename"]).name
        if not check and not path.exists():
            partial = path.with_suffix(".part")
            subprocess.run(
                [
                    "curl",
                    "--proto",
                    "=https",
                    "--retry",
                    "2",
                    "-fsSL",
                    BASE + record["Filename"],
                    "-o",
                    partial,
                ],
                check=True,
            )
            partial.replace(path)
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != record["SHA256"]:
                raise ValueError("unexpected archive " + name)
        if not check:
            subprocess.run(["dpkg-deb", "--threads-max=1", "-x", path, kit], check=True)

    root = kit / "opt/intel/oneapi"
    for component in root.iterdir():
        versions = sorted(component.glob("[0-9]*"))
        if versions and not (component / "latest").exists():
            if check:
                raise ValueError("missing selection " + str(component))
            (component / "latest").symlink_to(versions[-1].name)
    ov = kit / "ov"
    if not check:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--target",
                ov,
                "--no-deps",
                "--only-binary=:all:",
                *(f"{k}=={v}" for k, v in OV.items()),
            ],
            check=True,
        )
        (kit / "inventory.json").write_bytes(lock.read_bytes())
    versions = {d.name.lower().replace("_", "-"): d.version for d in distributions(path=[str(ov)])}
    if versions != OV or json.loads((kit / "inventory.json").read_bytes()) != packages:
        raise ValueError("installation inventory mismatch")
    for library, file in {
        "compiler": "bin/icx",
        "mkl": "lib/libmkl_rt.so",
        "tbb": "lib/libtbb.so",
        "ipp": "lib/libipps.so",
        "dnnl": "lib/libdnnl.so",
        "dpl": "include/oneapi/dpl/execution",
        "ccl": "include/oneapi/ccl.hpp",
    }.items():
        if not (root / library / "latest" / file).is_file():
            raise ValueError("missing component " + library)
    print(f"{len(packages)} verified archives, OpenVINO {versions['openvino']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--check", action="store_true", help="check cached files and installation")
    args = parser.parse_args()
    install(args.kit, args.cache, args.check)
