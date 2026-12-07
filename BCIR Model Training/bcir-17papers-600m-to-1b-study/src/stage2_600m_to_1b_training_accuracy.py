"""Stage 2: Full-Scale 600M -> 800M -> 1.02B Live Training, Accuracy, Coherence,
Long-Context Extrapolation (SSMax+MTA+LM2), Soup-of-Experts (M4 800M), Minitron
Structured Pruning + KL Distillation (M5 1.01B -> M6 600M), and Smaller-Weaker-
Yet-Better FLOP-Matched Sampling (M2 600M WC vs M5 1.01B SE) on the Real ~101 MiB
4-Domain GPT Data + BCIR Corpus.
"""

from __future__ import annotations

import array
import ctypes
import gc
import math
import time
from pathlib import Path

from common_17p import (
    RESULTS_DIR,
    EvalReport,
    Stats,
    StepReport,
    TrainPolicy,
    get_full_scale_specs,
    load_lib,
    save_json,
)

CORPUS_CACHE = Path("/tmp/bcir_17p_corpus")
OOC_DIR = Path("/tmp/bcir_17p_ooc")
DOMAINS = (
    "D0_bcir_ir_spec",
    "D1_gpt_ai_math_systems",
    "D2_gpt_science_strategy",
    "D3_gpt_narrative_dialogue",
)


def load_btks(path: Path) -> array.array:
    raw = path.read_bytes()
    assert raw[:4] == b"BTKS"
    arr = array.array("H")
    arr.frombytes(raw[64:])
    return arr


def slice_window(toks: array.array, offset: int, seq_len: int) -> tuple[ctypes.Array, ctypes.Array]:
    n = len(toks)
    start = offset % max(1, n - seq_len - 2)
    x = (ctypes.c_uint32 * seq_len)(*[int(toks[start + i]) for i in range(seq_len)])
    y = (ctypes.c_uint32 * seq_len)(*[int(toks[start + i + 1]) for i in range(seq_len)])
    return x, y


def decode_tokens(lib: ctypes.CDLL, tok_json: bytes, ids: list[int]) -> str:
    arr = (ctypes.c_uint32 * len(ids))(*ids)
    out = ctypes.create_string_buffer(max(64, len(ids) * 16))
    out_len = ctypes.c_size_t(0)
    ms = ctypes.c_double(0.0)
    rc = lib.bcir_17p_bpe_decode(
        tok_json, len(tok_json), arr, len(ids), out, len(out),
        ctypes.byref(out_len), ctypes.byref(ms),
    )
    if rc != 0:
        return ""
    return out.raw[: out_len.value].decode("utf-8", errors="replace")


def trigram_diversity(ids: list[int]) -> float:
    if len(ids) < 3:
        return 1.0
    tris = [(ids[i], ids[i + 1], ids[i + 2]) for i in range(len(ids) - 2)]
    return len(set(tris)) / len(tris)


def evaluate_model_full(
    lib: ctypes.CDLL,
    m: int,
    val_shards: dict[str, array.array],
    tok_json: bytes,
    seq_in: int = 128,
    seq_extrap: int = 384,
) -> dict[str, object]:
    dom_ce: dict[str, float] = {}
    dom_ppl: dict[str, float] = {}
    dom_extrap_ce: dict[str, float] = {}
    top1s: list[float] = []
    top5s: list[float] = []
    mtp_accs: list[float] = []
    cvs: list[float] = []
    k1s: list[float] = []

    for di, dom in enumerate(DOMAINS):
        vx, vy = slice_window(val_shards[dom], 256 + di * 1024, seq_in)
        er = EvalReport()
        assert lib.bcir_17p_eval(m, vx, vy, seq_in, 0.12, None, ctypes.byref(er)) == 0
        dom_ce[dom] = round(er.ce, 4)
        dom_ppl[dom] = round(er.ppl, 2)
        top1s.append(er.top1_acc)
        top5s.append(er.top5_acc)
        mtp_accs.append(er.mtp_accept_avg)
        cvs.append(er.expert_load_cv)
        k1s.append(er.k1_skip_frac)

        ex, ey = slice_window(val_shards[dom], 512 + di * 1024, seq_extrap)
        ee = EvalReport()
        assert lib.bcir_17p_eval(m, ex, ey, seq_extrap, 0.12, None, ctypes.byref(ee)) == 0
        dom_extrap_ce[dom] = round(ee.ce, 4)

    # Real continuation coherence probe on unseen D1 technical prompt
    px, _ = slice_window(val_shards["D1_gpt_ai_math_systems"], 1024, 16)
    gen_out = (ctypes.c_uint32 * 12)()
    gen_nll = ctypes.c_double(0.0)
    gen_ms = ctypes.c_double(0.0)
    assert lib.bcir_17p_generate_sample(
        m, px, 16, 12, 0.7, 202612, gen_out, ctypes.byref(gen_nll), ctypes.byref(gen_ms)
    ) == 0
    gen_ids = [int(gen_out[i]) for i in range(12)]
    prompt_txt = decode_tokens(lib, tok_json, [int(px[i]) for i in range(16)])
    cont_txt = decode_tokens(lib, tok_json, gen_ids)

    macro_ce = sum(dom_ce.values()) / len(DOMAINS)
    macro_extrap = sum(dom_extrap_ce.values()) / len(DOMAINS)
    return {
        "val_macro_ce_128": round(macro_ce, 4),
        "val_macro_ppl_128": round(math.exp(min(macro_ce, 50.0)), 2),
        "val_extrap_ce_384": round(macro_extrap, 4),
        "extrap_drift_384_minus_128": round(macro_extrap - macro_ce, 4),
        "val_top1_pct": round(100.0 * sum(top1s) / len(top1s), 2),
        "val_top5_pct": round(100.0 * sum(top5s) / len(top5s), 2),
        "mtp_accept_avg": round(sum(mtp_accs) / len(mtp_accs), 3),
        "k1_skip_pct": round(100.0 * sum(k1s) / len(k1s), 2),
        "expert_load_cv": round(sum(cvs) / len(cvs), 4),
        "per_domain_ce": dom_ce,
        "per_domain_ppl": dom_ppl,
        "per_domain_extrap_ce_384": dom_extrap_ce,
        "coherence_sample": {
            "prompt": prompt_txt[:140],
            "continuation": cont_txt[:180],
            "gen_mean_nll": round(gen_nll.value, 4),
            "trigram_diversity": round(trigram_diversity(gen_ids), 4),
        },
    }


