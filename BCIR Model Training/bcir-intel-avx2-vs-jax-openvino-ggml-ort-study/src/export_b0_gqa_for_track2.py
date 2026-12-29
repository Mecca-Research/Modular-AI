#!/usr/bin/env python3
"""Export trained BCIR B0_GQA L1 checkpoint to:
  1. Flat raw binary weights + metadata JSON (for ggml v1.2.0 & BCIR C11)
  2. Standard ONNX opset-18 dynamic KV-cache graph (for OpenVINO 2026.5 C++
     and ONNX Runtime 1.32.0 C API) — ZERO PyTorch dependency!
"""
from __future__ import annotations

import json
import math
import struct
import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

_CKPT_MOD_AI = Path(
    "/home/antigravity/Mecca-Research/Modular-AI/BCIR Model Training/"
    "checkpoints-2026-12/avx2-mixer-unicode-slm-vs-pytorch-2026-12-27/l1/"
    "L1_BCIR_B0_GQA_s101.amixckpt"
)
_CKPT_SCRATCH = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/avx2_mixer_vs_pytorch_work/checkpoints/l1/"
    "L1_BCIR_B0_GQA_s101.amixckpt"
)
CKPT_PATH = _CKPT_MOD_AI if _CKPT_MOD_AI.exists() else _CKPT_SCRATCH
OUT_DIR = Path(__file__).resolve().parent.parent / "build"


def parse_amixckpt(path: Path):
    """Parse AMIXCKP1 binary header matching bcir_avx2_mixer_engine.c exactly."""
    raw = path.read_bytes()
    magic = raw[:8]
    assert magic == b"AMIXCKP1", f"bad magic: {magic!r}"
    version, _pad, n_params = struct.unpack_from("<IIQ", raw, 8)
    assert version == 1, f"bad version: {version}"
    # amix_spec layout (C struct with natural alignment on x86-64):
    # 8x uint32 (vocab..time) = 32B
    # 64x uint32 (layer_mixer[64]) = 256B -> off 288
    # 2x uint32 (mpk_states, wedge_rank) = 8B -> off 296
    # 2x double (rope_base, rms_eps) = 16B -> off 312
    # 2x uint32 (feat_dim, tied) = 8B -> off 320
    # 1x double (feat_gate) = 8B -> off 328
    # 4x uint32 (mup_d_base, mm_mode, use_f16c_adamw, threads) = 16B -> off 344
    # 1x uint64 (seed) = 8B -> off 352
    # Total amix_spec = 352 bytes; hdr = 24 + 352 = 376 bytes!
    spec_off = 24
    vocab, width, heads, kvheads, layers, ff, batch, time_ = struct.unpack_from(
        "<8I", raw, spec_off
    )
    layer_mixer = list(struct.unpack_from("<64I", raw, spec_off + 32))[:layers]
    mpk_states, wedge_rank = struct.unpack_from("<2I", raw, spec_off + 288)
    rope_base, rms_eps = struct.unpack_from("<2d", raw, spec_off + 296)
    feat_dim, tied = struct.unpack_from("<2I", raw, spec_off + 312)
    (feat_gate,) = struct.unpack_from("<d", raw, spec_off + 320)
    mup_d_base, mm_mode, use_f16c_adamw, threads = struct.unpack_from(
        "<4I", raw, spec_off + 328
    )
    (seed,) = struct.unpack_from("<Q", raw, spec_off + 344)
    hdr_size = spec_off + 352
    expected_bytes = hdr_size + n_params * 4
    assert len(raw) == expected_bytes, (
        f"size mismatch: got {len(raw)}, expected {expected_bytes} (hdr={hdr_size}, n={n_params})"
    )
    weights = np.frombuffer(raw, dtype=np.float32, count=n_params, offset=hdr_size).copy()
    spec = {
        "vocab": vocab,
        "width": width,
        "heads": heads,
        "kvheads": kvheads,
        "layers": layers,
        "ff": ff,
        "layer_mixer": layer_mixer,
        "rope_base": rope_base,
        "rms_eps": rms_eps,
        "feat_dim": feat_dim,
        "tied": tied,
        "n_params": n_params,
        "seed": seed,
    }
    return spec, weights


