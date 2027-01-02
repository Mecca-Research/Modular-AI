"""Python ctypes wrapper for libbcir_avx2_mixer.so (BCIR Haswell-EP AVX2+FMA+F16C Engine)."""
from __future__ import annotations

import ctypes
from pathlib import Path
import numpy as np

AMIX_GQA = 0
AMIX_MPK = 1
AMIX_WEDGE = 2
AMIX_WEDGE_ONORM = 3
AMIX_WEDGE_GNORM = 4
AMIX_WEDGE_GNORM_T1 = 5
AMIX_MAX_LAYERS = 64


class AmixSpec(ctypes.Structure):
    _fields_ = [
        ("vocab", ctypes.c_uint32),
        ("width", ctypes.c_uint32),
        ("heads", ctypes.c_uint32),
        ("kvheads", ctypes.c_uint32),
        ("layers", ctypes.c_uint32),
        ("ff", ctypes.c_uint32),
        ("batch", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("layer_mixer", ctypes.c_uint32 * AMIX_MAX_LAYERS),
        ("mpk_states", ctypes.c_uint32),
        ("wedge_rank", ctypes.c_uint32),
        ("rope_base", ctypes.c_double),
        ("rms_eps", ctypes.c_double),
        ("feat_dim", ctypes.c_uint32),
        ("tied", ctypes.c_uint32),
        ("feat_gate", ctypes.c_double),
        ("mup_d_base", ctypes.c_uint32),
        ("mm_mode", ctypes.c_uint32),
        ("use_f16c_adamw", ctypes.c_uint32),
        ("threads", ctypes.c_uint32),
        ("seed", ctypes.c_uint64),
    ]


class AmixTensorInfo(ctypes.Structure):
    _fields_ = [
        ("offset", ctypes.c_size_t),
        ("rows", ctypes.c_size_t),
        ("cols", ctypes.c_size_t),
        ("layer", ctypes.c_int),
        ("is_layer_mat", ctypes.c_int),
        ("no_decay", ctypes.c_int),
        ("name", ctypes.c_char * 48),
    ]


class BcirAsmQ15Match(ctypes.Structure):
    _fields_ = [
        ("index", ctypes.c_uint32),
        ("squared_distance", ctypes.c_uint64),
    ]


def load_lib(so_path: str | Path) -> ctypes.CDLL:
    lib = ctypes.CDLL(str(so_path))
    vp = ctypes.c_void_p
    f32p = ctypes.POINTER(ctypes.c_float)
    f64p = ctypes.POINTER(ctypes.c_double)
    u32p = ctypes.POINTER(ctypes.c_uint32)
    u8p = ctypes.POINTER(ctypes.c_uint8)
    i16p = ctypes.POINTER(ctypes.c_int16)

    lib.amix_create.argtypes = [ctypes.POINTER(AmixSpec)]
    lib.amix_create.restype = vp
    lib.amix_destroy.argtypes = [vp]
    lib.amix_destroy.restype = None

    lib.amix_set_vocab_feats.argtypes = [vp, f32p]
    lib.amix_set_vocab_feats.restype = ctypes.c_int
    lib.amix_set_feat_gate.argtypes = [vp, ctypes.c_double]
    lib.amix_set_feat_gate.restype = ctypes.c_int

    lib.amix_param_count.argtypes = [vp]
    lib.amix_param_count.restype = ctypes.c_size_t
    lib.amix_tensor_count.argtypes = [vp]
    lib.amix_tensor_count.restype = ctypes.c_size_t
    lib.amix_tensor_info_at.argtypes = [vp, ctypes.c_size_t, ctypes.POINTER(AmixTensorInfo)]
    lib.amix_tensor_info_at.restype = ctypes.c_int
    lib.amix_weights_ptr.argtypes = [vp]
    lib.amix_weights_ptr.restype = f32p
    lib.amix_grads_ptr.argtypes = [vp]
    lib.amix_grads_ptr.restype = f32p
    lib.amix_opt_state_bytes.argtypes = [vp]
    lib.amix_opt_state_bytes.restype = ctypes.c_size_t
    lib.amix_workspace_bytes.argtypes = [vp]
    lib.amix_workspace_bytes.restype = ctypes.c_size_t
    lib.amix_reset_opt.argtypes = [vp]
    lib.amix_reset_opt.restype = None

    lib.amix_forward.argtypes = [vp, u32p, ctypes.c_uint32, ctypes.c_uint32, f32p]
    lib.amix_forward.restype = ctypes.c_int
    lib.amix_loss_backward.argtypes = [vp, u32p, u32p, ctypes.c_uint32, ctypes.c_uint32, f64p]
    lib.amix_loss_backward.restype = ctypes.c_int
    lib.amix_opt_step.argtypes = [
        vp, ctypes.c_double, ctypes.c_double, ctypes.c_double,
        ctypes.c_double, ctypes.c_double, ctypes.c_double, f64p,
    ]
    lib.amix_opt_step.restype = ctypes.c_int
    lib.amix_train_steps.argtypes = [
        vp, u32p, u32p, f64p, ctypes.c_size_t,
        ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
        f64p, f64p, f64p,
    ]
    lib.amix_train_steps.restype = ctypes.c_int
    lib.amix_eval_dataset.argtypes = [
        vp, u32p, u32p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32,
        u8p, f64p, f64p, f64p,
    ]
    lib.amix_eval_dataset.restype = ctypes.c_int

    lib.amix_decode_create.argtypes = [vp, ctypes.c_uint32, ctypes.c_int]
    lib.amix_decode_create.restype = vp
    lib.amix_decode_destroy.argtypes = [vp]
    lib.amix_decode_destroy.restype = None
    lib.amix_decode_reset.argtypes = [vp]
    lib.amix_decode_reset.restype = None
    lib.amix_decode_step.argtypes = [vp, ctypes.c_uint32, f32p]
    lib.amix_decode_step.restype = ctypes.c_int
    lib.amix_decode_kv_state_bytes.argtypes = [vp]
    lib.amix_decode_kv_state_bytes.restype = ctypes.c_size_t

    lib.amix_save_checkpoint.argtypes = [vp, ctypes.c_char_p]
    lib.amix_save_checkpoint.restype = ctypes.c_int
    lib.amix_load_checkpoint.argtypes = [vp, ctypes.c_char_p]
    lib.amix_load_checkpoint.restype = ctypes.c_int

    # Haswell-EP v4 getters + KERN_16 Tropical pruning telemetry
    lib.amix_thp_enabled.argtypes = [vp]
    lib.amix_thp_enabled.restype = ctypes.c_int
    lib.amix_prepack_mode.argtypes = [vp]
    lib.amix_prepack_mode.restype = ctypes.c_int
    lib.amix_lmh_strip_rows.argtypes = [vp]
    lib.amix_lmh_strip_rows.restype = ctypes.c_size_t
    lib.amix_hot_thp_bytes.argtypes = [vp]
    lib.amix_hot_thp_bytes.restype = ctypes.c_size_t

    u64p = ctypes.POINTER(ctypes.c_uint64)
    lib.bcir_asm_avx2_flash_gqa_prune_stats.argtypes = [u64p, u64p, u64p, u64p, ctypes.c_int]
    lib.bcir_asm_avx2_flash_gqa_prune_stats.restype = None

    # Direct KERN_13..17 + pool bindings for microbenchmarking & Track 3
    lib.bcir_tensor_pool_size.argtypes = [ctypes.c_size_t]
    lib.bcir_tensor_pool_size.restype = ctypes.c_size_t
    lib.bcir_tensor_pool_init.argtypes = [vp, ctypes.c_size_t, ctypes.c_size_t]
    lib.bcir_tensor_pool_init.restype = vp
    lib.bcir_tensor_pool_stop.argtypes = [vp]
    lib.bcir_tensor_pool_stop.restype = None

    lib.bcir_asm_avx2_available.argtypes = []
    lib.bcir_asm_avx2_available.restype = ctypes.c_int
    lib.bcir_asm_avx2_mm_fused_pool.argtypes = [
        vp, ctypes.c_int, ctypes.c_int, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
        ctypes.c_float, f32p, f32p, ctypes.c_float, f32p,
    ]
    lib.bcir_asm_avx2_mm_fused_pool.restype = None
    lib.bcir_asm_avx2_ce_loss_pool.argtypes = [
        vp, ctypes.c_size_t, ctypes.c_size_t, f32p, u32p, f32p, f64p,
    ]
    lib.bcir_asm_avx2_ce_loss_pool.restype = ctypes.c_double
    lib.bcir_asm_avx2_mpk_scan_ws_doubles.argtypes = [
        ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
    ]
    lib.bcir_asm_avx2_mpk_scan_ws_doubles.restype = ctypes.c_size_t
    lib.bcir_asm_avx2_mpk_scan_fwd_pool.argtypes = [
        vp, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
        f32p, f32p, f32p, f32p, f32p, f32p, f32p, f32p, f32p, f32p, f64p,
    ]
    lib.bcir_asm_avx2_mpk_scan_fwd_pool.restype = None
    lib.bcir_asm_avx2_mpk_scan_bwd_pool.argtypes = [
        vp, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
        f32p, f32p, f32p, f32p, f32p, f32p, f32p, f32p, f32p, f32p,
        f32p, f32p, f32p, f32p, f32p, f32p, f32p, f32p, f32p, f64p,
    ]
    lib.bcir_asm_avx2_mpk_scan_bwd_pool.restype = None
    lib.bcir_asm_avx2_wedge_fwd_pool.argtypes = [
        vp, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, f32p, f32p, f32p, f32p,
    ]
    lib.bcir_asm_avx2_wedge_fwd_pool.restype = None
    lib.bcir_asm_avx2_wedge_bwd_pool.argtypes = [
        vp, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, f32p, f32p, f32p, f32p, f32p, f32p,
    ]
    lib.bcir_asm_avx2_wedge_bwd_pool.restype = None
    lib.bcir_asm_avx2_flash_gqa_fwd_pool.argtypes = [
        vp, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
        ctypes.c_float, f32p, f32p, f32p, f32p, f32p,
    ]
    lib.bcir_asm_avx2_flash_gqa_fwd_pool.restype = None
    lib.bcir_asm_avx2_flash_gqa_bwd_pool.argtypes = [
        vp, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
        ctypes.c_float, f32p, f32p, f32p, f32p, f32p, f32p, f32p, f32p, f32p,
    ]
    lib.bcir_asm_avx2_flash_gqa_bwd_pool.restype = None
    lib.bcir_asm_avx2_q15_topk.argtypes = [
        i16p, i16p, u8p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
        ctypes.POINTER(BcirAsmQ15Match), ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
    ]
    lib.bcir_asm_avx2_q15_topk.restype = ctypes.c_int
    return lib


MIXER_MAP = {
    "gqa": AMIX_GQA,
    "mpk": AMIX_MPK,
    "wedge": AMIX_WEDGE,
    "wedge_onorm": AMIX_WEDGE_ONORM,
    "wedge_gnorm": AMIX_WEDGE_GNORM,
    "wedge_gnorm_t1": AMIX_WEDGE_GNORM_T1,
}


def make_spec(
    *,
    mixers: list[str],
    vocab: int,
    width: int,
    heads: int,
    kvheads: int,
    ff: int,
    batch: int,
    time: int,
    mpk_states: int = 16,
    wedge_rank: int = 22,
    rope_base: float = 10000.0,
    rms_eps: float = 1e-5,
    feat_dim: int = 0,
    tied: int = 0,
    feat_gate: float = 0.0,
    mup_d_base: int = 128,
    mm_mode: int = 0,
    use_f16c_adamw: int = 0,
    threads: int = 2,
    seed: int = 101,
) -> AmixSpec:
    spec = AmixSpec()
    spec.vocab = vocab
    spec.width = width
    spec.heads = heads
    spec.kvheads = kvheads
    spec.layers = len(mixers)
    spec.ff = ff
    spec.batch = batch
    spec.time = time
    for i, m in enumerate(mixers):
        spec.layer_mixer[i] = MIXER_MAP[m]
    spec.mpk_states = mpk_states
    spec.wedge_rank = wedge_rank
    spec.rope_base = rope_base
    spec.rms_eps = rms_eps
    spec.feat_dim = feat_dim
    spec.tied = tied
    spec.feat_gate = feat_gate
    spec.mup_d_base = mup_d_base
    spec.mm_mode = mm_mode
    spec.use_f16c_adamw = use_f16c_adamw
    spec.threads = threads
    spec.seed = seed
    return spec


class AmixModel:
    def __init__(self, lib: ctypes.CDLL, spec: AmixSpec):
        self.lib = lib
        self.spec = spec
        self.ptr = lib.amix_create(ctypes.byref(spec))
        if not self.ptr:
            raise RuntimeError("amix_create failed")
        self.n_params = int(lib.amix_param_count(self.ptr))
        self.n_tensors = int(lib.amix_tensor_count(self.ptr))

    def close(self):
        if self.ptr:
            self.lib.amix_destroy(self.ptr)
            self.ptr = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def layout(self) -> list[dict]:
        out = []
        info = AmixTensorInfo()
        for i in range(self.n_tensors):
            assert self.lib.amix_tensor_info_at(self.ptr, i, ctypes.byref(info)) == 0
            out.append(
                {
                    "name": info.name.decode("ascii"),
                    "offset": int(info.offset),
                    "rows": int(info.rows),
                    "cols": int(info.cols),
                    "layer": int(info.layer),
                    "is_layer_mat": bool(info.is_layer_mat),
                    "no_decay": bool(info.no_decay),
                }
            )
        return out

    def weights_view(self) -> np.ndarray:
        ptr = self.lib.amix_weights_ptr(self.ptr)
        return np.ctypeslib.as_array(ptr, shape=(self.n_params,))

    def grads_view(self) -> np.ndarray:
        ptr = self.lib.amix_grads_ptr(self.ptr)
        return np.ctypeslib.as_array(ptr, shape=(self.n_params,))

    def set_vocab_feats(self, feats: np.ndarray):
        arr = np.ascontiguousarray(feats, dtype=np.float32)
        rc = self.lib.amix_set_vocab_feats(self.ptr, arr.ctypes.data_as(ctypes.POINTER(ctypes.c_float)))
        if rc != 0:
            raise RuntimeError(f"amix_set_vocab_feats rc={rc}")

    def set_feat_gate(self, gate: float):
        assert self.lib.amix_set_feat_gate(self.ptr, ctypes.c_double(gate)) == 0

    def opt_state_bytes(self) -> int:
        return int(self.lib.amix_opt_state_bytes(self.ptr))

    def workspace_bytes(self) -> int:
        return int(self.lib.amix_workspace_bytes(self.ptr))

    def thp_enabled(self) -> int:
        return int(self.lib.amix_thp_enabled(self.ptr))

    def prepack_mode(self) -> int:
        return int(self.lib.amix_prepack_mode(self.ptr))

    def lmh_strip_rows(self) -> int:
        return int(self.lib.amix_lmh_strip_rows(self.ptr))

    def hot_thp_bytes(self) -> int:
        return int(self.lib.amix_hot_thp_bytes(self.ptr))

    def flash_gqa_prune_stats(self, reset: bool = False) -> dict:
        ft = ctypes.c_uint64(0)
        fp = ctypes.c_uint64(0)
        bt = ctypes.c_uint64(0)
        bp = ctypes.c_uint64(0)
        self.lib.bcir_asm_avx2_flash_gqa_prune_stats(
            ctypes.byref(ft), ctypes.byref(fp), ctypes.byref(bt), ctypes.byref(bp),
            1 if reset else 0,
        )
        return {
            "fwd_total": int(ft.value),
            "fwd_pruned": int(fp.value),
            "fwd_pruned_pct": (100.0 * fp.value / ft.value) if ft.value else 0.0,
            "bwd_total": int(bt.value),
            "bwd_pruned": int(bp.value),
            "bwd_pruned_pct": (100.0 * bp.value / bt.value) if bt.value else 0.0,
        }

    def forward(self, tokens: np.ndarray) -> np.ndarray:
        tk = np.ascontiguousarray(tokens, dtype=np.uint32)
        B, T = tk.shape
        out = np.empty((B, T, self.spec.vocab), dtype=np.float32)
        rc = self.lib.amix_forward(
            self.ptr,
            tk.ctypes.data_as(ctypes.POINTER(ctypes.c_uint32)),
            B,
            T,
            out.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        )
        if rc != 0:
            raise RuntimeError(f"amix_forward rc={rc}")
        return out

    def loss_backward(self, tokens: np.ndarray, targets: np.ndarray) -> float:
        tk = np.ascontiguousarray(tokens, dtype=np.uint32)
        tg = np.ascontiguousarray(targets, dtype=np.uint32)
        B, T = tk.shape
        loss = ctypes.c_double(0.0)
        rc = self.lib.amix_loss_backward(
            self.ptr,
            tk.ctypes.data_as(ctypes.POINTER(ctypes.c_uint32)),
            tg.ctypes.data_as(ctypes.POINTER(ctypes.c_uint32)),
            B,
            T,
            ctypes.byref(loss),
        )
        if rc != 0:
            raise RuntimeError(f"amix_loss_backward rc={rc}")
        return float(loss.value)

    def opt_step(
        self,
        lr: float,
        beta1: float = 0.9,
        beta2: float = 0.95,
        eps: float = 1e-8,
        wd: float = 0.1,
        clip: float = 1.0,
    ) -> float:
        gn = ctypes.c_double(0.0)
        rc = self.lib.amix_opt_step(
            self.ptr, lr, beta1, beta2, eps, wd, clip, ctypes.byref(gn)
        )
        if rc != 0:
            raise RuntimeError(f"amix_opt_step rc={rc}")
        return float(gn.value)

    def train_steps(
        self,
        tokens_seq: np.ndarray,
        targets_seq: np.ndarray,
        lrs: np.ndarray,
        *,
        beta1: float = 0.9,
        beta2: float = 0.95,
        eps: float = 1e-8,
        wd: float = 0.1,
        clip: float = 1.0,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        tk = np.ascontiguousarray(tokens_seq, dtype=np.uint32)
        tg = np.ascontiguousarray(targets_seq, dtype=np.uint32)
        lr_arr = np.ascontiguousarray(lrs, dtype=np.float64)
        n_steps = len(lr_arr)
        losses = np.empty(n_steps, dtype=np.float64)
        step_ms = np.empty(n_steps, dtype=np.float64)
        gnorms = np.empty(n_steps, dtype=np.float64)
        rc = self.lib.amix_train_steps(
            self.ptr,
            tk.ctypes.data_as(ctypes.POINTER(ctypes.c_uint32)),
            tg.ctypes.data_as(ctypes.POINTER(ctypes.c_uint32)),
            lr_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            n_steps,
            beta1,
            beta2,
            eps,
            wd,
            clip,
            losses.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            step_ms.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            gnorms.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        )
        if rc != 0:
            raise RuntimeError(f"amix_train_steps rc={rc}")
        return losses, step_ms, gnorms

    def eval_dataset(
        self,
        tokens_seq: np.ndarray,
        targets_seq: np.ndarray,
        tok_byte_lens: np.ndarray | None = None,
    ) -> dict:
        tk = np.ascontiguousarray(tokens_seq, dtype=np.uint32)
        tg = np.ascontiguousarray(targets_seq, dtype=np.uint32)
        n_batches, B, T = tk.shape
        tb_ptr = None
        if tok_byte_lens is not None:
            tb = np.ascontiguousarray(tok_byte_lens, dtype=np.uint8)
            tb_ptr = tb.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8))
        ce = ctypes.c_double(0.0)
        acc = ctypes.c_double(0.0)
        bpb = ctypes.c_double(0.0)
        rc = self.lib.amix_eval_dataset(
            self.ptr,
            tk.ctypes.data_as(ctypes.POINTER(ctypes.c_uint32)),
            tg.ctypes.data_as(ctypes.POINTER(ctypes.c_uint32)),
            n_batches,
            B,
            T,
            tb_ptr,
            ctypes.byref(ce),
            ctypes.byref(acc),
            ctypes.byref(bpb),
        )
        if rc != 0:
            raise RuntimeError(f"amix_eval_dataset rc={rc}")
        return {"ce": float(ce.value), "acc": float(acc.value), "bpb": float(bpb.value)}

    def save_checkpoint(self, path: str | Path):
        rc = self.lib.amix_save_checkpoint(self.ptr, str(path).encode("utf-8"))
        if rc != 0:
            raise RuntimeError(f"amix_save_checkpoint rc={rc}")

    def load_checkpoint(self, path: str | Path):
        rc = self.lib.amix_load_checkpoint(self.ptr, str(path).encode("utf-8"))
        if rc != 0:
            raise RuntimeError(f"amix_load_checkpoint rc={rc}")

    def create_decoder(self, max_ctx: int, use_f16c: bool = True) -> "AmixDecoder":
        return AmixDecoder(self, max_ctx, use_f16c)


class AmixDecoder:
    def __init__(self, model: AmixModel, max_ctx: int, use_f16c: bool = True):
        self.model = model
        self.lib = model.lib
        self.ptr = self.lib.amix_decode_create(model.ptr, max_ctx, 1 if use_f16c else 0)
        if not self.ptr:
            raise RuntimeError("amix_decode_create failed")
        self.vocab = model.spec.vocab
        self._out = np.empty(self.vocab, dtype=np.float32)

    def close(self):
        if self.ptr:
            self.lib.amix_decode_destroy(self.ptr)
            self.ptr = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def reset(self):
        self.lib.amix_decode_reset(self.ptr)

    def kv_state_bytes(self) -> int:
        return int(self.lib.amix_decode_kv_state_bytes(self.ptr))

    def step(self, token: int, return_logits: bool = True) -> np.ndarray | None:
        out_ptr = (
            self._out.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
            if return_logits
            else None
        )
        rc = self.lib.amix_decode_step(self.ptr, int(token), out_ptr)
        if rc != 0:
            raise RuntimeError(f"amix_decode_step rc={rc}")
        return self._out.copy() if return_logits else None
