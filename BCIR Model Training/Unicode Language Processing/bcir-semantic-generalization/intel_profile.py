"""Isolated single-thread HAM measurements for an Intel optimization profile."""

import argparse
import collections
import csv
import gzip
import os
import platform
import shutil
import statistics
import subprocess
import tempfile
from pathlib import Path

import lab
from lab import c

SOURCE = Path("tools/silicon/ham_isa_bench")
PREVIOUS = Path("docs/research/measurements/2026-12-24/ham-isa-bench/summary.json")
GROUPS = ("survey", "dispatch", "tiers", "lat", "pf", "kv")


def metadata():
    from bcir import silicon

    def optional(file):
        p = Path(file)
        return p.read_text().strip() if p.is_file() else None

    fields = dict(
        (k.strip(), v.strip())
        for k, v in (
            line.split(":", 1)
            for line in Path("/proc/cpuinfo").read_text().split("\n\n")[0].splitlines()
            if ":" in line
        )
    )
    c.require(
        platform.machine() == "x86_64" and fields["vendor_id"] == "GenuineIntel",
        "Intel x86-64 profile only",
    )
    c.require(0 in os.sched_getaffinity(0), "CPU 0 required by harness")
    properties = {
        k: fields[k] for k in ("vendor_id", "model name", "cpu family", "model", "stepping")
    }
    properties.update(
        kernel=platform.release(),
        system=platform.freedesktop_os_release()["PRETTY_NAME"],
        compiler=subprocess.check_output(["gcc", "--version"], text=True).splitlines()[0],
        visible_cpus=sorted(os.sched_getaffinity(0)),
        cpu_max=optional("/sys/fs/cgroup/cpu.max"),
        memory_max=optional("/sys/fs/cgroup/memory.max"),
        pmu=silicon.perf_counters_available(),
        source={p.name: lab.sha(p) for p in SOURCE.iterdir() if p.suffix in (".c", ".h", ".sh")},
        previous=lab.sha(PREVIOUS),
    )
    return properties


def aggregate(samples):
    stats = collections.defaultdict(list)
    for data in samples:
        for line in csv.reader(data.splitlines()):
            if len(line) < 11 or line[0].startswith("#") or line[0] == "group":
                continue
            c.require(line[0] in GROUPS and int(line[3]) == 1, "unexpected measurement")
            stats["|".join(line[:7])].append(float(line[7]))
    earlier = c.read(PREVIOUS)
    table = {}
    for k, values in sorted(stats.items()):
        c.require(
            len(values) == (9 if k.startswith("survey|chain_clock") else 3),
            "incomplete passes " + k,
        )
        rec = dict(median=statistics.median(values), lo=min(values), hi=max(values))
        if k in earlier:
            rec["previous"] = earlier[k]["median"]
        table[k] = rec
    return table


def run(out):
    host = metadata()
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "ham"
        work.mkdir()
        for name in host["source"]:
            shutil.copy2(SOURCE / name, work / name)
        subprocess.run(["sh", "build.sh"], cwd=work, check=True)
        for i in range(1, 4):
            with (out / f"pass{i}.csv").open("wb") as f:
                for group in GROUPS:
                    print(i, group, flush=True)
                    subprocess.run(["./hambench", group], cwd=work, stdout=f, check=True)
    c.save(out / "host.json", host)
    results = aggregate([(out / f"pass{i}.csv").read_text() for i in range(1, 4)])
    (out / "results.json.gz").write_bytes(gzip.compress(c.obj(results), mtime=0))
    print(len(results), "Intel single-thread cells")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    run(args.out)
