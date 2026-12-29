#!/usr/bin/env python3
"""Export trained BCIR B0_GQA L1 checkpoint directly to OpenVINO Native IR
(.xml/.bin) using the exact optimum-intel / OpenVINO GenAI StatefulSDPA pattern:
  Gather(past_k, beam_idx, axis=0) -> Concat(axis=2) -> Unsqueeze -> Broadcast
  -> Reshape -> ov::opset13::scaled_dot_product_attention
Verified against cm.get_runtime_model() to fuse into 6x native AVX2
ScaledDotProductAttention nodes with in-place stateful KV cache!
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import openvino as ov
from openvino import opset13 as ops

from export_b0_gqa_for_track2 import CKPT_PATH, OUT_DIR, parse_amixckpt, slice_b0_gqa_tensors


def build_ov_sdpa_model(spec: dict, tensors: dict[str, np.ndarray], xml_path: Path):
    D = spec["width"]
    H = spec["heads"]
    HKV = spec["kvheads"]
    dh = D // H
    half = dh // 2
    L = spec["layers"]
    eps = float(spec["rms_eps"])
    grp = H // HKV

    # Dynamic batch (-1) + beam_idx required by OpenVINO 2026.5.1 StatefulSDPA matcher
    p_ids = ops.parameter(ov.PartialShape([-1, -1]), ov.Type.i64, name="input_ids")
    p_cos = ops.parameter(ov.PartialShape([1, 1, -1, half]), ov.Type.f32, name="cos")
    p_sin = ops.parameter(ov.PartialShape([1, 1, -1, half]), ov.Type.f32, name="sin")
    p_mask = ops.parameter(ov.PartialShape([-1, 1, -1, -1]), ov.Type.f32, name="attn_mask")
    p_beam = ops.parameter(ov.PartialShape([-1]), ov.Type.i32, name="beam_idx")

    params = [p_ids, p_cos, p_sin, p_mask, p_beam]
    past_ks = []
    past_vs = []
    for l in range(L):
        pk = ops.parameter(ov.PartialShape([-1, HKV, -1, dh]), ov.Type.f32, name=f"past_k_{l}")
        pv = ops.parameter(ov.PartialShape([-1, HKV, -1, dh]), ov.Type.f32, name=f"past_v_{l}")
        params.extend([pk, pv])
        past_ks.append(pk)
        past_vs.append(pv)

    def c_f32(arr: np.ndarray, name: str):
        return ops.constant(np.ascontiguousarray(arr, dtype=np.float32), name=name)

    def c_i64(vals, name: str):
        return ops.constant(np.asarray(vals, dtype=np.int64), name=name)

    c_eps = c_f32(np.array(eps, dtype=np.float32), "rms_eps")
    c_ax_last = c_i64([-1], "ax_last")
    c_perm_0213 = c_i64([0, 2, 1, 3], "perm_0213")
    c_zero = c_i64([0], "zero")
    c_half = c_i64([half], "half")
    c_dh = c_i64([dh], "dh")
    c_one = c_i64([1], "one")
    c_ax3 = c_i64([3], "ax3")
    c_ax0 = c_i64(0, "ax0")

    def rmsnorm(x, w_arr: np.ndarray, prefix: str):
        sq = ops.multiply(x, x, name=f"{prefix}_sq")
        mean = ops.reduce_mean(sq, c_ax_last, keep_dims=True, name=f"{prefix}_mean")
        inv = ops.divide(
            c_f32(np.array(1.0, dtype=np.float32), f"{prefix}_one"),
            ops.sqrt(ops.add(mean, c_eps), name=f"{prefix}_sqrt"),
            name=f"{prefix}_inv",
        )
        return ops.multiply(ops.multiply(x, inv), c_f32(w_arr, f"{prefix}_w"), name=f"{prefix}_out")

    def apply_rope(x, prefix: str):
        x1 = ops.slice(x, c_zero, c_half, c_one, c_ax3, name=f"{prefix}_x1")
        x2 = ops.slice(x, c_half, c_dh, c_one, c_ax3, name=f"{prefix}_x2")
        y1 = ops.subtract(ops.multiply(x1, p_cos), ops.multiply(x2, p_sin), name=f"{prefix}_y1")
        y2 = ops.add(ops.multiply(x2, p_cos), ops.multiply(x1, p_sin), name=f"{prefix}_y2")
        return ops.concat([y1, y2], axis=-1, name=f"{prefix}_rope")

    def repeat_kv_bcast(x, prefix: str):
        if grp == 1:
            return x
        u = ops.unsqueeze(x, c_i64([2], f"{prefix}_uax"))
        b = ops.broadcast(u, c_i64([1, 1, grp, 1, 1], f"{prefix}_bsh"), broadcast_spec="BIDIRECTIONAL")
        return ops.reshape(b, c_i64([0, H, -1, dh], f"{prefix}_rsh"), special_zero=True)

    w_emb = c_f32(tensors["embed"], "embed_w")
    x = ops.gather(w_emb, p_ids, c_ax0, name="embed")

    results = []
    present_nodes = []
    for l in range(L):
        n1 = rmsnorm(x, tensors[f"L{l}.norm1"], f"L{l}_n1")
        q = ops.matmul(n1, c_f32(tensors[f"L{l}.wq"], f"L{l}_wq"), transpose_a=False, transpose_b=True)
        k = ops.matmul(n1, c_f32(tensors[f"L{l}.wk"], f"L{l}_wk"), transpose_a=False, transpose_b=True)
        v = ops.matmul(n1, c_f32(tensors[f"L{l}.wv"], f"L{l}_wv"), transpose_a=False, transpose_b=True)

        q = ops.transpose(ops.reshape(q, c_i64([0, -1, H, dh], f"L{l}_qr"), True), c_perm_0213)
        k = ops.transpose(ops.reshape(k, c_i64([0, -1, HKV, dh], f"L{l}_kr"), True), c_perm_0213)
        v = ops.transpose(ops.reshape(v, c_i64([0, -1, HKV, dh], f"L{l}_vr"), True), c_perm_0213)

        q = apply_rope(q, f"L{l}_q")
        k = apply_rope(k, f"L{l}_k")

        # Gather(beam_idx) -> Concat -> Unsqueeze -> Broadcast -> Reshape -> SDPA (exact OpenVINO StatefulSDPA!)
        pk_g = ops.gather(past_ks[l], p_beam, c_ax0, name=f"L{l}_pk_beam")
        pv_g = ops.gather(past_vs[l], p_beam, c_ax0, name=f"L{l}_pv_beam")
        k_full = ops.concat([pk_g, k], axis=2, name=f"present_k_{l}_node")
        v_full = ops.concat([pv_g, v], axis=2, name=f"present_v_{l}_node")
        k_full.output(0).set_names({f"present_k_{l}"})
        v_full.output(0).set_names({f"present_v_{l}"})
        present_nodes.extend([k_full, v_full])

        k_exp = repeat_kv_bcast(k_full, f"L{l}_k")
        v_exp = repeat_kv_bcast(v_full, f"L{l}_v")

        # Note: OpenVINO opset13 default scale is 1/sqrt(dh) == 1/8.0 exactly matching BCIR!
        ctx = ops.scaled_dot_product_attention(q, k_exp, v_exp, p_mask, causal=False, name=f"L{l}_sdpa")
        ctx = ops.reshape(ops.transpose(ctx, c_perm_0213), c_i64([0, -1, D], f"L{l}_cr"), True)
        x = ops.add(x, ops.matmul(ctx, c_f32(tensors[f"L{l}.wo"], f"L{l}_wo"), False, True))

        n2 = rmsnorm(x, tensors[f"L{l}.norm2"], f"L{l}_n2")
        gate = ops.matmul(n2, c_f32(tensors[f"L{l}.wgate"], f"L{l}_wg"), False, True)
        up = ops.matmul(n2, c_f32(tensors[f"L{l}.wup"], f"L{l}_wu"), False, True)
        h = ops.multiply(ops.swish(gate), up)
        x = ops.add(x, ops.matmul(h, c_f32(tensors[f"L{l}.wdown"], f"L{l}_wd"), False, True))

    xf = rmsnorm(x, tensors["final_norm"], "final_n")
    logits = ops.matmul(xf, c_f32(tensors["lm_head"], "lm_head_w"), False, True, name="logits_mm")
    logits.output(0).set_names({"logits"})

    results.append(ops.result(logits, name="logits_res"))
    for idx_l in range(L):
        results.append(ops.result(present_nodes[2 * idx_l], name=f"res_pk_{idx_l}"))
        results.append(ops.result(present_nodes[2 * idx_l + 1], name=f"res_pv_{idx_l}"))

    model = ov.Model(results, params, "bcir_b0_gqa_l1_ov_sdpa")
    ov.save_model(model, str(xml_path), compress_to_fp16=False)
    print(f"Saved OpenVINO Native StatefulSDPA IR: {xml_path}")

    from openvino._pyopenvino.passes import Manager, MakeStateful

    core = ov.Core()
    m2 = core.read_model(str(xml_path))
    pairs = {f"past_k_{l}": f"present_k_{l}" for l in range(L)}
    pairs.update({f"past_v_{l}": f"present_v_{l}" for l in range(L)})
    pm = Manager()
    pm.register_pass(MakeStateful(pairs))
    pm.run_passes(m2)
    cm = core.compile_model(
        m2,
        "CPU",
        {
            "INFERENCE_PRECISION_HINT": "f32",
            "KV_CACHE_PRECISION": "f32",
            "NUM_STREAMS": "1",
            "INFERENCE_NUM_THREADS": "2",
        },
    )
    rm = cm.get_runtime_model()
    lt = {}
    for op in rm.get_ordered_ops():
        info = op.get_rt_info()
        t = str(info["layerType"].value) if "layerType" in info else op.get_type_name()
        lt[t] = lt.get(t, 0) + 1
    print("Compiled StatefulSDPA layerTypes:", sorted(lt.items()))
    assert lt.get("ScaledDotProductAttention", 0) == L, f"Expected {L} fused SDPA ops, got {lt}"


def main():
    spec, weights = parse_amixckpt(CKPT_PATH)
    tensors = slice_b0_gqa_tensors(spec, weights)
    build_ov_sdpa_model(spec, tensors, OUT_DIR / "b0_gqa_l1_ov_sdpa.xml")


if __name__ == "__main__":
    main()