def train_full_model(
    lib: ctypes.CDLL,
    name: str,
    sp: ctypes.Structure,
    train_shards: dict[str, array.array],
    val_shards: dict[str, array.array],
    tok_json: bytes,
    *,
    steps: int = 12,
    seq_len: int = 128,
    lr: float = 1.6e-3,
    use_sgg: int = 1,
    use_curriculum: bool = True,
    keep_model: bool = False,
) -> tuple[dict[str, object], int | None]:
    OOC_DIR.mkdir(parents=True, exist_ok=True)
    ooc_path = OOC_DIR / f"{name}.ooc"
    ooc_bytes = str(ooc_path).encode("utf-8")

    # Always use Out-of-Core layer-streamed AdaBF16+SGG for 600M..1.02B so peak RSS <= 3.5 GiB!
    t_init = time.perf_counter()
    m = lib.bcir_17p_model_create(ctypes.byref(sp), 0, ooc_bytes)
    assert m, f"Failed creating {name}"
    init_s = time.perf_counter() - t_init

    st = Stats()
    lib.bcir_17p_model_get_stats(m, ctypes.byref(st))

    # Pre-training (step 0) baseline Val CE on D1 to prove real learning delta
    v0x, v0y = slice_window(val_shards["D1_gpt_ai_math_systems"], 256, seq_len)
    e0 = EvalReport()
    lib.bcir_17p_eval(m, v0x, v0y, seq_len, 0.12, None, ctypes.byref(e0))

    pol = TrainPolicy()
    pol.lr = lr
    pol.weight_decay = 0.01
    pol.grad_clip = 1.0
    pol.aux_bias_lr = 0.002
    pol.dynamic_k_margin = 0.12
    pol.mtp_loss_weight = 0.30 if sp.mtp_heads > 1 else 0.0
    pol.use_sgg = use_sgg
    pol.use_sparse_opt = 1
    pol.ooc_opt_mode = 1
    pol.ooc_path = ooc_bytes

    step_logs: list[dict[str, float]] = []
    t_tr0 = time.perf_counter()
    for step in range(steps):
        if use_curriculum:
            if step < int(steps * 0.65):
                dom = DOMAINS[step % 4]
                pol.lr = lr
            else:
                dom = DOMAINS[0] if (step % 2 == 0) else DOMAINS[1]
                pol.lr = lr * 0.65
        else:
            dom = DOMAINS[step % 4]
            pol.lr = lr * (1.0 - 0.35 * (step / max(1, steps)))
        pol.step_index = step
        x, y = slice_window(train_shards[dom], step * seq_len * 11 + 17, seq_len)
        sr = StepReport()
        assert lib.bcir_17p_train_step(m, x, y, seq_len, ctypes.byref(pol), ctypes.byref(sr)) == 0
        assert sr.n_nonfinite == 0, f"Non-finite in {name} step {step}"
        step_logs.append({
            "step": step + 1,
            "domain": dom,
            "ntp_loss": round(sr.ntp_loss, 4),
            "mtp_loss": round(sr.mtp_loss, 4),
            "tok_per_s": round(sr.tok_per_s, 2),
            "fwd_bwd_ms": round(sr.fwd_bwd_ms, 1),
            "opt_ms": round(sr.opt_ms, 1),
            "ooc_io_ms": round(sr.ooc_io_ms, 1),
            "sparse_skip_pct": round(100.0 * sr.sparse_skip_frac, 1),
            "sgg_scale": round(sr.sgg_mean_scale, 3),
            "peak_rss_mib": round(sr.peak_rss_mib, 1),
        })
    train_s = time.perf_counter() - t_tr0

    eval_res = evaluate_model_full(lib, m, val_shards, tok_json, seq_in=seq_len, seq_extrap=384)
    mean_tok_s = sum(s["tok_per_s"] for s in step_logs) / len(step_logs)
    mean_ooc_ms = sum(s["ooc_io_ms"] for s in step_logs) / len(step_logs)
    mean_opt_ms = sum(s["opt_ms"] for s in step_logs) / len(step_logs)
    mean_sparse_skip = sum(s["sparse_skip_pct"] for s in step_logs) / len(step_logs)
    cur_rss = lib.bcir_17p_current_rss_mib()
    peak_rss = lib.bcir_17p_peak_rss_mib()

    summary = {
        "name": name,
        "total_params_m": round(st.total_params / 1e6, 3),
        "active_k2_m": round(st.active_params_k2 / 1e6, 3),
        "active_k1_m": round(st.active_params_k1 / 1e6, 3),
        "model_ram_mib": round(st.model_ram_bytes / 1048576.0, 1),
        "opt_ram_slab_mib": round(st.opt_ram_bytes / 1048576.0, 1),
        "init_s": round(init_s, 2),
        "train_steps": steps,
        "train_tokens": steps * seq_len,
        "train_wall_s": round(train_s, 2),
        "mean_train_tok_s": round(mean_tok_s, 2),
        "mean_opt_ms": round(mean_opt_ms, 1),
        "mean_ooc_io_ms": round(mean_ooc_ms, 1),
        "mean_sparse_skip_pct": round(mean_sparse_skip, 1),
        "step0_d1_ce": round(e0.ce, 4),
        "final_train_ntp_loss": step_logs[-1]["ntp_loss"],
        "current_rss_mib": round(cur_rss, 1),
        "peak_rss_mib": round(peak_rss, 1),
        "eval": eval_res,
        "step_logs": step_logs,
    }
    print(
        f"  {name:24s} ({st.total_params/1e6:6.1f}M): CE0={e0.ce:.3f} -> ValCE={eval_res['val_macro_ce_128']:.4f} "
        f"(PPL={eval_res['val_macro_ppl_128']:.1f}) | CE384={eval_res['val_extrap_ce_384']:.4f} "
        f"| Top1={eval_res['val_top1_pct']:5.2f}% | MTP={eval_res['mtp_accept_avg']:.2f}x "
        f"| {mean_tok_s:5.1f} tok/s | RSS={cur_rss:.0f}/{peak_rss:.0f} MiB"
    )

    if not keep_model:
        lib.bcir_17p_model_destroy(m)
        ooc_path.unlink(missing_ok=True)
        gc.collect()
        return summary, None
    return summary, m