def slice_b0_gqa_tensors(spec: dict, weights: np.ndarray) -> dict[str, np.ndarray]:
    V = spec["vocab"]
    D = spec["width"]
    H = spec["heads"]
    HKV = spec["kvheads"]
    dh = D // H
    L = spec["layers"]
    FF = spec["ff"]
    assert all(m == 0 for m in spec["layer_mixer"]), "Expected pure B0_GQA (all AMIX_GQA=0)"
    assert spec["feat_dim"] == 0

    tensors: dict[str, np.ndarray] = {}
    cur = 0

    def take(name: str, shape: tuple[int, ...]):
        nonlocal cur
        n = int(np.prod(shape))
        arr = weights[cur : cur + n].reshape(shape).copy()
        cur += n
        tensors[name] = arr

    take("embed", (V, D))
    for l in range(L):
        take(f"L{l}.norm1", (D,))
        take(f"L{l}.wq", (H * dh, D))
        take(f"L{l}.wk", (HKV * dh, D))
        take(f"L{l}.wv", (HKV * dh, D))
        take(f"L{l}.wo", (D, D))
        take(f"L{l}.norm2", (D,))
        take(f"L{l}.wgate", (FF, D))
        take(f"L{l}.wup", (FF, D))
        take(f"L{l}.wdown", (D, FF))
    take("final_norm", (D,))
    if spec["tied"]:
        tensors["lm_head"] = tensors["embed"].copy()
    else:
        take("lm_head", (V, D))
    assert cur == spec["n_params"], f"cursor {cur} != n_params {spec['n_params']}"
    return tensors


