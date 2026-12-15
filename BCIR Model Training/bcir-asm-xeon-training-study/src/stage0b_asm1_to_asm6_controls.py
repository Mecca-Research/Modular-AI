#!/usr/bin/env python3
"""Stage 0b: Execute BCIR-ASM-X86-2026-12-14 (ASM-1..ASM-6) statistical & attribution controls.
Compiles stage0b_controls.c directly against BCIR's runtime/c/bcir_asm_avx2.c,
runs uncontended on 2 cores, validates 0-ULP bit-exactness across all shapes &
decoder models, and writes results/stage0b_topology_amdahl_f16c.json.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path

STUDY_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = STUDY_DIR / "src"
RES_DIR = STUDY_DIR / "results"
BCIR_C = Path("/home/antigravity/Mecca-Research/Binary-Correspondence-Intermediate-Representation/runtime/c")
BIN_DIR = Path("/home/antigravity/.cache/bcir_asm_study/bin")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def main() -> None:
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    RES_DIR.mkdir(parents=True, exist_ok=True)
    bin_path = BIN_DIR / "stage0b_controls"
    cmd_cc = [
        "gcc", "-std=c11", "-O3", "-march=native", "-ffp-contract=off",
        "-Wall", "-Wextra", "-Werror",
        f"-I{BCIR_C}",
        str(SRC_DIR / "stage0b_controls.c"),
        str(BCIR_C / "bcir_asm_avx2.c"),
        str(BCIR_C / "bcir_decoder_train.c"),
        str(BCIR_C / "bcir_tensor.c"),
        "-lpthread", "-lm", "-o", str(bin_path),
    ]
    print("[Stage 0b] Compiling stage0b_controls...")
    subprocess.check_call(cmd_cc)
    t0 = time.time()
    print("[Stage 0b] Running ASM-1..ASM-6 alternating A/B/B/A + 4-arm GEMV + Amdahl attribution...")
    out = subprocess.check_output([str(bin_path)], text=True)
    data = json.loads(out)
    data["elapsed_s"] = round(time.time() - t0, 2)
    data["binary_sha256"] = sha256_file(bin_path)
    out_path = RES_DIR / "stage0b_topology_amdahl_f16c.json"
    out_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    print("\n=== ASM-1/ASM-2 Shape Topology (A/B/B/A Median GFLOP/s, n=16) ===")
    for row in data["asm1_2_shape_topology"]:
        assert row["bit_exact_asm"] and row["bit_exact_auto"], f"Bit-exact failed on {row['label']}"
        print(
            f"  {row['label']:24s} | pol={row['policy']:10s} | "
            f"C={row['c_gflops']['median']:6.1f} [{row['c_gflops']['p10']:.1f},{row['c_gflops']['p90']:.1f}] | "
            f"ASM={row['asm_gflops']['median']:6.1f} ({row['speedup_asm_vs_c']:.2f}x) | "
            f"AUTO={row['auto_gflops']['median']:6.1f} ({row['speedup_auto_vs_c']:.2f}x)"
        )

    print("\n=== ASM-5 Matched-Precision 4-Arm B=1 Decode GEMV (Median us, n=16) ===")
    for g in data["asm5_gemv_4arm_matched"]:
        print(
            f"  {g['label']:22s} | FP32_C={g['fp32_c_us']['median']:6.1f}us ({g['fp32_c_us']['bw_gbs']:4.1f} GB/s) | "
            f"FP32_ASM={g['fp32_asm_us']['median']:6.1f}us ({g['speedup_fp32_asm_vs_fp32_c']:.2f}x pure ASM) | "
            f"FP16_C={g['fp16_c_us']['median']:6.1f}us | "
            f"FP16_F16C_ASM={g['fp16_f16c_asm_us']['median']:6.1f}us ({g['speedup_fp16_asm_vs_fp32_asm']:.2f}x over FP32_ASM, "
            f"{g['speedup_fp16_asm_vs_fp32_c']:.2f}x total, relL2={g['rel_l2_fp16_asm']:.2e})"
        )

    print("\n=== ASM-6 Exact Full-Step Amdahl Wall-Clock Attribution ===")
    for m in data["asm6_decoder_amdahl_attribution"]:
        assert m["bit_exact"], f"Decoder bit-exact failed on {m['name']}"
        pc = m["phase_ms_c"]
        pa = m["phase_ms_asm"]
        print(
            f"  {m['name']:20s} | C={m['c_tok_s']:6.1f} -> AUTO={m['asm_auto_tok_s']:6.1f} tok/s "
            f"(meas={m['measured_speedup']:.3f}x, Amdahl={m['amdahl_predicted_speedup']:.3f}x) | "
            f"GEMM share={m['gemm_share_c_pct']:.1f}% (s={m['gemm_speedup']:.2f}x) | "
            f"NT {pc['nt_fwd']:.1f}->{pa['nt_fwd']:.1f}ms, NN {pc['nn_bwd_dx']:.1f}->{pa['nn_bwd_dx']:.1f}ms, "
            f"TN {pc['tn_bwd_dw']:.1f}->{pa['tn_bwd_dw']:.1f}ms, NonGEMM {pc['non_gemm']:.1f}ms"
        )
    print(f"\n[Stage 0b] Saved {out_path} in {data['elapsed_s']}s")


if __name__ == "__main__":
    main()