def main() -> None:
    import argparse
    import json

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--part",
        default="all",
        choices=["all", "m1", "m2", "m3", "m4", "m4_soup", "m5", "m5_eval_se", "m6", "merge"],
    )
    args = parser.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    OOC_DIR.mkdir(parents=True, exist_ok=True)
    parts_dir = OOC_DIR / "stage2_parts"
    parts_dir.mkdir(parents=True, exist_ok=True)

    def save_part(tag: str, data: dict) -> None:
        save_json(parts_dir / f"{tag}.json", data)

    def load_part(tag: str) -> dict:
        return json.loads((parts_dir / f"{tag}.json").read_text(encoding="utf-8"))

    lib = load_lib(force=False)
    tok_json = (CORPUS_CACHE / "tokenizer_v8192.json").read_bytes()
    train_shards = {d: load_btks(CORPUS_CACHE / f"{d}_train.btks") for d in DOMAINS}
    val_shards = {d: load_btks(CORPUS_CACHE / f"{d}_val.btks") for d in DOMAINS}
    specs = get_full_scale_specs(vocab=8192, threads=2)

    want = {args.part} if args.part != "all" else {
        "m1", "m2", "m3", "m4", "m4_soup", "m5", "m5_eval_se", "m6", "merge"
    }

    if "m1" in want:
        print("=== STAGE 2.1a: M1_BCIR_v1_ASN1_600M ===")
        m1_res, _ = train_full_model(
            lib, "M1_BCIR_v1_ASN1_600M", specs["M1_BCIR_v1_ASN1_600M"],
            train_shards, val_shards, tok_json,
            steps=6, seq_len=128, lr=1.0e-3, use_sgg=0, use_curriculum=False, keep_model=False,
        )
        save_part("m1", m1_res)

    if "m2" in want:
        print("=== STAGE 2.1b: M2_BCIR_Next_600M + WC (N=4) ===")
        m2_res, m2_ptr = train_full_model(
            lib, "M2_BCIR_Next_600M", specs["M2_BCIR_Next_600M"],
            train_shards, val_shards, tok_json,
            steps=6, seq_len=128, lr=1.0e-3, use_sgg=1, use_curriculum=True, keep_model=True,
        )
        wc_samples: list[dict[str, object]] = []
        for di, dom in enumerate(DOMAINS):
            px, _ = slice_window(val_shards[dom], 2048 + di * 512, 16)
            best_nll = 1e9
            tot_ms = 0.0
            nlls: list[float] = []
            divs: list[float] = []
            for si in range(4):
                g_out = (ctypes.c_uint32 * 6)()
                nll = ctypes.c_double(0.0)
                ms = ctypes.c_double(0.0)
                lib.bcir_17p_generate_sample(
                    m2_ptr, px, 16, 6, 0.75, 9000 + di * 100 + si,
                    g_out, ctypes.byref(nll), ctypes.byref(ms),
                )
                ids = [int(g_out[i]) for i in range(6)]
                nlls.append(nll.value)
                divs.append(trigram_diversity(ids))
                tot_ms += ms.value
                if nll.value < best_nll:
                    best_nll = nll.value
            wc_samples.append({
                "domain": dom,
                "n_samples": 4,
                "best_of_4_nll": round(best_nll, 4),
                "mean_nll": round(sum(nlls) / len(nlls), 4),
                "mean_diversity": round(sum(divs) / len(divs), 4),
                "wall_ms": round(tot_ms, 1),
            })
            print(f"  WC M2-600M {dom:26s}: best-of-4 NLL={best_nll:.4f} (mean={sum(nlls)/4:.4f}) in {tot_ms:.0f} ms")
        lib.bcir_17p_model_destroy(m2_ptr)
        (OOC_DIR / "M2_BCIR_Next_600M.ooc").unlink(missing_ok=True)
        gc.collect()
        save_part("m2", {"model": m2_res, "wc_samples": wc_samples})

    if "m3" in want:
        print("=== STAGE 2.1c: M3_BCIR_AoE_LinOSS_600M ===")
        m3_res, _ = train_full_model(
            lib, "M3_BCIR_AoE_LinOSS_600M", specs["M3_BCIR_AoE_LinOSS_600M"],
            train_shards, val_shards, tok_json,
            steps=6, seq_len=128, lr=1.0e-3, use_sgg=1, use_curriculum=True, keep_model=False,
        )
        save_part("m3", m3_res)

    if "m4" in want:
        print("=== STAGE 2.3a: M4_BCIR_Next_800M Base Training + Checkpoint ===")
        m4_res, m4_ptr = train_full_model(
            lib, "M4_BCIR_Next_800M", specs["M4_BCIR_Next_800M"],
            train_shards, val_shards, tok_json,
            steps=6, seq_len=128, lr=8.5e-4, use_sgg=1, use_curriculum=True, keep_model=True,
        )
        ckpt4 = str(OOC_DIR / "m4_base_weights.bin").encode("utf-8")
        assert lib.bcir_17p_model_save_weights(m4_ptr, ckpt4) == 0
        lib.bcir_17p_model_destroy(m4_ptr)
        (OOC_DIR / "M4_BCIR_Next_800M.ooc").unlink(missing_ok=True)
        gc.collect()
        save_part("m4", m4_res)

    if "m4_soup" in want:
        print("=== STAGE 2.3b: M4 800M 4-Domain Soup-of-Experts (arXiv:2502.01804) ===")
        m4_res = load_part("m4")
        ckpt4 = str(OOC_DIR / "m4_base_weights.bin").encode("utf-8")
        ooc4 = OOC_DIR / "M4_Soup_800M.ooc"
        sp4 = specs["M4_BCIR_Next_800M"]
        m4_base = lib.bcir_17p_model_create(ctypes.byref(sp4), 0, None)
        m4_ptr = lib.bcir_17p_model_create(ctypes.byref(sp4), 0, str(ooc4).encode("utf-8"))
        assert m4_base and m4_ptr
        assert lib.bcir_17p_model_load_weights(m4_base, ckpt4) == 0
        assert lib.bcir_17p_model_load_weights(m4_ptr, ckpt4) == 0

        n_delta = ctypes.c_size_t(0)
        assert lib.bcir_17p_soup_capture_delta(m4_base, m4_ptr, None, ctypes.byref(n_delta)) == 0
        delta_len = n_delta.value
        d_buf = (ctypes.c_float * delta_len)()
        d1_arr = (ctypes.POINTER(ctypes.c_float) * 1)(d_buf)
        w0_arr = (ctypes.c_float * 1)(0.0)
        mms = ctypes.c_double(0.0)

        pol_sp = TrainPolicy()
        pol_sp.lr = 6.5e-4
        pol_sp.weight_decay = 0.01
        pol_sp.grad_clip = 1.0
        pol_sp.aux_bias_lr = 0.002
        pol_sp.dynamic_k_margin = 0.12
        pol_sp.mtp_loss_weight = 0.30
        pol_sp.use_sgg = 1
        pol_sp.use_sparse_opt = 1
        pol_sp.ooc_opt_mode = 1
        pol_sp.ooc_path = str(ooc4).encode("utf-8")

        delta_files: list[Path] = []
        soup_per_domain_ce: dict[str, dict[str, float]] = {}

        for di, dom in enumerate(DOMAINS):
            lib.bcir_17p_soup_apply_blend(m4_base, d1_arr, w0_arr, 1, delta_len, m4_ptr, ctypes.byref(mms))
            pol_sp.step_index = 20 + di * 2
            x, y = slice_window(train_shards[dom], (30 + di) * 128 * 9, 128)
            sr = StepReport()
            lib.bcir_17p_train_step(m4_ptr, x, y, 128, ctypes.byref(pol_sp), ctypes.byref(sr))
            c_tmp = ctypes.c_size_t(delta_len)
            lib.bcir_17p_soup_capture_delta(m4_base, m4_ptr, d_buf, ctypes.byref(c_tmp))
            dp = OOC_DIR / f"m4_soup_delta_{di}.bin"
            with dp.open("wb") as fh:
                fh.write(memoryview(d_buf).cast("B"))
            delta_files.append(dp)

        def apply_ooc_soup(weights: list[float]) -> float:
            total_merge_ms = 0.0
            for idx, (dp, wt) in enumerate(zip(delta_files, weights)):
                with dp.open("rb") as fh:
                    fh.readinto(memoryview(d_buf).cast("B"))
                wt_arr = (ctypes.c_float * 1)(wt)
                src_ptr = m4_base if idx == 0 else m4_ptr
                lib.bcir_17p_soup_apply_blend(src_ptr, d1_arr, wt_arr, 1, delta_len, m4_ptr, ctypes.byref(mms))
                total_merge_ms += mms.value
            return total_merge_ms

        merge_times: list[float] = []
        soup_routed_ce: dict[str, float] = {}
        soup_uniform_ce: dict[str, float] = {}
        merge_times.append(apply_ooc_soup([0.25, 0.25, 0.25, 0.25]))
        for di, dom in enumerate(DOMAINS):
            vx, vy = slice_window(val_shards[dom], 256 + di * 1024, 128)
            er = EvalReport()
            lib.bcir_17p_eval(m4_ptr, vx, vy, 128, 0.12, None, ctypes.byref(er))
            soup_uniform_ce[dom] = round(er.ce, 4)

        for di, dom in enumerate(DOMAINS):
            ws = [0.05, 0.05, 0.05, 0.05]
            ws[di] = 0.85
            merge_times.append(apply_ooc_soup(ws))
            vx, vy = slice_window(val_shards[dom], 256 + di * 1024, 128)
            er = EvalReport()
            lib.bcir_17p_eval(m4_ptr, vx, vy, 128, 0.12, None, ctypes.byref(er))
            soup_routed_ce[dom] = round(er.ce, 4)
            base_ce = m4_res["eval"]["per_domain_ce"][dom]
            soup_per_domain_ce[dom] = {
                "base_m4_ce": base_ce,
                "uniform_soup_ce": soup_uniform_ce[dom],
                "specialist_soup_ce": soup_routed_ce[dom],
                "delta_vs_base": round(soup_routed_ce[dom] - base_ce, 4),
            }

        peak_soup = lib.bcir_17p_peak_rss_mib()
        soup_report = {
            "delta_shared_params_m": round(delta_len / 1e6, 2),
            "mean_linear_merge_ms": round(sum(merge_times) / len(merge_times), 2),
            "base_macro_ce": m4_res["eval"]["val_macro_ce_128"],
            "uniform_soup_macro_ce": round(sum(soup_uniform_ce.values()) / 4.0, 4),
            "specialist_soup_macro_ce": round(sum(soup_routed_ce.values()) / 4.0, 4),
            "per_domain": soup_per_domain_ce,
            "peak_rss_mib": round(peak_soup, 1),
        }
        print(
            f"  Soup-of-Experts (M4 800M): Base={soup_report['base_macro_ce']:.4f} -> "
            f"UniformSoup={soup_report['uniform_soup_macro_ce']:.4f} -> "
            f"SpecialistSoup={soup_report['specialist_soup_macro_ce']:.4f} "
            f"(merge={soup_report['mean_linear_merge_ms']:.1f} ms, RSS={peak_soup:.0f} MiB)"
        )
        del d_buf
        for dp in delta_files:
            dp.unlink(missing_ok=True)
        lib.bcir_17p_model_destroy(m4_base)
        lib.bcir_17p_model_destroy(m4_ptr)
        ooc4.unlink(missing_ok=True)
        (OOC_DIR / "m4_base_weights.bin").unlink(missing_ok=True)
        gc.collect()
        save_part("m4_soup", soup_report)

    if "m5" in want:
        print("=== STAGE 2.4a: M5 BCIR-Next-1B (1.01B Live OOC Training + Checkpoint) ===")
        ooc5 = OOC_DIR / "M5_BCIR_Next_1B.ooc"
        ooc5_b = str(ooc5).encode("utf-8")
        sp5 = specs["M5_BCIR_Next_1B"]
        t_init = time.perf_counter()
        m5_ptr = lib.bcir_17p_model_create(ctypes.byref(sp5), 0, ooc5_b)
        assert m5_ptr
        init_s = time.perf_counter() - t_init
        st5 = Stats()
        lib.bcir_17p_model_get_stats(m5_ptr, ctypes.byref(st5))

        v0x, v0y = slice_window(val_shards["D1_gpt_ai_math_systems"], 256, 128)
        e0 = EvalReport()
        lib.bcir_17p_eval(m5_ptr, v0x, v0y, 128, 0.12, None, ctypes.byref(e0))

        pol = TrainPolicy()
        pol.lr = 7.0e-4
        pol.weight_decay = 0.01
        pol.grad_clip = 1.0
        pol.aux_bias_lr = 0.002
        pol.dynamic_k_margin = 0.12
        pol.mtp_loss_weight = 0.30
        pol.use_sgg = 1
        pol.use_sparse_opt = 1
        pol.ooc_opt_mode = 1
        pol.ooc_path = ooc5_b

        step_logs: list[dict[str, float]] = []
        t_tr0 = time.perf_counter()
        for step in range(6):
            if step < 4:
                dom = DOMAINS[step % 4]
                pol.lr = 7.0e-4
            else:
                dom = DOMAINS[0] if (step % 2 == 0) else DOMAINS[1]
                pol.lr = 7.0e-4 * 0.65
            pol.step_index = step
            x, y = slice_window(train_shards[dom], step * 128 * 11 + 17, 128)
            sr = StepReport()
            assert lib.bcir_17p_train_step(m5_ptr, x, y, 128, ctypes.byref(pol), ctypes.byref(sr)) == 0
            assert sr.n_nonfinite == 0
            step_logs.append({
                "step": step + 1,
                "domain": dom,
                "ntp_loss": round(sr.ntp_loss, 4),
                "mtp_loss": round(sr.mtp_loss, 4),
                "tok_per_s": round(sr.tok_per_s, 2),
                "fwd_bwd_ms": round(sr.fwd_bwd_ms, 1),
                "opt_ms": round(sr.opt_ms, 1),
                "ooc_io_ms": round(sr.ooc_io_ms, 1),
                "sparse_skip_pct": round(100.0 * sr.sparse_skip_frac, 1),
                "sgg_scale": round(sr.sgg_mean_scale, 3),
                "peak_rss_mib": round(sr.peak_rss_mib, 1),
            })
            print(
                f"  M5 1.01B step {step+1}/6 ({dom[:2]}): loss={sr.ntp_loss:.4f} "
                f"| {sr.tok_per_s:.2f} tok/s | ooc={sr.ooc_io_ms:.0f}ms | RSS={sr.peak_rss_mib:.0f} MiB"
            )
        train_s = time.perf_counter() - t_tr0
        cur_rss = lib.bcir_17p_current_rss_mib()
        peak_rss = lib.bcir_17p_peak_rss_mib()
        ckpt5 = str(OOC_DIR / "m5_1b_weights.bin").encode("utf-8")
        assert lib.bcir_17p_model_save_weights(m5_ptr, ckpt5) == 0
        lib.bcir_17p_model_destroy(m5_ptr)
        ooc5.unlink(missing_ok=True)
        gc.collect()
        save_part("m5_train", {
            "name": "M5_BCIR_Next_1B",
            "total_params_m": round(st5.total_params / 1e6, 3),
            "active_k2_m": round(st5.active_params_k2 / 1e6, 3),
            "active_k1_m": round(st5.active_params_k1 / 1e6, 3),
            "model_ram_mib": round(st5.model_ram_bytes / 1048576.0, 1),
            "opt_ram_slab_mib": round(st5.opt_ram_bytes / 1048576.0, 1),
            "init_s": round(init_s, 2),
            "train_steps": 6,
            "train_tokens": 6 * 128,
            "train_wall_s": round(train_s, 2),
            "mean_train_tok_s": round(sum(s["tok_per_s"] for s in step_logs) / len(step_logs), 2),
            "mean_opt_ms": round(sum(s["opt_ms"] for s in step_logs) / len(step_logs), 1),
            "mean_ooc_io_ms": round(sum(s["ooc_io_ms"] for s in step_logs) / len(step_logs), 1),
            "mean_sparse_skip_pct": round(sum(s["sparse_skip_pct"] for s in step_logs) / len(step_logs), 1),
            "step0_d1_ce": round(e0.ce, 4),
            "final_train_ntp_loss": step_logs[-1]["ntp_loss"],
            "current_rss_mib": round(cur_rss, 1),
            "peak_rss_mib": round(peak_rss, 1),
            "step_logs": step_logs,
        })

    if "m5_eval_se" in want:
        print("=== STAGE 2.4b: M5 1.01B Full 4-Domain Eval + 3x Extrap + SE (N=2) ===")
        m5_meta = load_part("m5_train")
        ckpt5 = str(OOC_DIR / "m5_1b_weights.bin").encode("utf-8")
        m5_ptr = lib.bcir_17p_model_create(ctypes.byref(specs["M5_BCIR_Next_1B"]), 0, None)
        assert m5_ptr and lib.bcir_17p_model_load_weights(m5_ptr, ckpt5) == 0
        m5_eval = evaluate_model_full(lib, m5_ptr, val_shards, tok_json, seq_in=128, seq_extrap=384)
        print(
            f"  M5_BCIR_Next_1B (1008.3M): CE0={m5_meta['step0_d1_ce']:.3f} -> ValCE={m5_eval['val_macro_ce_128']:.4f} "
            f"(PPL={m5_eval['val_macro_ppl_128']:.1f}) | CE384={m5_eval['val_extrap_ce_384']:.4f} "
            f"| Top1={m5_eval['val_top1_pct']:5.2f}% | MTP={m5_eval['mtp_accept_avg']:.2f}x"
        )
        se_samples: list[dict[str, object]] = []
        for di, dom in enumerate(DOMAINS):
            px, _ = slice_window(val_shards[dom], 2048 + di * 512, 16)
            best_nll = 1e9
            tot_ms = 0.0
            nlls: list[float] = []
            divs: list[float] = []
            for si in range(2):
                g_out = (ctypes.c_uint32 * 6)()
                nll = ctypes.c_double(0.0)
                ms = ctypes.c_double(0.0)
                lib.bcir_17p_generate_sample(
                    m5_ptr, px, 16, 6, 0.75, 9500 + di * 100 + si,
                    g_out, ctypes.byref(nll), ctypes.byref(ms),
                )
                ids = [int(g_out[i]) for i in range(6)]
                nlls.append(nll.value)
                divs.append(trigram_diversity(ids))
                tot_ms += ms.value
                if nll.value < best_nll:
                    best_nll = nll.value
            se_samples.append({
                "domain": dom,
                "n_samples": 2,
                "best_of_2_nll": round(best_nll, 4),
                "mean_nll": round(sum(nlls) / len(nlls), 4),
                "mean_diversity": round(sum(divs) / len(divs), 4),
                "wall_ms": round(tot_ms, 1),
            })
            print(f"  SE M5-1.01B {dom:25s}: best-of-2 NLL={best_nll:.4f} (mean={sum(nlls)/2:.4f}) in {tot_ms:.0f} ms")
        lib.bcir_17p_model_destroy(m5_ptr)
        gc.collect()
        m5_meta["eval"] = m5_eval
        save_part("m5", {"model": m5_meta, "se_samples": se_samples})

    if "m6" in want:
        print("=== STAGE 2.5: M6 Minitron Structured Pruning (1.01B -> 600M) + KL Distillation ===")
        ckpt5 = str(OOC_DIR / "m5_1b_weights.bin").encode("utf-8")
        m5_ptr = lib.bcir_17p_model_create(ctypes.byref(specs["M5_BCIR_Next_1B"]), 0, None)
        assert m5_ptr and lib.bcir_17p_model_load_weights(m5_ptr, ckpt5) == 0

        ooc_m6 = OOC_DIR / "M6_BCIR_Minitron_600M.ooc"
        ooc_m6_b = str(ooc_m6).encode("utf-8")
        m6_ptr = lib.bcir_17p_model_create(ctypes.byref(specs["M6_BCIR_Minitron_600M"]), 0, ooc_m6_b)
        assert m6_ptr
        st6 = Stats()
        lib.bcir_17p_model_get_stats(m6_ptr, ctypes.byref(st6))

        calib_x, _ = slice_window(train_shards["D1_gpt_ai_math_systems"], 64, 128)
        prune_ms = ctypes.c_double(0.0)
        ret_energy = ctypes.c_double(0.0)
        assert lib.bcir_17p_minitron_prune(
            m5_ptr, m6_ptr, calib_x, 128, ctypes.byref(prune_ms), ctypes.byref(ret_energy)
        ) == 0

        v0x, v0y = slice_window(val_shards["D1_gpt_ai_math_systems"], 256, 128)
        e_pruned = EvalReport()
        lib.bcir_17p_eval(m6_ptr, v0x, v0y, 128, 0.12, None, ctypes.byref(e_pruned))

        pol_kd = TrainPolicy()
        pol_kd.lr = 1.0e-3
        pol_kd.weight_decay = 0.01
        pol_kd.grad_clip = 1.0
        pol_kd.aux_bias_lr = 0.002
        pol_kd.dynamic_k_margin = 0.12
        pol_kd.mtp_loss_weight = 0.30
        pol_kd.use_sgg = 1
        pol_kd.use_sparse_opt = 1
        pol_kd.ooc_opt_mode = 1
        pol_kd.ooc_path = ooc_m6_b

        kd_logs: list[dict[str, float]] = []
        t_kd0 = time.perf_counter()
        for step in range(6):
            dom = DOMAINS[step % 4] if step < 4 else (DOMAINS[0] if step % 2 == 0 else DOMAINS[1])
            pol_kd.step_index = step
            x, y = slice_window(train_shards[dom], step * 128 * 11 + 17, 128)
            sr = StepReport()
            assert lib.bcir_17p_distill_step(
                m6_ptr, m5_ptr, x, y, 128, 0.5, 2.0, ctypes.byref(pol_kd), ctypes.byref(sr)
            ) == 0
            kd_logs.append({
                "step": step + 1,
                "domain": dom,
                "ntp_loss": round(sr.ntp_loss, 4),
                "tok_per_s": round(sr.tok_per_s, 2),
                "peak_rss_mib": round(sr.peak_rss_mib, 1),
            })
            print(f"  M6 KD step {step+1}/6 ({dom[:2]}): loss={sr.ntp_loss:.4f} | {sr.tok_per_s:.2f} tok/s | RSS={sr.peak_rss_mib:.0f} MiB")
        kd_wall_s = time.perf_counter() - t_kd0
        m6_eval = evaluate_model_full(lib, m6_ptr, val_shards, tok_json, seq_in=128, seq_extrap=384)
        peak_rss_m6 = lib.bcir_17p_peak_rss_mib()
        m6_res = {
            "name": "M6_BCIR_Minitron_600M",
            "total_params_m": round(st6.total_params / 1e6, 3),
            "active_k2_m": round(st6.active_params_k2 / 1e6, 3),
            "prune_ms": round(prune_ms.value, 1),
            "retained_channel_energy_pct": round(100.0 * ret_energy.value, 2),
            "post_prune_d1_ce": round(e_pruned.ce, 4),
            "kd_steps": 6,
            "kd_wall_s": round(kd_wall_s, 2),
            "kd_alpha": 0.5,
            "kd_temp": 2.0,
            "current_rss_mib": round(lib.bcir_17p_current_rss_mib(), 1),
            "peak_rss_mib": round(peak_rss_m6, 1),
            "eval": m6_eval,
            "step_logs": kd_logs,
        }
        print(
            f"  M6_BCIR_Minitron_600M (1.01B->622M): energy={100*ret_energy.value:.1f}% | "
            f"PostPrune={e_pruned.ce:.3f} -> PostKD ValCE={m6_eval['val_macro_ce_128']:.4f} | "
            f"PeakRSS={peak_rss_m6:.0f} MiB"
        )
        lib.bcir_17p_model_destroy(m6_ptr)
        lib.bcir_17p_model_destroy(m5_ptr)
        ooc_m6.unlink(missing_ok=True)
        (OOC_DIR / "m5_1b_weights.bin").unlink(missing_ok=True)
        gc.collect()
        save_part("m6", m6_res)

    if "merge" in want:
        m1 = load_part("m1")
        m2p = load_part("m2")
        m3 = load_part("m3")
        m4 = load_part("m4")
        soup = load_part("m4_soup")
        m5p = load_part("m5")
        m6 = load_part("m6")
        models_out = {
            "M1_BCIR_v1_ASN1_600M": m1,
            "M2_BCIR_Next_600M": m2p["model"],
            "M3_BCIR_AoE_LinOSS_600M": m3,
            "M4_BCIR_Next_800M": m4,
            "M5_BCIR_Next_1B": m5p["model"],
            "M6_BCIR_Minitron_600M": m6,
        }
        wc_samples = m2p["wc_samples"]
        se_samples = m5p["se_samples"]
        wc_vs_se = {
            "wc_model": "M2_BCIR_Next_600M (N=4 samples)",
            "se_model": "M5_BCIR_Next_1B (N=2 samples)",
            "wc_mean_best_nll": round(sum(r["best_of_4_nll"] for r in wc_samples) / 4.0, 4),
            "se_mean_best_nll": round(sum(r["best_of_2_nll"] for r in se_samples) / 4.0, 4),
            "wc_total_ms": round(sum(r["wall_ms"] for r in wc_samples), 1),
            "se_total_ms": round(sum(r["wall_ms"] for r in se_samples), 1),
            "wc_per_domain": wc_samples,
            "se_per_domain": se_samples,
        }
        overall_peak = max(
            [m["peak_rss_mib"] for m in models_out.values()] + [soup.get("peak_rss_mib", 0.0)]
        )
        report = {
            "stage": "stage2_600m_to_1b_training_accuracy",
            "models": models_out,
            "soup_of_experts_m4_800m": soup,
            "smaller_weaker_better_wc_vs_se": wc_vs_se,
            "overall_peak_rss_mib": round(overall_peak, 1),
        }
        save_json(RESULTS_DIR / "stage2_600m_to_1b_training_accuracy.json", report)
        print(f"\n[stage2] MERGED -> {RESULTS_DIR / 'stage2_600m_to_1b_training_accuracy.json'} (peak RSS={overall_peak:.1f} MiB)")


if __name__ == "__main__":
    main()
