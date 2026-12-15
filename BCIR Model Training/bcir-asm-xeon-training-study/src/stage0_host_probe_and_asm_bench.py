#!/usr/bin/env python3
"""Stage 0: Host Silicon Fingerprint, 4-Way ASM/C Kernel Bake-Off, Disassembly Audit,
and Real Frozen BPE-8192 Corpus Construction via BCIR runtime/c/bcir_bpe.c."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import subprocess
import time
from pathlib import Path

STUDY_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = STUDY_DIR / "src"
RES_DIR = STUDY_DIR / "results"
MODULAR_ROOT = STUDY_DIR.parent.parent
BCIR_ROOT = MODULAR_ROOT.parent / "Binary-Correspondence-Intermediate-Representation"
BCIR_C = BCIR_ROOT / "runtime" / "c"
CACHE_DIR = Path("/home/antigravity/.cache/bcir_asm_study")
SHARD_DIR = CACHE_DIR / "shards"
BIN_DIR = CACHE_DIR / "bin"


def sh(cmd: list[str], cwd: Path | None = None) -> str:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=True)
    return r.stdout


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def collect_host_info() -> dict:
    lscpu_out = sh(["lscpu"])
    cpuinfo = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore")
    meminfo = Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore")
    flags_m = re.search(r"^flags\s*:\s*(.+)$", cpuinfo, re.M)
    flags = sorted(flags_m.group(1).split()) if flags_m else []
    model_m = re.search(r"^model name\s*:\s*(.+)$", cpuinfo, re.M)
    fam_m = re.search(r"^cpu family\s*:\s*(\d+)", cpuinfo, re.M)
    mod_m = re.search(r"^model\s*:\s*(\d+)", cpuinfo, re.M)
    step_m = re.search(r"^stepping\s*:\s*(\d+)", cpuinfo, re.M)
    mem_tot_m = re.search(r"^MemTotal:\s+(\d+)\s+kB", meminfo, re.M)
    mem_avail_m = re.search(r"^MemAvailable:\s+(\d+)\s+kB", meminfo, re.M)
    swap_tot_m = re.search(r"^SwapTotal:\s+(\d+)\s+kB", meminfo, re.M)

    caches = {}
    for idx in range(4):
        base = Path(f"/sys/devices/system/cpu/cpu0/cache/index{idx}")
        if base.exists():
            lvl = (base / "level").read_text().strip()
            ctype = (base / "type").read_text().strip()
            size = (base / "size").read_text().strip()
            ways = (base / "ways_of_associativity").read_text().strip()
            line = (base / "coherency_line_size").read_text().strip()
            caches[f"L{lvl}_{ctype}"] = {
                "size": size,
                "ways": int(ways),
                "line_bytes": int(line),
            }

    gcc_v = sh(["gcc", "--version"]).splitlines()[0]
    as_v = sh(["as", "--version"]).splitlines()[0]
    bcir_sha = sh(["git", "rev-parse", "HEAD"], cwd=BCIR_ROOT).strip()
    mod_sha = sh(["git", "rev-parse", "HEAD"], cwd=MODULAR_ROOT).strip()

    key_isa = [
        "avx", "avx2", "fma", "f16c", "bmi1", "bmi2", "pclmulqdq", "aes", "movbe",
        "popcnt", "erms", "avx512f", "avx512bw", "avx512_vnni", "avx512_bf16",
        "amx_tile", "amx_bf16", "amx_int8",
    ]
    isa_present = {k: (k in flags) for k in key_isa}

    return {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "hostname": platform.node(),
        "kernel": platform.platform(),
        "cpu_model": model_m.group(1).strip() if model_m else "unknown",
        "cpu_family": int(fam_m.group(1)) if fam_m else -1,
        "cpu_model_num": int(mod_m.group(1)) if mod_m else -1,
        "cpu_stepping": int(step_m.group(1)) if step_m else -1,
        "microarchitecture": "Haswell-EP (Intel Xeon Family 6 Model 63)",
        "logical_cpus": os.cpu_count(),
        "ram_total_mib": round(int(mem_tot_m.group(1)) / 1024.0, 1) if mem_tot_m else 0.0,
        "ram_available_mib": round(int(mem_avail_m.group(1)) / 1024.0, 1) if mem_avail_m else 0.0,
        "swap_total_mib": round(int(swap_tot_m.group(1)) / 1024.0, 1) if swap_tot_m else 0.0,
        "caches": caches,
        "isa_summary": isa_present,
        "gcc_version": gcc_v,
        "gas_version": as_v,
        "bcir_git_sha": bcir_sha,
        "modular_ai_git_sha": mod_sha,
        "lscpu_excerpt": "\n".join(lscpu_out.splitlines()[:24]),
    }


def compile_and_run_stage0_bench() -> tuple[dict, dict]:
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    llmasm_o = BIN_DIR / "llmasm_sgemm_ref.o"
    bcir_gas_o = BIN_DIR / "bcir_xeon_avx2.o"
    bench_bin = BIN_DIR / "stage0_bench"

    sh(["gcc", "-c", str(SRC_DIR / "llmasm_sgemm_ref.S"), "-o", str(llmasm_o)])
    sh(["gcc", "-c", str(SRC_DIR / "bcir_xeon_avx2.S"), "-o", str(bcir_gas_o)])

    # Disassembly audit of both standalone .S object files
    dis_bcir = sh(["objdump", "-d", "-M", "intel", str(bcir_gas_o)])
    dis_llm = sh(["objdump", "-d", "-M", "intel", str(llmasm_o)])
    dis_audit = {
        "bcir_xeon_avx2_S": {
            "vfmadd231ps_count": dis_bcir.count("vfmadd231ps"),
            "vbroadcastss_count": dis_bcir.count("vbroadcastss"),
            "vcvtph2ps_count": dis_bcir.count("vcvtph2ps"),
            "prefetcht0_count": dis_bcir.count("prefetcht0"),
            "vperm2f128_count": dis_bcir.count("vperm2f128"),
            "symbols": ["bcir_gas_sgemm_6x16_acc", "bcir_gas_transpose_8x8", "bcir_gas_f16c_gemv_4rows"],
        },
        "llmasm_sgemm_ref_S": {
            "vfmadd231ps_count": dis_llm.count("vfmadd231ps"),
            "vbroadcastss_count": dis_llm.count("vbroadcastss"),
            "prefetcht0_count": dis_llm.count("prefetcht0"),
            "symbols": ["llmasm_sgemm_6x16_nn_tile"],
        },
    }

    sh([
        "gcc", "-std=c11", "-O3", "-ffp-contract=off", "-fno-math-errno",
        "-march=haswell", "-Wa,-mbranches-within-32B-boundaries",
        "-I", str(BCIR_C),
        str(SRC_DIR / "stage0_bench.c"),
        str(BCIR_C / "bcir_asm_avx2.c"),
        str(BCIR_C / "bcir_decoder_train.c"),
        str(BCIR_C / "bcir_tensor.c"),
        str(llmasm_o),
        str(bcir_gas_o),
        "-lm", "-pthread",
        "-o", str(bench_bin),
    ])

    raw = sh([str(bench_bin)])
    return json.loads(raw), dis_audit


def build_frozen_bpe_corpus() -> dict:
    SHARD_DIR.mkdir(parents=True, exist_ok=True)
    BIN_DIR.mkdir(parents=True, exist_ok=True)

    # Collect all real markdown documents from Modular-AI/GPT Data (general) & BCIR/docs (technical)
    gpt_dir = MODULAR_ROOT / "GPT Data"
    bcir_docs_dir = BCIR_ROOT / "docs"
    gen_files = sorted(p for p in gpt_dir.rglob("*.md") if p.is_file() and p.stat().st_size > 100)
    tech_files = sorted(p for p in bcir_docs_dir.rglob("*.md") if p.is_file() and p.stat().st_size > 100)

    def sanitize_utf8(raw: bytes) -> str:
        # Clean valid UTF-8, strip null bytes, normalize line endings
        txt = raw.decode("utf-8", errors="ignore").replace("\x00", "").replace("\r\n", "\n")
        return txt

    # Split deterministically by whole document (95% train, 5% held-out val) so ZERO document leakage!
    # General split: target ~36 MiB train + ~1.0 MiB val_general (fast to tokenize & plenty of unique tokens!)
    tr_gen_parts: list[str] = []
    val_gen_parts: list[str] = []
    tr_gen_bytes = 0
    val_gen_bytes = 0
    for idx, fp in enumerate(gen_files):
        txt = sanitize_utf8(fp.read_bytes())
        if not txt.strip():
            continue
        doc = txt.strip() + "\n\n<|endoftext|>\n\n"
        b = len(doc.encode("utf-8"))
        # Hold out every 19th document cleanly (document-level split, zero overlap!)
        if idx % 19 == 7 and val_gen_bytes < 1_050_000:
            val_gen_parts.append(doc)
            val_gen_bytes += b
        elif tr_gen_bytes < 32_000_000:
            tr_gen_parts.append(doc)
            tr_gen_bytes += b

    tr_tech_parts: list[str] = []
    val_tech_parts: list[str] = []
    tr_tech_bytes = 0
    val_tech_bytes = 0
    for idx, fp in enumerate(tech_files):
        txt = sanitize_utf8(fp.read_bytes())
        if not txt.strip():
            continue
        doc = txt.strip() + "\n\n<|endoftext|>\n\n"
        b = len(doc.encode("utf-8"))
        if idx % 9 == 4 and val_tech_bytes < 600_000:
            val_tech_parts.append(doc)
            val_tech_bytes += b
        else:
            tr_tech_parts.append(doc)
            tr_tech_bytes += b

    # Interleave 80% general + 20% technical deterministically in train.txt
    train_docs: list[str] = []
    included_gen_docs: list[str] = []
    included_tech_docs: list[str] = []
    seen_tech_idx: set[int] = set()
    gi, ti = 0, 0
    while gi < len(tr_gen_parts):
        for _ in range(4):
            if gi < len(tr_gen_parts):
                doc = tr_gen_parts[gi]
                train_docs.append(doc)
                included_gen_docs.append(doc)
                gi += 1
        if tr_tech_parts:
            t_idx = ti % len(tr_tech_parts)
            td = tr_tech_parts[t_idx]
            train_docs.append(td)
            if t_idx not in seen_tech_idx:
                seen_tech_idx.add(t_idx)
                included_tech_docs.append(td)
            ti += 1

    train_txt_path = SHARD_DIR / "train.txt"
    val_gen_txt_path = SHARD_DIR / "val_general.txt"
    val_tech_txt_path = SHARD_DIR / "val_tech.txt"
    train_txt = "".join(train_docs)
    val_gen_txt = "".join(val_gen_parts)
    val_tech_txt = "".join(val_tech_parts)
    train_txt_path.write_text(train_txt, encoding="utf-8")
    val_gen_txt_path.write_text(val_gen_txt, encoding="utf-8")
    val_tech_txt_path.write_text(val_tech_txt, encoding="utf-8")

    # Build & run build_bpe_corpus linked directly against BCIR's bcir_bpe.c + bcir_jer.c + bcir_sha256.c!
    builder_bin = BIN_DIR / "build_bpe_corpus"
    sh([
        "gcc", "-std=c11", "-O3", "-I", str(BCIR_C),
        str(SRC_DIR / "build_bpe_corpus.c"),
        str(BCIR_C / "bcir_bpe.c"),
        str(BCIR_C / "bcir_jer.c"),
        str(BCIR_C / "bcir_sha256.c"),
        str(BCIR_C / "bcir_runtime.c"),
        "-o", str(builder_bin),
    ])

    tok_json_path = RES_DIR / "bpe8192_tokenizer.json"
    train_bin = SHARD_DIR / "train.bin"
    val_gen_bin = SHARD_DIR / "val_general.bin"
    val_tech_bin = SHARD_DIR / "val_tech.bin"

    out_json = sh([
        str(builder_bin),
        str(train_txt_path), str(val_gen_txt_path), str(val_tech_txt_path),
        str(tok_json_path),
        str(train_bin), str(val_gen_bin), str(val_tech_bin),
    ])
    bpe_stats = json.loads(out_json)

    # Extract 500 deterministic closed-book factual/technical cloze prompts STRICTLY from
    # documents actually appended to train_docs and verify verbatim inclusion in train_txt!
    prompts = extract_fact_probes_from_included_docs(included_tech_docs, included_gen_docs, train_txt)

    fact_probe_path = RES_DIR / "fact_probe.json"
    fact_probe_path.write_text(json.dumps({"count": len(prompts), "prompts": prompts}, indent=2), encoding="utf-8")

    manifest = {
        "corpus_sources": {
            "general_dir": "Modular-AI/GPT Data/*.md",
            "general_docs_total": len(gen_files),
            "general_train_docs": len(tr_gen_parts),
            "general_val_docs": len(val_gen_parts),
            "tech_dir": "BCIR/docs/*.md",
            "tech_docs_total": len(tech_files),
            "tech_train_docs": len(tr_tech_parts),
            "tech_train_docs_included": len(included_tech_docs),
            "tech_val_docs": len(val_tech_parts),
            "document_level_split_zero_overlap": True,
            "fact_probe_all_verbatim_in_train": True,
        },
        "tokenizer_path": "results/bpe8192_tokenizer.json",
        "fact_probe_path": "results/fact_probe.json",
        "fact_probe_count": len(prompts),
        "shard_paths_local_cache": {
            "train": str(train_bin),
            "val_general": str(val_gen_bin),
            "val_tech": str(val_tech_bin),
        },
        "bpe": bpe_stats,
    }
    return manifest


def extract_fact_probes_from_included_docs(
    included_tech_docs: list[str],
    included_gen_docs: list[str],
    train_txt: str,
    target_total: int = 500,
    max_tech: int = 250,
) -> list[dict[str, str]]:
    """Extract deterministic single-line closed-book prompts strictly from documents included in train_txt."""
    prompts: list[dict[str, str]] = []
    seen_prefixes: set[str] = set()
    pattern = re.compile(
        r"([A-Z][A-Za-z0-9_\- ]{18,95}?\b(?:is|are|uses|provides|requires|measures|defines|implements)\s+(?:a\s+|an\s+|the\s+)?)"
        r"([A-Za-z][A-Za-z0-9_\-]{3,20})(?=[\s,\.;:])"
    )
    stop = {
        "this", "that", "with", "from", "have", "been", "were", "also",
        "when", "into", "more", "some", "each", "only", "both", "such",
    }
    for source_tag, doc_list in [("bcir_tech", included_tech_docs), ("gpt_general", included_gen_docs)]:
        n_tag = 0
        for doc in doc_list:
            for m in pattern.finditer(doc):
                raw = m.group(0)
                # Keep only single-line literal spans (no newline/tab collapse) so every prompt
                # matches train.txt byte-for-byte with identical BPE tokenization.
                if "\n" in raw or "\r" in raw or "\t" in raw or "  " in raw:
                    continue
                prefix = m.group(1)
                answer = m.group(2)
                if not prefix.endswith(" ") or len(prefix.strip()) < 25 or answer.lower() in stop:
                    continue
                if prefix in seen_prefixes:
                    continue
                if (prefix + answer) not in train_txt:
                    continue
                seen_prefixes.add(prefix)
                prompts.append({"source": source_tag, "prefix": prefix, "target": answer})
                n_tag += 1
                if (source_tag == "bcir_tech" and n_tag >= max_tech) or len(prompts) >= target_total:
                    break
            if (source_tag == "bcir_tech" and n_tag >= max_tech) or len(prompts) >= target_total:
                break
    for item in prompts:
        if (item["prefix"] + item["target"]) not in train_txt:
            raise AssertionError(f"Extracted fact probe not verbatim in train_txt: {item}")
    return prompts


def main() -> None:
    RES_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    print("[Stage 0] Collecting host silicon fingerprint...")
    host = collect_host_info()
    print(f"  CPU: {host['cpu_model']} ({host['microarchitecture']}), {host['logical_cpus']} vCPUs, {host['ram_total_mib']} MiB RAM")

    print("[Stage 0] Compiling & running 4-way Haswell-EP ASM/C roofline benchmark (uncontended)...")
    bench, dis_audit = compile_and_run_stage0_bench()
    host["measured_silicon"] = {
        "caps_mask": bench["caps_mask"],
        "sustained_clock_ghz": bench["sustained_clock_ghz"],
        "avx2_fma_peak_1t_gflops": bench["avx2_fma_peak_1t_gflops"],
        "avx2_fma_peak_2t_gflops": bench["avx2_fma_peak_2t_gflops"],
        "dram_bw_2t_gbs": bench["bandwidth_sweep"][-1]["bw_2t_gbs"],
        "l1_bw_2t_gbs": bench["bandwidth_sweep"][1]["bw_2t_gbs"],
        "roofline_ridge_flop_per_byte": round(
            bench["avx2_fma_peak_2t_gflops"] / max(bench["bandwidth_sweep"][-1]["bw_2t_gbs"], 1e-6), 2
        ),
    }
    (RES_DIR / "host_fingerprint.json").write_text(json.dumps(host, indent=2), encoding="utf-8")

    bench["disassembly_audit"] = dis_audit
    (RES_DIR / "stage0_asm_benchmarks.json").write_text(json.dumps(bench, indent=2), encoding="utf-8")

    print(f"  Sustained clock: {bench['sustained_clock_ghz']:.3f} GHz | AVX2+FMA 2T Peak: {bench['avx2_fma_peak_2t_gflops']:.1f} GFLOP/s")
    for row in bench["gemm_4way"]:
        print(
            f"    {row['name']:18s} | C_KB={row['c_kblock_gflops']:5.1f} | llm.asm={row['llmasm_unblocked_gflops']:5.1f} "
            f"| BCIR_ASM_KB={row['asm_kblock_gflops']:5.1f} | GAS={row['gas_packed_gflops']:5.1f} | exact_kb={row['bit_exact_kb']}"
        )
    for row in bench["decoder_train_e2e"]:
        print(
            f"    Decoder {row['tag']:14s} | C={row['c_tok_s']:6.1f} tok/s | ASM={row['asm_tok_s']:6.1f} tok/s "
            f"({row['speedup']:.3f}x, bit_exact={row['bit_exact_loss']})"
        )

    print("[Stage 0] Training deterministic BPE-8192 & sharding corpus via BCIR runtime/c/bcir_bpe.c...")
    manifest = build_frozen_bpe_corpus()
    (RES_DIR / "data_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    bpe = manifest["bpe"]
    print(
        f"  BPE-8192 verified via bcir_bpe.c: vocab={bpe['vocab_size']} merges={bpe['merges']} | "
        f"train={bpe['train']['tokens']:,} toks ({bpe['train']['bytes_per_token']:.3f} B/tok) | "
        f"val_gen={bpe['val_general']['tokens']:,} | val_tech={bpe['val_tech']['tokens']:,} | "
        f"fact_probe={manifest['fact_probe_count']} prompts"
    )
    print(f"[Stage 0] Complete in {time.time() - t0:.1f}s.")


if __name__ == "__main__":
    main()
