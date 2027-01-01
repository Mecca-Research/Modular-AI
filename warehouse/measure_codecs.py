"""Compare cold-storage codecs on identical payload bytes with Python 3.14+."""

import json
import lzma
import statistics
import time
import zlib
from pathlib import Path
from zipfile import ZipFile

from compression import zstd

ROOT = Path(__file__).resolve().parent / "v1"


def compare(group, packs):
    raw = bytearray()
    for name in sorted(packs):
        with ZipFile(ROOT / f"{name}.zip") as archive:
            for member in sorted(archive.namelist()):
                raw.extend(archive.read(member))
    original = bytes(raw)
    for label, encode, decode in (
        ("zlib-9", lambda data: zlib.compress(data, 9), zlib.decompress),
        ("zstd-5", lambda data: zstd.compress(data, level=5), zstd.decompress),
        ("xz-6", lambda data: lzma.compress(data, preset=6), lzma.decompress),
    ):
        packed = encode(original)
        times = []
        for _ in range(6):
            start = time.perf_counter_ns()
            restored = decode(packed)
            times.append(time.perf_counter_ns() - start)
            if restored != original:
                raise ValueError("round-trip failure")
        print(
            json.dumps(
                {
                    "group": group,
                    "codec": label,
                    "original": len(original),
                    "compressed": len(packed),
                    "median_decode_ms": statistics.median(times[1:]) / 1e6,
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    keys = set(json.loads((ROOT / "index.json").read_bytes())["packs"])
    compare("catalog", ["catalog"])
    compare("sources", keys - {"model", "comparisons", "catalog"})
    compare("aligned", ["model"])