def build_onnx_b0_gqa_kv(spec: dict, tensors: dict[str, np.ndarray], onnx_path: Path):
    """Build exact opset-18 dynamic-T stateful-ready KV-cache ONNX graph for B0_GQA."""
    V = spec["vocab"]
    D = spec["width"]
    H = spec["heads"]
    HKV = spec["kvheads"]
    dh = D // H
    half = dh // 2
    grp = H // HKV
    L = spec["layers"]
    FF = spec["ff"]
    eps = float(spec["rms_eps"])
    scale = float(1.0 / math.sqrt(dh))

    inits = []
    nodes = []

    def add_init(name: str, arr: np.ndarray):
        inits.append(numpy_helper.from_array(arr, name=name))

    add_init("W_embed", tensors["embed"].astype(np.float32))
    add_init("W_final_norm", tensors["final_norm"].astype(np.float32))
    add_init("W_lm_head_T", np.ascontiguousarray(tensors["lm_head"].T, dtype=np.float32))
    add_init("c_eps", np.array([eps], dtype=np.float32))
    add_init("c_scale", np.array([scale], dtype=np.float32))
    add_init("c_axes_last", np.array([-1], dtype=np.int64))
    add_init("c_split_half", np.array([half, half], dtype=np.int64))
    add_init("c_shape_q", np.array([1, -1, H, dh], dtype=np.int64))
    add_init("c_shape_kv", np.array([1, -1, HKV, dh], dtype=np.int64))
    add_init("c_shape_flat", np.array([1, -1, D], dtype=np.int64))
    add_init("c_unsq_axis2", np.array([2], dtype=np.int64))
    add_init("c_tile_gqa", np.array([1, 1, grp, 1, 1], dtype=np.int64))
    add_init("c_shape_gqa", np.array([1, H, -1, dh], dtype=np.int64))

    inputs = [
        helper.make_tensor_value_info("input_ids", TensorProto.INT64, [1, "T_cur"]),
        helper.make_tensor_value_info("cos", TensorProto.FLOAT, [1, 1, "T_cur", half]),
        helper.make_tensor_value_info("sin", TensorProto.FLOAT, [1, 1, "T_cur", half]),
        helper.make_tensor_value_info("attn_mask", TensorProto.FLOAT, [1, 1, "T_cur", "T_tot"]),
    ]
    outputs = [
        helper.make_tensor_value_info("logits", TensorProto.FLOAT, [1, "T_cur", V]),
    ]
    for l in range(L):
        inputs.append(
            helper.make_tensor_value_info(f"past_k_{l}", TensorProto.FLOAT, [1, HKV, "T_past", dh])
        )
        inputs.append(
            helper.make_tensor_value_info(f"past_v_{l}", TensorProto.FLOAT, [1, HKV, "T_past", dh])
        )
        outputs.append(
            helper.make_tensor_value_info(f"present_k_{l}", TensorProto.FLOAT, [1, HKV, "T_tot", dh])
        )
        outputs.append(
            helper.make_tensor_value_info(f"present_v_{l}", TensorProto.FLOAT, [1, HKV, "T_tot", dh])
        )

    def add_rmsnorm(pfx: str, x_name: str, w_name: str, out_name: str):
        nodes.append(helper.make_node("Mul", [x_name, x_name], [f"{pfx}_sq"]))
        nodes.append(
            helper.make_node("ReduceMean", [f"{pfx}_sq", "c_axes_last"], [f"{pfx}_ms"], keepdims=1)
        )
        nodes.append(helper.make_node("Add", [f"{pfx}_ms", "c_eps"], [f"{pfx}_mse"]))
        nodes.append(helper.make_node("Sqrt", [f"{pfx}_mse"], [f"{pfx}_rms"]))
        nodes.append(helper.make_node("Div", [x_name, f"{pfx}_rms"], [f"{pfx}_xn"]))
        nodes.append(helper.make_node("Mul", [f"{pfx}_xn", w_name], [out_name]))

    def add_rope(pfx: str, x_name: str, out_name: str):
        nodes.append(
            helper.make_node("Split", [x_name, "c_split_half"], [f"{pfx}_x1", f"{pfx}_x2"], axis=-1)
        )
        nodes.append(helper.make_node("Mul", [f"{pfx}_x1", "cos"], [f"{pfx}_x1c"]))
        nodes.append(helper.make_node("Mul", [f"{pfx}_x2", "sin"], [f"{pfx}_x2s"]))
        nodes.append(helper.make_node("Sub", [f"{pfx}_x1c", f"{pfx}_x2s"], [f"{pfx}_y1"]))
        nodes.append(helper.make_node("Mul", [f"{pfx}_x2", "cos"], [f"{pfx}_x2c"]))
        nodes.append(helper.make_node("Mul", [f"{pfx}_x1", "sin"], [f"{pfx}_x1s"]))
        nodes.append(helper.make_node("Add", [f"{pfx}_x2c", f"{pfx}_x1s"], [f"{pfx}_y2"]))
        nodes.append(helper.make_node("Concat", [f"{pfx}_y1", f"{pfx}_y2"], [out_name], axis=-1))

    # Embedding gather
    nodes.append(helper.make_node("Gather", ["W_embed", "input_ids"], ["x_0"], axis=0))
    cur_x = "x_0"

    for l in range(L):
        pfx = f"L{l}"
        add_init(f"{pfx}_norm1", tensors[f"L{l}.norm1"].astype(np.float32))
        add_init(f"{pfx}_wq_T", np.ascontiguousarray(tensors[f"L{l}.wq"].T, dtype=np.float32))
        add_init(f"{pfx}_wk_T", np.ascontiguousarray(tensors[f"L{l}.wk"].T, dtype=np.float32))
        add_init(f"{pfx}_wv_T", np.ascontiguousarray(tensors[f"L{l}.wv"].T, dtype=np.float32))
        add_init(f"{pfx}_wo_T", np.ascontiguousarray(tensors[f"L{l}.wo"].T, dtype=np.float32))
        add_init(f"{pfx}_norm2", tensors[f"L{l}.norm2"].astype(np.float32))
        add_init(f"{pfx}_wgate_T", np.ascontiguousarray(tensors[f"L{l}.wgate"].T, dtype=np.float32))
        add_init(f"{pfx}_wup_T", np.ascontiguousarray(tensors[f"L{l}.wup"].T, dtype=np.float32))
        add_init(f"{pfx}_wdown_T", np.ascontiguousarray(tensors[f"L{l}.wdown"].T, dtype=np.float32))

        add_rmsnorm(f"{pfx}_rn1", cur_x, f"{pfx}_norm1", f"{pfx}_n1")
        nodes.append(helper.make_node("MatMul", [f"{pfx}_n1", f"{pfx}_wq_T"], [f"{pfx}_q_lin"]))
        nodes.append(helper.make_node("MatMul", [f"{pfx}_n1", f"{pfx}_wk_T"], [f"{pfx}_k_lin"]))
        nodes.append(helper.make_node("MatMul", [f"{pfx}_n1", f"{pfx}_wv_T"], [f"{pfx}_v_lin"]))

        nodes.append(helper.make_node("Reshape", [f"{pfx}_q_lin", "c_shape_q"], [f"{pfx}_q_r"]))
        nodes.append(helper.make_node("Transpose", [f"{pfx}_q_r"], [f"{pfx}_q_t"], perm=[0, 2, 1, 3]))
        nodes.append(helper.make_node("Reshape", [f"{pfx}_k_lin", "c_shape_kv"], [f"{pfx}_k_r"]))
        nodes.append(helper.make_node("Transpose", [f"{pfx}_k_r"], [f"{pfx}_k_t"], perm=[0, 2, 1, 3]))
        nodes.append(helper.make_node("Reshape", [f"{pfx}_v_lin", "c_shape_kv"], [f"{pfx}_v_r"]))
        nodes.append(helper.make_node("Transpose", [f"{pfx}_v_r"], [f"{pfx}_v_t"], perm=[0, 2, 1, 3]))

        add_rope(f"{pfx}_rq", f"{pfx}_q_t", f"{pfx}_q_rope")
        add_rope(f"{pfx}_rk", f"{pfx}_k_t", f"{pfx}_k_rope")

        # KV cache append
        nodes.append(helper.make_node("Concat", [f"past_k_{l}", f"{pfx}_k_rope"], [f"present_k_{l}"], axis=2))
        nodes.append(helper.make_node("Concat", [f"past_v_{l}", f"{pfx}_v_t"], [f"present_v_{l}"], axis=2))

        # GQA head repeat (2 -> 4)
        if grp > 1:
            nodes.append(helper.make_node("Unsqueeze", [f"present_k_{l}", "c_unsq_axis2"], [f"{pfx}_ku"]))
            nodes.append(helper.make_node("Tile", [f"{pfx}_ku", "c_tile_gqa"], [f"{pfx}_ktile"]))
            nodes.append(helper.make_node("Reshape", [f"{pfx}_ktile", "c_shape_gqa"], [f"{pfx}_k_exp"]))
            nodes.append(helper.make_node("Unsqueeze", [f"present_v_{l}", "c_unsq_axis2"], [f"{pfx}_vu"]))
            nodes.append(helper.make_node("Tile", [f"{pfx}_vu", "c_tile_gqa"], [f"{pfx}_vtile"]))
            nodes.append(helper.make_node("Reshape", [f"{pfx}_vtile", "c_shape_gqa"], [f"{pfx}_v_exp"]))
            k_att, v_att = f"{pfx}_k_exp", f"{pfx}_v_exp"
        else:
            k_att, v_att = f"present_k_{l}", f"present_v_{l}"

        # Scaled dot-product attention
        nodes.append(helper.make_node("Transpose", [k_att], [f"{pfx}_k_att_T"], perm=[0, 1, 3, 2]))
        nodes.append(helper.make_node("MatMul", [f"{pfx}_q_rope", f"{pfx}_k_att_T"], [f"{pfx}_qk"]))
        nodes.append(helper.make_node("Mul", [f"{pfx}_qk", "c_scale"], [f"{pfx}_qks"]))
        nodes.append(helper.make_node("Add", [f"{pfx}_qks", "attn_mask"], [f"{pfx}_qkm"]))
        nodes.append(helper.make_node("Softmax", [f"{pfx}_qkm"], [f"{pfx}_probs"], axis=-1))
        nodes.append(helper.make_node("MatMul", [f"{pfx}_probs", v_att], [f"{pfx}_att"]))
        nodes.append(helper.make_node("Transpose", [f"{pfx}_att"], [f"{pfx}_att_t"], perm=[0, 2, 1, 3]))
        nodes.append(helper.make_node("Reshape", [f"{pfx}_att_t", "c_shape_flat"], [f"{pfx}_ctx"]))

        nodes.append(helper.make_node("MatMul", [f"{pfx}_ctx", f"{pfx}_wo_T"], [f"{pfx}_o"]))
        nodes.append(helper.make_node("Add", [cur_x, f"{pfx}_o"], [f"{pfx}_x_mid"]))

        # SwiGLU FFN
        add_rmsnorm(f"{pfx}_rn2", f"{pfx}_x_mid", f"{pfx}_norm2", f"{pfx}_n2")
        nodes.append(helper.make_node("MatMul", [f"{pfx}_n2", f"{pfx}_wgate_T"], [f"{pfx}_gate"]))
        nodes.append(helper.make_node("MatMul", [f"{pfx}_n2", f"{pfx}_wup_T"], [f"{pfx}_up"]))
        nodes.append(helper.make_node("Sigmoid", [f"{pfx}_gate"], [f"{pfx}_gsig"]))
        nodes.append(helper.make_node("Mul", [f"{pfx}_gate", f"{pfx}_gsig"], [f"{pfx}_silu"]))
        nodes.append(helper.make_node("Mul", [f"{pfx}_silu", f"{pfx}_up"], [f"{pfx}_h"]))
        nodes.append(helper.make_node("MatMul", [f"{pfx}_h", f"{pfx}_wdown_T"], [f"{pfx}_ff_out"]))
        next_x = f"x_{l + 1}"
        nodes.append(helper.make_node("Add", [f"{pfx}_x_mid", f"{pfx}_ff_out"], [next_x]))
        cur_x = next_x

    add_rmsnorm("final_rn", cur_x, "W_final_norm", "x_final")
    nodes.append(helper.make_node("MatMul", ["x_final", "W_lm_head_T"], ["logits"]))

    graph = helper.make_graph(nodes, "B0_GQA_L1_DecodeKV", inputs, outputs, initializer=inits)
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 18)])
    model.ir_version = 10
    onnx.checker.check_model(model)
    onnx.save(model, str(onnx_path))


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    spec, weights = parse_amixckpt(CKPT_PATH)
    tensors = slice_b0_gqa_tensors(spec, weights)

    # Save flat raw binary weights + JSON meta for ggml v1.2.0
    bin_path = OUT_DIR / "b0_gqa_l1_weights.bin"
    meta_path = OUT_DIR / "b0_gqa_l1_meta.json"
    weights.astype(np.float32).tofile(bin_path)
    meta_path.write_text(json.dumps(spec, indent=2) + "\n")

    # Save ONNX opset-18 KV-cache graph
    onnx_path = OUT_DIR / "b0_gqa_l1_decode_kv.onnx"
    build_onnx_b0_gqa_kv(spec, tensors, onnx_path)

    print(
        f"Exported B0_GQA L1 ({spec['n_params']:,} params, L={spec['layers']}, D={spec['width']}, "
        f"H={spec['heads']}, HKV={spec['kvheads']}, FF={spec['ff']}, V={spec['vocab']}, tied={spec['tied']})\n"
        f"  raw weights: {bin_path} ({bin_path.stat().st_size / 1e6:.2f} MB)\n"
        f"  ONNX model:  {onnx_path} ({onnx_path.stat().st_size / 1e6:.2f} MB)"
    )


if __name__ == "__main__":
    main()
