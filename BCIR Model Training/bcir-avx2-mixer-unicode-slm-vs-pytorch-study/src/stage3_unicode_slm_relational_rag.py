"""Track 3: Native UC-8b Unicode Throughput, SLM-7 Staged Cross-Script Transfer,
and SLM-3/4/5 Exact Sharded Q15 Lookup (KERN_17) vs PyTorch 2.16.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

WORK = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/avx2_mixer_vs_pytorch_work"
)
BCIR_ROOT = Path("/home/antigravity/Mecca-Research/Binary-Correspondence-Intermediate-Representation")
sys.path.insert(0, str(WORK / "src"))
sys.path.insert(0, str(BCIR_ROOT / "training/tools/unicode"))
sys.path.insert(0, str(BCIR_ROOT / "training/tools/slm"))

from amix_py import AmixModel, BcirAsmQ15Match, load_lib, make_spec  # noqa: E402
from torch_adv_mixer import TorchAdvMixer  # noqa: E402
from unicode_vocab_features import F_DIM, UC8bFeatureExtractor  # noqa: E402


def run_track3a_native_unicode() -> dict:
    print("\n=== TRACK 3A: NATIVE UC-8b C11 UNICODE VS PYTHON PREPROCESSING ===")
    sys.path.insert(0, str(BCIR_ROOT))
    import native_build
    import native_tables as nt
    from bcir.hosted.training import unicode_segment
    from bcir.hosted.training.unicode_native import NativeUnicode
    from bcir.hosted.training.unicode_normalize import packaged as pkg_norm

    uc_dir = WORK / "lib/uc_native"
    uc_dir.mkdir(parents=True, exist_ok=True)
    uc_lib, _ = native_build.compile_library(uc_dir, shift=6, opt="O3", probe_only=True)
    source = nt.fetch.latin_input()
    cold, der = nt.lower(source)
    image = native_build.layout(uc_lib, cold, 6)
    engine = NativeUnicode(uc_lib, image, native_build.sha(image), der)

    doc_txt = (BCIR_ROOT / "README.md").read_text(encoding="utf-8", errors="ignore")[:12000]
    multi_block = (
        "BCIR Unicode 17.0: résumé café naïve über straße | "
        "Ελληνικά αλγόριθμος δεδομένα πρότυπο | "
        "Кириллица проверка данных модель | "
        "a\u0301 e\u0301 o\u0308 n\u0303 u\u0301 \r\n"
    )
    sample_str = doc_txt + "\n" + multi_block * 30
    sample = sample_str.encode("utf-8")
    n_bytes = len(sample)

    def bench_us(fn, iters=20):
        for _ in range(3):
            fn()
        ts = []
        for _ in range(iters):
            t0 = time.perf_counter()
            fn()
            ts.append((time.perf_counter() - t0) * 1e6)
        return float(np.median(ts))

    # 1. NFC Normalization parity + timing
    c_nfc = engine.run("NFC", sample)
    py_norm_eng = pkg_norm().engine
    py_nfc_uax = py_norm_eng.normalize("NFC", sample_str)
    py_nfc_std = unicodedata.normalize("NFC", sample_str)
    assert c_nfc == py_nfc_uax == py_nfc_std, "NFC parity mismatch!"

    t_c_nfc = bench_us(lambda: engine.run("NFC", sample), 25)
    t_py_nfc_std = bench_us(lambda: unicodedata.normalize("NFC", sample_str), 25)
    sub_str = sample_str[:4000]
    t_py_uax15 = bench_us(lambda: py_norm_eng.normalize("NFC", sub_str), 5) * (len(sample_str) / 4000.0)

    # 2. UAX #29 Grapheme & Word Segmentation parity + timing
    py_seg_eng = unicode_segment.packaged()
    c_gb = list(engine.boundaries([sample], kind="grapheme"))
    py_gb = list(py_seg_eng.utf8_boundaries([sample], kind="grapheme"))
    assert c_gb == py_gb, "UAX#29 grapheme parity mismatch!"
    c_wb = list(engine.boundaries([sample], kind="word"))
    py_wb = list(py_seg_eng.utf8_boundaries([sample], kind="word"))
    assert c_wb == py_wb, "UAX#29 word parity mismatch!"

    t_c_gb = bench_us(lambda: list(engine.boundaries([sample], kind="grapheme")), 25)
    t_c_wb = bench_us(lambda: list(engine.boundaries([sample], kind="word")), 25)
    sub_bytes = sub_str.encode("utf-8")
    t_py_gb = bench_us(lambda: list(py_seg_eng.utf8_boundaries([sub_bytes], kind="grapheme")), 5) * (n_bytes / len(sub_bytes))
    t_py_wb = bench_us(lambda: list(py_seg_eng.utf8_boundaries([sub_bytes], kind="word")), 5) * (n_bytes / len(sub_bytes))

    res = {
        "sample_utf8_bytes": n_bytes,
        "n_graphemes": max(0, len(c_gb) - 1),
        "n_words": max(0, len(c_wb) - 1),
        "nfc_exact_parity_vs_unicodedata": True,
        "uax29_exact_parity_vs_python": True,
        "nfc_native_c11_us": round(t_c_nfc, 1),
        "nfc_native_mb_s": round(n_bytes / t_c_nfc, 1),
        "nfc_python_unicodedata_us": round(t_py_nfc_std, 1),
        "nfc_python_uax15_ref_us": round(t_py_uax15, 1),
        "nfc_speedup_vs_unicodedata": round(t_py_nfc_std / t_c_nfc, 2),
        "nfc_speedup_vs_py_uax15": round(t_py_uax15 / t_c_nfc, 1),
        "uax29_grapheme_native_c11_us": round(t_c_gb, 1),
        "uax29_grapheme_mb_s": round(n_bytes / t_c_gb, 1),
        "uax29_grapheme_python_us": round(t_py_gb, 1),
        "uax29_grapheme_speedup": round(t_py_gb / t_c_gb, 1),
        "uax29_word_native_c11_us": round(t_c_wb, 1),
        "uax29_word_mb_s": round(n_bytes / t_c_wb, 1),
        "uax29_word_python_us": round(t_py_wb, 1),
        "uax29_word_speedup": round(t_py_wb / t_c_wb, 1),
    }
    print(
        f"  NFC ({n_bytes} B): Native C11={t_c_nfc:.1f} us ({res['nfc_native_mb_s']:.1f} MB/s) | "
        f"Py unicodedata={t_py_nfc_std:.1f} us ({res['nfc_speedup_vs_unicodedata']:.2f}x) | "
        f"Py UAX#15={t_py_uax15:.0f} us ({res['nfc_speedup_vs_py_uax15']:.1f}x)"
    )
    print(
        f"  UAX#29 Grapheme: Native C11={t_c_gb:.1f} us ({res['uax29_grapheme_mb_s']:.1f} MB/s) | "
        f"Py={t_py_gb:.0f} us ({res['uax29_grapheme_speedup']:.1f}x)"
    )
    print(
        f"  UAX#29 Word:     Native C11={t_c_wb:.1f} us ({res['uax29_word_mb_s']:.1f} MB/s) | "
        f"Py={t_py_wb:.0f} us ({res['uax29_word_speedup']:.1f}x)"
    )
    return res


def run_track3b_staged_unicode_transfer(lib) -> dict:
    print("\n=== TRACK 3B: STAGED UC-8b RELATIONAL TRANSFER (ASCII -> DIACRITIC / GREEK / CYRILLIC HOMOGLYPHS) ===")
    torch.set_num_threads(2)
    ext = UC8bFeatureExtractor()
    ckpt_dir = WORK / "checkpoints/slm_uc8b"
    ckpt_dir.mkdir(parents=True, exist_ok=True)

    # Exact disjoint character groups from h2_features.py + h2_staged.py (ASCII-only training!)
    ASCII = ("abcdefghijklm", "nopqrstuvwxyz", "+-=<>|~^", "01234567")
    HOM = ("асеіјһԁɡαι", "орѕухορνոս")
    DIA = ("àáâäåçèéêëìíîï", "ñòóôöùúûüýšž")
    PROPS = (DIA[0][:8], DIA[1][:8], "±×÷¬", "89")
    # Fresh unseen Greek/Latin/Cyrillic holdout (disjoint from BANK!)
    excluded = set("".join(ASCII) + "".join(HOM) + "".join(DIA) + "".join(PROPS))
    def uca_l1(ch: str):
        uk = ext.uca.sort_key(ch)
        return tuple(uk[: uk.index(0)]) if 0 in uk else tuple(uk)

    ascii_keys = [
        [{ext.sec.skeleton(c) for c in g} for g in ASCII[:2]],
        [{uca_l1(c) for c in g} for g in ASCII[:2]],
    ]
    fresh_skel = [[], []]
    fresh_uca = [[], []]
    for cp in range(128, 0x590):
        ch = chr(cp)
        if not ext.sec.ltr[cp] or ch in excluded:
            continue
        sk = ext.sec.skeleton(ch)
        uk1 = uca_l1(ch)
        for lbl in (0, 1):
            if sk in ascii_keys[0][lbl] and len(fresh_skel[lbl]) < 24:
                fresh_skel[lbl].append(ch)
                excluded.add(ch)
                break
            if uk1 in ascii_keys[1][lbl] and len(fresh_uca[lbl]) < 24:
                fresh_uca[lbl].append(ch)
                excluded.add(ch)
                break

    # Build character vocabulary: special tokens [0..7] + all train/prealign/eval scalars
    # Collect extra unicode scalars for pre-alignment (strictly disjoint from locked test sets!)
    locked_eval = set(
        "".join(HOM) + "".join(DIA) + "".join(PROPS)
        + "".join(fresh_skel[0]) + "".join(fresh_skel[1])
        + "".join(fresh_uca[0]) + "".join(fresh_uca[1])
    )
    train_chars = sorted(set("".join(ASCII)))
    prealign_extra = []
    for cp in range(33, 0x590):
        ch = chr(cp)
        if ext.sec.ltr[cp] and ch not in locked_eval and ch not in train_chars:
            prealign_extra.append(ch)
    prealign_chars = sorted(set(train_chars + prealign_extra[:320]))
    all_chars = sorted(set(prealign_chars) | locked_eval)

    # Vocab layout: 0=PAD, 1=BOS, 2=SEP(':'), 3=SPC(' '), 4..7=CLASS_0..3, 8.. = scalars
    c2id = {c: 8 + i for i, c in enumerate(all_chars)}
    V = 8 + len(all_chars)
    D, H, HKV, L, FF, T = 128, 4, 1, 4, 256, 32
    mixers = ["mpk", "gqa", "wedge", "gqa"]  # Triad_GW_UniSLM 4L

    # Extract true F=156 UC-8b feature table for all vocab entries
    feats_true = np.zeros((V, F_DIM), dtype=np.float32)
    gc_labels = np.zeros(V, dtype=np.int64)
    for c, tid in c2id.items():
        feats_true[tid] = ext.scalar_features(c)
        gc_labels[tid] = int(np.argmax(feats_true[tid, :31]))

    # Build pre-alignment triplet dataset strictly on prealign_chars (ZERO leakage of locked_eval!)
    pre_ids = [c2id[c] for c in prealign_chars]
    triples = []
    for col_fn in (lambda c: ext.sec.skeleton(c), uca_l1):
        grps: dict = {}
        for c in prealign_chars:
            k = col_fn(c)
            if k:
                grps.setdefault(k, []).append(c2id[c])
        clusters = [g for g in grps.values() if len(g) >= 2]
        for ci, g in enumerate(clusters):
            other = clusters[(ci + 1) % len(clusters)]
            for idx_a, a in enumerate(g):
                p = g[(idx_a + 1) % len(g)]
                n = other[idx_a % len(other)]
                triples.append((a, p, n))
    triples_arr = np.array(triples, dtype=np.int64)

    def prealign_adapter(feats_mat: np.ndarray, seed: int, steps: int = 80) -> np.ndarray:
        """Stage 1 relational pre-alignment of W_feat[F, D] (GC CE + skeleton/UCA triplet hinge)."""
        rng = np.random.default_rng(seed + 9001)
        W_f = torch.tensor(rng.normal(0, 0.02, (F_DIM, D)), dtype=torch.float32, requires_grad=True)
        W_gc = torch.tensor(rng.normal(0, 0.05, (31, D)), dtype=torch.float32, requires_grad=True)
        opt = torch.optim.AdamW([W_f, W_gc], lr=5e-3, weight_decay=0.01)
        F_t = torch.from_numpy(feats_mat)
        pre_t = torch.tensor(pre_ids, dtype=torch.long)
        y_gc = torch.tensor(gc_labels[pre_ids], dtype=torch.long)
        tr_t = torch.from_numpy(triples_arr)
        for _ in range(steps):
            opt.zero_grad()
            Z = F_t @ W_f  # [V, D]
            loss_gc = F.cross_entropy(Z[pre_t] @ W_gc.T, y_gc)
            za, zp, zn = Z[tr_t[:, 0]], Z[tr_t[:, 1]], Z[tr_t[:, 2]]
            d_pos = (za - zp).pow(2).sum(-1)
            d_neg = (za - zn).pow(2).sum(-1)
            loss_tr = F.relu(0.5 + d_pos - d_neg).mean()
            (loss_gc + 2.0 * loss_tr).backward()
            torch.nn.utils.clip_grad_norm_([W_f, W_gc], 1.0)
            opt.step()
        return W_f.detach().numpy().copy()

    # Build ASCII-only sequence training batches: packed pairs [char, SEP, class_tok, SPC] x 8 = 32 tokens
    # Strictly supervised ONLY at class_tok position (masked CE with 0xFFFF everywhere else!)
    ascii_pairs = [(c2id[c], 4 + lbl) for lbl, grp in enumerate(ASCII) for c in grp]
    STEPS = 120
    B = 8

    def make_ascii_batches(seed: int):
        rng = np.random.default_rng(seed + 333)
        tk = np.zeros((STEPS, B, T), dtype=np.uint32)
        tg = np.full((STEPS, B, T), 0xFFFF, dtype=np.uint32)
        for s in range(STEPS):
            for b in range(B):
                order = rng.integers(0, len(ascii_pairs), size=8)
                for k, idx in enumerate(order):
                    cid, clbl = ascii_pairs[idx]
                    p = k * 4
                    tk[s, b, p] = cid
                    tk[s, b, p + 1] = 2      # SEP ':'
                    tk[s, b, p + 2] = clbl   # class token (4..7)
                    tk[s, b, p + 3] = 3      # SPC ' '
                    tg[s, b, p + 1] = clbl   # predict class at SEP position!
        return tk, tg

    eval_banks = {
        "clean_ascii": [(c, lbl, 4) for lbl, grp in enumerate(ASCII) for c in grp],
        "diacritic_unseen": [(c, lbl, 2) for lbl, grp in enumerate(DIA) for c in grp],
        "homoglyph_unseen": [(c, lbl, 2) for lbl, grp in enumerate(HOM) for c in grp],
        "fresh_skel_48": [(c, lbl, 2) for lbl in (0, 1) for c in fresh_skel[lbl]],
        "fresh_uca_48": [(c, lbl, 2) for lbl in (0, 1) for c in fresh_uca[lbl]],
    }

    def eval_transfer(model: AmixModel) -> dict:
        out = {}
        for bname, items in eval_banks.items():
            correct = 0
            for ch, lbl, n_cls in items:
                seq = np.full((1, T), 3, dtype=np.uint32)
                seq[0, 0] = c2id[ch]
                seq[0, 1] = 2  # SEP ':'
                lg = model.forward(seq)[0, 1, 4 : 4 + n_cls]
                if int(np.argmax(lg)) == lbl:
                    correct += 1
            out[bname] = {"correct": correct, "total": len(items), "acc_pct": round(100.0 * correct / max(1, len(items)), 2)}
        return out

    modes = [
        ("UC8b_Staged_True", True, False),
        ("UC8b_Staged_Shuffled", True, True),
        ("No_Unicode_Off", False, False),
    ]
    SEEDS = (101, 202)
    runs = []
    lrs = np.full(STEPS, 2e-3, dtype=np.float64)

    for seed in SEEDS:
        tr_tk, tr_tg = make_ascii_batches(seed)
        perm_rng = np.random.default_rng(seed + 7777)
        feats_shuf = feats_true.copy()
        perm_idx = perm_rng.permutation(V - 8) + 8
        feats_shuf[8:] = feats_true[perm_idx]

        for mname, use_uni, is_shuf in modes:
            fdim = F_DIM if use_uni else 0
            fgate = 0.5 if use_uni else 0.0
            fmat = feats_shuf if is_shuf else feats_true
            sp = make_spec(
                mixers=mixers, vocab=V, width=D, heads=H, kvheads=HKV, ff=FF,
                batch=B, time=T, mpk_states=16, wedge_rank=22,
                feat_dim=fdim, feat_gate=fgate, mup_d_base=128, mm_mode=1, threads=2, seed=seed,
            )
            w_pre = prealign_adapter(fmat, seed) if use_uni else None

            # 1. BCIR AVX2
            with AmixModel(lib, sp) as mb:
                if use_uni:
                    mb.set_vocab_feats(fmat)
                    for t in mb.layout():
                        if t["name"] == "feat_proj":
                            mb.weights_view()[t["offset"] : t["offset"] + t["rows"] * t["cols"]] = w_pre.reshape(-1)
                lay = mb.layout()
                w0 = mb.weights_view().copy()
                t0 = time.perf_counter()
                losses, _, _ = mb.train_steps(tr_tk, tr_tg, lrs, wd=0.05, clip=1.0)
                wall_b = time.perf_counter() - t0
                ev_b = eval_transfer(mb)
                ck_b = ckpt_dir / f"SLM7_BCIR_{mname}_s{seed}.amixckpt"
                mb.save_checkpoint(ck_b)

            runs.append({
                "track": "SLM7_UC8b_Transfer", "engine": "BCIR_AVX2", "mode": mname, "seed": seed,
                "vocab": V, "n_params": len(w0), "wall_s": round(wall_b, 3),
                "train_tok_s": round((STEPS * B * T) / wall_b, 1),
                "final_loss": round(float(losses[-1]), 5), "eval": ev_b, "checkpoint": str(ck_b),
            })

            # 2. Bit-matched PyTorch 2.16 twin
            pt = TorchAdvMixer(
                lay, mixers, vocab=V, width=D, heads=H, kvheads=HKV, ff=FF, max_t=T,
                mpk_states=16, wedge_rank=22, feat_dim=fdim, feat_gate=fgate, rec_dtype=torch.float64,
            )
            if use_uni:
                pt.set_vocab_feats(torch.from_numpy(fmat))
            pt.from_bcir(torch.from_numpy(w0))
            opt = torch.optim.AdamW(pt.mup_param_groups(2e-3, wd=0.05, mup_d_base=128), betas=(0.9, 0.95), eps=1e-8, fused=True)
            X_all = torch.from_numpy(tr_tk.astype(np.int64))
            Y_all = torch.from_numpy(tr_tg.astype(np.int64))
            t0 = time.perf_counter()
            pt_loss = 0.0
            for s in range(STEPS):
                opt.zero_grad(set_to_none=False)
                lg = pt(X_all[s])
                loss = F.cross_entropy(lg.reshape(-1, V), Y_all[s].reshape(-1), ignore_index=0xFFFF)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(pt.parameters(), 1.0)
                opt.step()
                pt_loss = float(loss.item())
            wall_p = time.perf_counter() - t0
            w_pt = pt.to_bcir(len(w0)).numpy()
            with AmixModel(lib, sp) as ms:
                if use_uni:
                    ms.set_vocab_feats(fmat)
                ms.weights_view()[:] = w_pt
                ev_p = eval_transfer(ms)
                ck_p = ckpt_dir / f"SLM7_PYTORCH_{mname}_s{seed}.amixckpt"
                ms.save_checkpoint(ck_p)

            runs.append({
                "track": "SLM7_UC8b_Transfer", "engine": "PyTorch_2.16_FP32", "mode": mname, "seed": seed,
                "vocab": V, "n_params": len(w0), "wall_s": round(wall_p, 3),
                "train_tok_s": round((STEPS * B * T) / wall_p, 1),
                "final_loss": round(pt_loss, 5), "eval": ev_p, "checkpoint": str(ck_p),
            })
            print(
                f"  {mname:21s} s{seed} | BCIR={wall_b:.2f}s vs PT={wall_p:.2f}s ({wall_p/wall_b:.2f}x) | "
                f"clean={ev_b['clean_ascii']['acc_pct']:5.1f}% dia={ev_b['diacritic_unseen']['acc_pct']:5.1f}% "
                f"hom={ev_b['homoglyph_unseen']['acc_pct']:5.1f}% fresh_sk={ev_b['fresh_skel_48']['acc_pct']:5.1f}% "
                f"fresh_uca={ev_b['fresh_uca_48']['acc_pct']:5.1f}% (PT hom={ev_p['homoglyph_unseen']['acc_pct']:5.1f}%)"
            )
    return {"vocab_size": V, "prealign_triples": len(triples), "runs": runs}


def run_track3c_q15_relational_rag(lib) -> dict:
    print("\n=== TRACK 3C: SLM-3/4/5 KERN_17 SHARDED Q15 LOOKUP & AUTHORITY/RELATIONAL RAG VS PYTORCH ===")
    torch.set_num_threads(2)
    i16p = ctypes.POINTER(ctypes.c_int16)
    u8p = ctypes.POINTER(ctypes.c_uint8)
    DIM = 64

    def encode_role_q15(subj: str, rel: str, obj: str) -> np.ndarray:
        """Role-bound hashed Q15 embedding separating subject / relation / object subspaces."""
        vec = np.zeros(DIM, dtype=np.float32)
        for salt, text, sl in ((b"SUBJ:", subj, slice(0, 24)), (b"REL:", rel, slice(24, 40)), (b"OBJ:", obj, slice(40, 64))):
            if not text:
                continue
            h = hashlib.sha256(salt + unicodedata.normalize("NFC", text).encode("utf-8")).digest()
            bits = np.unpackbits(np.frombuffer(h, dtype=np.uint8))[: (sl.stop - sl.start)]
            vec[sl] = np.where(bits > 0, 1.0, -1.0)
        nrm = np.linalg.norm(vec) + 1e-12
        return np.clip(np.round((vec / nrm) * 28000.0), -32767, 32767).astype(np.int16)

    def encode_bag_fp32(subj: str, rel: str, obj: str) -> np.ndarray:
        """Unstructured bag-of-fields baseline (blind to subject/object role order)."""
        vec = np.zeros(DIM, dtype=np.float32)
        for text in (subj, rel, obj):
            if not text:
                continue
            h = hashlib.sha256(b"BAG:" + text.encode("utf-8")).digest()
            bits = np.unpackbits(np.frombuffer(h, dtype=np.uint8))[:DIM]
            vec += np.where(bits > 0, 1.0, -1.0)
        return vec / (np.linalg.norm(vec) + 1e-12)

    # 1. Reversed-Field 64-Query Directional Stress Test (32 forward + 32 swapped distractors)
    #    Both baselines are evaluated over the full 64-record candidate store using the EXACT SAME
    #    full-candidate Top-1 retrieval + stable lowest-index tie-breaking policy; strict-margin
    #    separation from the swapped pair is reported separately for both baselines.
    entities = [f"node_{i:02d}" for i in range(64)]
    relations = ["routes_to", "depends_on", "certifies", "emits_for"]
    facts = []
    for i in range(32):
        s, o = entities[2 * i], entities[2 * i + 1]
        r = relations[i % len(relations)]
        facts.append((s, r, o, f"val_{i}_fwd"))
        facts.append((o, r, s, f"val_{i}_rev"))  # Exact reversed distractor!

    pats_role = np.stack([encode_role_q15(s, r, "") for s, r, _, _ in facts], axis=0)
    pats_bag = torch.from_numpy(np.stack([encode_bag_fp32(s, r, o) for s, r, o, _ in facts], axis=0))
    elig_all = np.ones(len(facts), dtype=np.uint8)
    matches = (BcirAsmQ15Match * 4)()
    mc = ctypes.c_size_t(0)

    kern17_dir_top1 = 0
    bag_dir_top1 = 0
    kern17_strict_margin = 0
    bag_strict_margin = 0
    for qidx, (s, r, o, _) in enumerate(facts):
        swap_idx = qidx ^ 1
        q_role = encode_role_q15(s, r, "")
        assert lib.bcir_asm_avx2_q15_topk(
            q_role.ctypes.data_as(i16p), pats_role.ctypes.data_as(i16p), elig_all.ctypes.data_as(u8p),
            len(facts), DIM, 4, matches, 4, ctypes.byref(mc),
        ) == 0
        if matches[0].index == qidx:
            kern17_dir_top1 += 1
        d2_role_true = int(np.sum((pats_role[qidx].astype(np.int64) - q_role.astype(np.int64)) ** 2))
        d2_role_swap = int(np.sum((pats_role[swap_idx].astype(np.int64) - q_role.astype(np.int64)) ** 2))
        if d2_role_true < d2_role_swap:
            kern17_strict_margin += 1

        # Same full-candidate Top-1 retrieval + stable lowest-index tie-breaking (torch.argmin)
        q_bag = torch.from_numpy(encode_bag_fp32(s, r, "")).unsqueeze(0)
        d2_bag = (pats_bag - q_bag).pow(2).sum(-1)
        if int(torch.argmin(d2_bag).item()) == qidx:
            bag_dir_top1 += 1
        if float(d2_bag[qidx]) + 1e-5 < float(d2_bag[swap_idx]):
            bag_strict_margin += 1

    # 2. Fixed-Weight Live Fact Switches (16 Latin + 16 Greek — ZERO neural weight changes!)
    latin_facts = [(f"ent_lat_{i}", "capital_of", f"city_A_{i}", f"city_B_{i}") for i in range(16)]
    greek_facts = [(f"οντοτητα_{i}", "πρωτευουσα", f"πολη_Α_{i}", f"πολη_Β_{i}") for i in range(16)]
    sw_store_keys = np.stack([encode_role_q15(s, r, "") for s, r, _, _ in (latin_facts + greek_facts)], axis=0)
    sw_vals = [v1 for _, _, v1, _ in (latin_facts + greek_facts)]
    # Update all 32 facts in external store without touching any model weights
    for i, (_, _, _, v2) in enumerate(latin_facts + greek_facts):
        sw_vals[i] = v2
    lat_sw_ok, grk_sw_ok = 0, 0
    elig_sw = np.ones(32, dtype=np.uint8)
    for i, (s, r, _, v2) in enumerate(latin_facts + greek_facts):
        q = encode_role_q15(s, r, "")
        lib.bcir_asm_avx2_q15_topk(q.ctypes.data_as(i16p), sw_store_keys.ctypes.data_as(i16p), elig_sw.ctypes.data_as(u8p), 32, DIM, 1, matches, 4, ctypes.byref(mc))
        got_v = sw_vals[matches[0].index]
        if got_v == v2:
            if i < 16:
                lat_sw_ok += 1
            else:
                grk_sw_ok += 1

    # 3. Authority / Revocation / Staleness (160 denied probes) + Cross-Script Homoglyph Gate (1,200 probes)
    n_store = 256
    rng = np.random.default_rng(20261227)
    auth_pats = rng.integers(-30000, 30000, size=(n_store, DIM), dtype=np.int16)
    auth_elig = np.ones(n_store, dtype=np.uint8)
    auth_elig[:160] = 0  # First 160 records are unauthorized/revoked/stale!
    auth_leaks = 0
    for i in range(160):
        # Query with EXACT pattern of a revoked/unauthorized record!
        q_denied = auth_pats[i].copy()
        lib.bcir_asm_avx2_q15_topk(q_denied.ctypes.data_as(i16p), auth_pats.ctypes.data_as(i16p), auth_elig.ctypes.data_as(u8p), n_store, DIM, 4, matches, 4, ctypes.byref(mc))
        for k in range(mc.value):
            if auth_elig[matches[k].index] == 0:
                auth_leaks += 1

    # Homoglyph identity-join security gate: execute actual join decisions against a 1,200-account authoritative registry
    import security as u_sec
    sec = u_sec.build()
    conf_pairs = [("a", "а"), ("e", "е"), ("o", "о"), ("p", "р"), ("c", "с"), ("x", "х"), ("a", "α"), ("o", "ο"), ("p", "ρ"), ("v", "ν")]

    exact_nfc_table: dict[str, int] = {}
    skeleton_table: dict[str, list[int]] = {}
    auth_ids: list[str] = []
    spoof_ids: list[str] = []
    for idx in range(1200):
        lch, hch = conf_pairs[idx % len(conf_pairs)]
        id_lat = f"acct_{idx}_{lch}"
        id_spoof = f"acct_{idx}_{hch}"
        nfc_lat = unicodedata.normalize("NFC", id_lat)
        skel_lat = sec.skeleton(nfc_lat)
        exact_nfc_table[nfc_lat] = idx
        skeleton_table.setdefault(skel_lat, []).append(idx)
        auth_ids.append(id_lat)
        spoof_ids.append(id_spoof)

    def naive_skeleton_join(probe: str) -> tuple[str, int | None]:
        """Unprotected baseline: joins directly on UTS#39 confusable skeleton."""
        sk = sec.skeleton(unicodedata.normalize("NFC", probe))
        hits = skeleton_table.get(sk)
        if hits:
            return "ALLOW_JOIN", hits[0]
        return "REJECT_NO_MATCH", None

    def uc8b_guarded_identity_join(probe: str) -> tuple[str, int | None]:
        """UC-8b security gate: require exact NFC match; explicitly reject distinct-NFC skeleton collisions."""
        nfc = unicodedata.normalize("NFC", probe)
        if nfc in exact_nfc_table:
            return "ALLOW_EXACT", exact_nfc_table[nfc]
        if sec.skeleton(nfc) in skeleton_table:
            return "REJECT_CONFUSABLE_SPOOF", None
        return "REJECT_NO_MATCH", None

    hom_false_joins = 0
    hom_spoofs_blocked = 0
    hom_spoofs_unflagged = 0
    naive_skel_false_joins = 0
    for idx, id_spoof in enumerate(spoof_ids):
        dec, rec_id = uc8b_guarded_identity_join(id_spoof)
        if rec_id is not None:
            hom_false_joins += 1
        elif dec == "REJECT_CONFUSABLE_SPOOF":
            hom_spoofs_blocked += 1
        else:
            hom_spoofs_unflagged += 1

        _, naive_id = naive_skeleton_join(id_spoof)
        if naive_id is not None:
            naive_skel_false_joins += 1

    hom_auth_true_joins = 0
    for idx, id_lat in enumerate(auth_ids):
        dec, rec_id = uc8b_guarded_identity_join(id_lat)
        if dec == "ALLOW_EXACT" and rec_id == idx:
            hom_auth_true_joins += 1

    hom_unknown_probes = 200
    hom_unknown_false_joins = 0
    for idx in range(hom_unknown_probes):
        _, rec_id = uc8b_guarded_identity_join(f"unknown_user_{idx}_z")
        if rec_id is not None:
            hom_unknown_false_joins += 1

    # 4. High-Scale Sharded Q15 Retrieval Latency: KERN_17 AVX2 vs PyTorch 2.16 FP32 cdist+topk
    lat_rows = []
    for NP in (4096, 16384):
        pats = rng.integers(-30000, 30000, size=(NP, DIM), dtype=np.int16)
        q15 = rng.integers(-30000, 30000, size=(DIM,), dtype=np.int16)
        elig = (rng.random(NP) > 0.25).astype(np.uint8)
        m8 = (BcirAsmQ15Match * 8)()
        # Exact scalar int64 verification
        lib.bcir_asm_avx2_q15_topk(q15.ctypes.data_as(i16p), pats.ctypes.data_as(i16p), elig.ctypes.data_as(u8p), NP, DIM, 8, m8, 8, ctypes.byref(mc))
        diffs = pats.astype(np.int64) - q15.astype(np.int64)[None, :]
        d2_ref = (diffs * diffs).sum(axis=1)
        d2_ref[elig == 0] = np.iinfo(np.int64).max
        ref_top8 = np.argsort(d2_ref, kind="stable")[:8]
        exact_0bit = all(int(m8[k].index) == int(ref_top8[k]) and int(m8[k].squared_distance) == int(d2_ref[ref_top8[k]]) for k in range(8))
        assert exact_0bit, f"KERN_17 exact parity failed at N={NP}"

        def bench_us(fn, iters=30):
            for _ in range(5):
                fn()
            ts = []
            for _ in range(iters):
                t0 = time.perf_counter()
                fn()
                ts.append((time.perf_counter() - t0) * 1e6)
            return float(np.median(ts))

        t_bcir_us = bench_us(lambda: lib.bcir_asm_avx2_q15_topk(
            q15.ctypes.data_as(i16p), pats.ctypes.data_as(i16p), elig.ctypes.data_as(u8p), NP, DIM, 8, m8, 8, ctypes.byref(mc)))
        pf = torch.from_numpy(pats.astype(np.float32))
        qf = torch.from_numpy(q15.astype(np.float32)).unsqueeze(0)
        em = torch.from_numpy(elig.astype(bool))
        def pt_rag():
            d2 = (pf - qf).pow(2).sum(dim=-1)
            d2.masked_fill_(~em, float("inf"))
            return torch.topk(d2, 8, largest=False)
        t_pt_us = bench_us(pt_rag)
        lat_rows.append({
            "n_patterns": NP, "dim": DIM, "top_k": 8,
            "exact_0bit_vs_int64": exact_0bit,
            "bcir_kern17_us": round(t_bcir_us, 1),
            "pytorch_fp32_us": round(t_pt_us, 1),
            "speedup_vs_pytorch": round(t_pt_us / t_bcir_us, 2),
            "storage_q15_kib": round(NP * DIM * 2 / 1024.0, 1),
            "storage_fp32_kib": round(NP * DIM * 4 / 1024.0, 1),
        })
        print(f"  KERN_17 N={NP:5d} D={DIM}: BCIR={t_bcir_us:6.1f} us | PyTorch FP32={t_pt_us:7.1f} us | BCIR {t_pt_us/t_bcir_us:.2f}x faster (0-bit exact={exact_0bit}, 2x less RAM)")

    print(
        f"  Relational checks: Directional Top-1 (same lowest-idx tie policy) = {kern17_dir_top1}/64 vs bag {bag_dir_top1}/64 | "
        f"Strict-Margin Discrimination = {kern17_strict_margin}/64 vs bag {bag_strict_margin}/64 | "
        f"Fixed-Weight Switches: Latin={lat_sw_ok}/16, Greek={grk_sw_ok}/16 | "
        f"Auth Leaks={auth_leaks}/160 | Homoglyph Join Gate: false_joins={hom_false_joins}/1200 "
        f"(blocked={hom_spoofs_blocked}/1200, naive_skel_false_joins={naive_skel_false_joins}/1200, "
        f"auth_true_joins={hom_auth_true_joins}/1200, unknown_false_joins={hom_unknown_false_joins}/{hom_unknown_probes})"
    )
    return {
        "reversed_field_64": {
            "bcir_kern17_role_top1": kern17_dir_top1,
            "pytorch_bag_top1": bag_dir_top1,
            "bcir_kern17_strict_margin": kern17_strict_margin,
            "pytorch_bag_strict_margin": bag_strict_margin,
            "tie_policy": "full_candidate_lowest_index",
            "total": 64,
        },
        "fixed_weight_switches": {"latin_ok": lat_sw_ok, "latin_total": 16, "greek_ok": grk_sw_ok, "greek_total": 16, "parametric_only_expected": 0},
        "authority_premask_gate": {"leaks": auth_leaks, "denied_probes": 160},
        "homoglyph_confusable_gate": {
            "gate_policy": "uc8b_exact_nfc_with_uts39_skeleton_spoof_reject",
            "spoof_probes": 1200,
            "false_joins": hom_false_joins,
            "spoofs_blocked": hom_spoofs_blocked,
            "spoofs_unflagged": hom_spoofs_unflagged,
            "naive_skeleton_baseline_false_joins": naive_skel_false_joins,
            "authentic_probes": 1200,
            "authentic_true_joins": hom_auth_true_joins,
            "unknown_probes": hom_unknown_probes,
            "unknown_false_joins": hom_unknown_false_joins,
        },
        "sharded_latency": lat_rows,
    }


def main():
    lib = load_lib(WORK / "lib/libbcir_avx2_mixer.so")
    out_dir = WORK / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    r3a = run_track3a_native_unicode()
    r3b = run_track3b_staged_unicode_transfer(lib)
    r3c = run_track3c_q15_relational_rag(lib)
    payload = {"track3a_native_unicode": r3a, "track3b_staged_transfer": r3b, "track3c_q15_relational_rag": r3c}
    (out_dir / "track3_unicode_slm_relational_rag.json").write_text(json.dumps(payload, indent=2) + "\n")
    print(f"\nSaved {out_dir / 'track3_unicode_slm_relational_rag.json'}")


if __name__ == "__main__":
    main()
