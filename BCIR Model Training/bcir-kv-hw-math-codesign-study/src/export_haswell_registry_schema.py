#!/usr/bin/env python3
"""Export BCIR's live compiled Haswell-EP macro-assembly kernel registry
(`bcir_asm_kernel_id` 0..12, `bcir_asm_kernel_desc`, `bcir_asm_avx2_available`)
directly from libbcir_asm_avx2.so into results/haswell_asm_registry_schema.json.
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path

STUDY_DIR = Path(__file__).resolve().parent.parent
RES_DIR = STUDY_DIR / "results"
WORK_LIB = Path(os.getenv("BCIR_ASM_LIB", Path(os.getenv(
    "BCIR_KV_WORK", Path.home() / "kv_study_work")) / "bin/libbcir_asm_avx2.so"))


class BcirAsmKernelDesc(ctypes.Structure):
    _fields_ = [
        ("id", ctypes.c_int),
        ("name", ctypes.c_char_p),
        ("req_caps", ctypes.c_int),
        ("ymm_live", ctypes.c_uint8),
        ("lsd_uops", ctypes.c_uint8),
        ("align_bytes", ctypes.c_uint16),
        ("l1d_bytes", ctypes.c_uint32),
        ("contract", ctypes.c_char_p),
    ]


def decode_caps(mask: int) -> list[str]:
    names = []
    if mask & 1:
        names.append("BCIR_ASM_CAP_AVX2_FMA")
    if mask & 2:
        names.append("BCIR_ASM_CAP_F16C")
    if mask & 4:
        names.append("BCIR_ASM_CAP_POPCNT")
    return names


def main() -> None:
    lib = ctypes.CDLL(str(WORK_LIB))
    lib.bcir_asm_avx2_available.argtypes = []
    lib.bcir_asm_avx2_available.restype = ctypes.c_int
    lib.bcir_asm_avx2_kernel_desc.argtypes = [ctypes.c_int]
    lib.bcir_asm_avx2_kernel_desc.restype = ctypes.POINTER(BcirAsmKernelDesc)

    host_caps = int(lib.bcir_asm_avx2_available())
    kernels = []
    kid = 0
    while True:
        ptr = lib.bcir_asm_avx2_kernel_desc(kid)
        if not ptr:
            break
        d = ptr.contents
        kernels.append(
            {
                "id": int(d.id),
                "name": d.name.decode("utf-8"),
                "req_caps_mask": int(d.req_caps),
                "req_caps_hex": f"0x{int(d.req_caps):x}",
                "req_caps_names": decode_caps(int(d.req_caps)),
                "host_supported": (host_caps & int(d.req_caps)) == int(d.req_caps),
                "ymm_live": int(d.ymm_live),
                "lsd_uops": int(d.lsd_uops),
                "align_bytes": int(d.align_bytes),
                "l1d_bytes": int(d.l1d_bytes),
                "contract": d.contract.decode("utf-8"),
            }
        )
        kid += 1

    # Verify negative and OOB return NULL
    if lib.bcir_asm_avx2_kernel_desc(-1):
        raise RuntimeError("registry accepted out-of-range kernel")
    if lib.bcir_asm_avx2_kernel_desc(kid):
        raise RuntimeError("registry accepted out-of-range kernel")

    payload = {
        "schema": "bcir.haswell-ep.asm-registry/1",
        "source_header": "runtime/c/bcir_asm_avx2.h",
        "source_impl": "runtime/c/bcir_asm_avx2.c",
        "host_cap_mask": host_caps,
        "host_cap_hex": f"0x{host_caps:x}",
        "host_caps": decode_caps(host_caps),
        "kernel_count": len(kernels),
        "capability_bits": {
            "BCIR_ASM_CAP_AVX2_FMA": 1,
            "BCIR_ASM_CAP_F16C": 2,
            "BCIR_ASM_CAP_POPCNT": 4,
        },
        "dispatch_policies": {
            "BCIR_ASM_DISPATCH_C_KBLOCK": 0,
            "BCIR_ASM_DISPATCH_ASM_KBLOCK": 1,
        },
        "ir_registry_bindings": {
            "opcodes_0_to_17": "bcir/model/opcodes.py::Opcode (0=NOP .. 15=T_MACC, 16=GEM_DISPATCH, 17=PROV_NOTE)",
            "lanes_0_to_5": "bcir/model/lanes.py::Lane (0=U, 1=UX, 2=T, 3=GGG, 4=A, 5=H)",
            "stride_classes_0_to_5": "bcir/model/lanes.py::StrideClass (0=SCALAR, 1=UNIT, 2=STRIDED, 3=CACHELINE, 4=TILE, 5=RANDOM)",
            "domains_0_to_5": "bcir/model/lanes.py::Domain (0=RAM, 1=VRAM, 2=NVM, 3=MMIO, 4=CXL, 5=HBM)",
            "mem_tiers_0_to_6": "mlir/include/BCIR/BCIRAttrs.td::BCIR_MemTier (0=l1, 1=l2, 2=l3, 3=dram, 4=hbm, 5=cxl, 6=ssd)",
            "streampack_dispatch_0_to_1": "runtime/c/bcir_streampack.h::bcir_dispatch (0=CORE, 1=PIM)",
            "streampack_versions": "BSPK v1..v4 (64B cache-line header, v4 per-RID generation vector R11)",
            "runtime_status_0_to_26": "runtime/c/bcir_runtime.h::bcir_status (0=BCIR_OK .. 26=BCIR_ERR_INFEASIBLE)",
            "asm_edges": "docs/languages/CFRONT_GUIDE.md (ASM1 c.asm:/c.asm.volatile:, ASM2 c.portio.*, ASM3/ASM3b barriers)",
        },
        "kernels": kernels,
    }
    out = RES_DIR / "haswell_asm_registry_schema.json"
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"[REGISTRY] Exported {len(kernels)} live kernels (host_caps=0x{host_caps:x}) -> {out}")


if __name__ == "__main__":
    main()
