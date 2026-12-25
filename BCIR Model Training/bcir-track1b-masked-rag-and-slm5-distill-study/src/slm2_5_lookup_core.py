#!/usr/bin/env python3
"""Track 1 (SLM-2..5): Source-Authorized, Priced, Sharded, DER-Certified Lookup Core.

Wired directly to BCIR's merged database, Unicode, cost, ASN.1, and native C11 AI kernels:
  - `training/tools/db/sources.py` (PR #851 offline source registry & admission/fetch)
  - `training/tools/plan.py` (4 existing legality rules + 12-axis CostModel)
  - `training/tools/bcir_native.py` (`bcir_ai_q15_topk`, `bcir_ai_quantize_q8_f64`, `bcir_ai_q8_rows_dot_f64`)
  - `training/tools/embed_chunks.py` (`LexicalHashProvider`, `quantize_q15`)
  - `bcir/kbcir/cost.py` (`CostVector`, `Theta`, `DIMS`, `couple`)
  - `bcir/asn1/` (`Module`, `Sequence`, `SequenceOf`, `Strictness.DER/BER`, `unicode_record.load_records`)
  - `bcir/hosted/training/unicode_normalize.py` (`nfc_lf`, never host `unicodedata`)
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from array import array
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from build_track1b_engine import resolve_bcir_root

BCIR_ROOT = resolve_bcir_root()
BCIR_TOOLS = BCIR_ROOT / "training" / "tools"
for _p in (str(BCIR_ROOT), str(BCIR_TOOLS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import bcir_native  # noqa: E402
import embed_chunks  # noqa: E402
import plan as bcir_plan  # noqa: E402
from bcir.asn1 import unicode_record as der_uc  # noqa: E402
from bcir.asn1.codec import Strictness  # noqa: E402
from bcir.asn1.constraints import Size, ValueRange  # noqa: E402
from bcir.asn1.schema import Component, Module, Primitive, Sequence, SequenceOf  # noqa: E402
from bcir.asn1.tags import Asn1Error, Universal  # noqa: E402
from bcir.hosted.training.unicode_normalize import nfc_lf  # noqa: E402
from bcir.kbcir.cost import DIMS, CostVector, Theta  # noqa: E402
from db import sources as bcir_sources  # noqa: E402

# ---------------------------------------------------------------------------
# Constants (SLM_ROADMAP.md §2.3, §2.4, §2.7, §2.8, §6)
# ---------------------------------------------------------------------------
BCIR_AI_MAX_PATTERNS = 65536
BCIR_AI_MAX_DIMENSION = 4096
BCIR_AI_MAX_TOP_K = 1024
Q8_MAX_ELEMENTS = 1 << 26
CASCADE_FANOUT_B = 8

# Append-only extension of BCIR's `plan.LEGALITY_RULES` (SLM-2 §2.7)
SLM2_APPENDED_RULES = ("binding", "space", "generation", "bounds", "fanout", "engine")
LEGALITY_RULES_SLM2 = bcir_plan.LEGALITY_RULES + SLM2_APPENDED_RULES

# Frozen Q8 fixed-point factor slopes (256 == x1.0 identity at Theta.cool()).
# Coupling scales existing non-zero axes via `CostVector.couple`; it can NEVER
# invent a cost on zero axes (`fabric`, `sync`, `reliability`, `security`).
THETA_Q8_SLOPES: dict[str, tuple[str, int]] = {
    "compute": ("thermal", 2),       # +2/256 per thermal point -> x1.625 at thermal=80
    "memory": ("mem_pressure", 3),   # +3/256 per mem_pressure point -> x1.9375 at mem_pressure=80
    "compile": ("contention", 1),    # +1/256 per contention point
    "thermal": ("thermal", 4),
    "power": ("power", 4),
    "contention": ("contention", 4),
}


def theta_factor(theta: Theta) -> tuple[int, ...]:
    """Frozen Q8 context-factor vector (256 == x1.0) consumed by `CostVector.couple`."""
    factors: list[int] = []
    for dim_name in DIMS:
        spec = THETA_Q8_SLOPES.get(dim_name)
        if spec is None:
            factors.append(256)
        else:
            field_name, slope = spec
            pressure = int(getattr(theta, field_name))
            if not 0 <= pressure <= 100:
                raise ValueError(f"Theta.{field_name} out of range 0..100: {pressure}")
            factors.append(256 + pressure * slope)
    return tuple(factors)


def canonical_sha256(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# Spy Access Counter (Proves zero unauthorized byte reads on refused requests)
# ---------------------------------------------------------------------------
@dataclass
class AccessSpy:
    code_bytes_read: int = 0
    catalog_bytes_read: int = 0
    kernel_calls: int = 0
    fetch_calls: int = 0

    @property
    def total_bytes_read(self) -> int:
        return self.code_bytes_read + self.catalog_bytes_read


# ---------------------------------------------------------------------------
# SLM-3: Sharded Q15 Space & Exact Two-Space Fusion (cascade(b) and sum)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SpaceManifest:
    space_name: str
    model: str
    revision: str
    dim: int
    rows_total: int
    shard_size: int
    corpus_digest: str
    generation: str
    stored_engine_columns: tuple[str, ...]
    digest: str


def l2_unit(vec: list[float]) -> list[float]:
    nrm = embed_chunks.l2_norm(vec)
    return [v / nrm for v in vec] if nrm > 0.0 else [0.0] * len(vec)


def encode_unit_q15(provider: Any, text: str) -> array:
    raw = provider.encode([text])[0]
    return embed_chunks.quantize_q15([l2_unit(raw)])


@dataclass
class ShardedQ15Space:
    manifest: SpaceManifest
    ids: tuple[str, ...]
    shards: tuple[array, ...]         # each shard has <= shard_size * dim int16 codes ([-32767, 32767])
    shard_row_counts: tuple[int, ...]
    f32_rows: list[list[float]] | None = None

    @classmethod
    def build_from_vectors(
        cls,
        *,
        space_name: str,
        model: str,
        revision: str,
        vectors: list[list[float]],
        ids: tuple[str, ...],
        corpus_digest: str,
        generation: str,
        stored_engine_columns: tuple[str, ...] = (),
        shard_size: int = BCIR_AI_MAX_PATTERNS,
        keep_f32: bool = False,
    ) -> "ShardedQ15Space":
        n = len(vectors)
        if n != len(ids):
            raise ValueError("vectors and ids length mismatch")
        dim = len(vectors[0]) if n else 0
        unit_vecs = [l2_unit(v) for v in vectors]
        shards: list[array] = []
        counts: list[int] = []
        h = hashlib.sha256()
        for base in range(0, n, shard_size):
            end = min(n, base + shard_size)
            buf = embed_chunks.quantize_q15(unit_vecs[base:end])
            shards.append(buf)
            counts.append(end - base)
            h.update(buf.tobytes())
        h.update(canonical_sha256({"ids": ids, "model": model, "rev": revision, "dim": dim}).encode("ascii"))
        man = SpaceManifest(
            space_name=space_name,
            model=model,
            revision=revision,
            dim=dim,
            rows_total=n,
            shard_size=shard_size,
            corpus_digest=corpus_digest,
            generation=generation,
            stored_engine_columns=tuple(sorted(stored_engine_columns)),
            digest=h.hexdigest(),
        )
        return cls(
            manifest=man,
            ids=ids,
            shards=tuple(shards),
            shard_row_counts=tuple(counts),
            f32_rows=([list(v) for v in vectors] if keep_f32 else None),
        )


def _q15_dist_u64(q: array, codes: array, row: int, dim: int) -> int:
    off = row * dim
    acc = 0
    for j in range(dim):
        diff = int(q[j]) - int(codes[off + j])
        acc += diff * diff
    return acc


def sharded_q15_topk_reference(
    query: array,
    space: ShardedQ15Space,
    *,
    eligible_rows: tuple[int, ...] | list[int],
    top_k: int,
    spy: AccessSpy | None = None,
) -> list[tuple[int, int]]:
    """Exact unsharded pure-Python integer uint64 squared-L2 reference ranking."""
    dim = space.manifest.dim
    scored: list[tuple[int, int]] = []
    # Map global row -> (shard_idx, local_row)
    offsets: list[int] = []
    cur = 0
    for c in space.shard_row_counts:
        offsets.append(cur)
        cur += c

    # Fast sequential lookup by shard
    n_sh = len(space.shards)
    for r in eligible_rows:
        # Locate shard
        si = r // space.manifest.shard_size if space.manifest.shard_size > 0 else 0
        if si >= n_sh or r < offsets[si] or r >= offsets[si] + space.shard_row_counts[si]:
            # Fallback scan for non-uniform shards
            si = 0
            while si + 1 < n_sh and r >= offsets[si + 1]:
                si += 1
        local = r - offsets[si]
        d = _q15_dist_u64(query, space.shards[si], local, dim)
        if spy is not None:
            spy.code_bytes_read += dim * 2
        scored.append((d, r))
    scored.sort(key=lambda pair: (pair[0], pair[1]))
    return [(row, dist) for dist, row in scored[:top_k]]


def sharded_q15_topk_native(
    query: array,
    space: ShardedQ15Space,
    *,
    eligible_rows: tuple[int, ...] | list[int],
    top_k: int,
    spy: AccessSpy | None = None,
) -> list[tuple[int, int]]:
    """Exact sharded C11 `bcir_ai_q15_topk` across <= 65,536-row shards (SLM-3)."""
    dim = space.manifest.dim
    # Partition eligible rows per shard in ascending order
    by_shard: list[list[int]] = [[] for _ in space.shards]
    offsets: list[int] = []
    cur = 0
    for c in space.shard_row_counts:
        offsets.append(cur)
        cur += c
    n_sh = len(space.shards)
    for r in eligible_rows:
        si = r // space.manifest.shard_size if space.manifest.shard_size > 0 else 0
        if si >= n_sh or r < offsets[si] or r >= offsets[si] + space.shard_row_counts[si]:
            si = 0
            while si + 1 < n_sh and r >= offsets[si + 1]:
                si += 1
        by_shard[si].append(r - offsets[si])

    merged: list[tuple[int, int]] = []
    for si, (sh_codes, sh_rows, local_elig) in enumerate(
        zip(space.shards, space.shard_row_counts, by_shard)
    ):
        if not local_elig:
            continue
        k_call = min(top_k, sh_rows)
        matches = bcir_native.q15_topk(
            query,
            sh_codes,
            rows=sh_rows,
            dim=dim,
            top_k=k_call,
            eligible=local_elig,
        )
        if spy is not None:
            spy.kernel_calls += 1
            spy.code_bytes_read += len(local_elig) * dim * 2 + sh_rows
        base = offsets[si]
        for local_idx, dist in matches:
            merged.append((dist, base + local_idx))
    merged.sort(key=lambda pair: (pair[0], pair[1]))
    return [(row, dist) for dist, row in merged[:top_k]]


def sharded_q8_topk_native(
    query: array,
    space: ShardedQ15Space,
    *,
    eligible_rows: tuple[int, ...] | list[int],
    top_k: int,
    spy: AccessSpy | None = None,
) -> list[tuple[int, int]]:
    """Unprotected approximate Q8 top-k via BCIR's C11 `bcir_ai_q8_rows_dot_f64` kernel."""
    if not eligible_rows or top_k <= 0:
        return []
    dim = space.manifest.dim
    gs = bcir_native.DEFAULT_GROUP_SIZE
    if dim % gs != 0:
        raise ValueError(f"Q8 backend requires dim={dim} divisible by group_size={gs}")

    by_shard: list[list[int]] = [[] for _ in space.shards]
    offsets: list[int] = []
    cur = 0
    for c in space.shard_row_counts:
        offsets.append(cur)
        cur += c
    n_sh = len(space.shards)
    for r in eligible_rows:
        si = r // space.manifest.shard_size if space.manifest.shard_size > 0 else 0
        if si >= n_sh or r < offsets[si] or r >= offsets[si] + space.shard_row_counts[si]:
            si = 0
            while si + 1 < n_sh and r >= offsets[si + 1]:
                si += 1
        by_shard[si].append(r - offsets[si])

    inv_q15 = 1.0 / 32767.0
    scale_d2 = 32767.0 * 32767.0
    q_f = [float(x) * inv_q15 for x in query]
    q_norm2 = sum(v * v for v in q_f)

    merged: list[tuple[int, int]] = []
    for si, (sh_codes, sh_rows, local_elig) in enumerate(
        zip(space.shards, space.shard_row_counts, by_shard)
    ):
        if not local_elig:
            continue
        flat_f = [float(v) * inv_q15 for v in sh_codes]
        qt = bcir_native.quantize_q8(flat_f, group_size=gs)
        dots = bcir_native.q8_rows_dot(q_f, qt, rows=sh_rows)
        if spy is not None:
            spy.kernel_calls += 1
            spy.code_bytes_read += len(qt.codes) + len(qt.exponent_bytes_le)
        base = offsets[si]
        for loc in local_elig:
            off = loc * dim
            row_norm2 = sum(v * v for v in flat_f[off : off + dim])
            d2 = q_norm2 + row_norm2 - 2.0 * dots[loc]
            dist = max(0, int(round(d2 * scale_d2)))
            merged.append((dist, base + loc))
    merged.sort(key=lambda pair: (pair[0], pair[1]))
    return [(row, dist) for dist, row in merged[:top_k]]


def fuse_two_spaces(
    backend: str,
    query_a: array,
    space_a: ShardedQ15Space,
    query_b: array,
    space_b: ShardedQ15Space,
    *,
    eligible_rows: tuple[int, ...],
    top_k: int,
    fusion: str,
    cascade_b: int = CASCADE_FANOUT_B,
    spy: AccessSpy | None = None,
) -> list[tuple[int, int]]:
    """SLM-3 two-space fusion: `cascade(b)` or `sum`, dispatching explicitly per backend."""
    if not eligible_rows:
        return []
    dispatch = {
        "native": sharded_q15_topk_native,
        "reference": sharded_q15_topk_reference,
        "q8": sharded_q8_topk_native,
    }
    if backend not in dispatch:
        raise ValueError(f"Unsupported fusion backend: {backend!r}")
    fn = dispatch[backend]

    if fusion == "cascade":
        fan = min(cascade_b * top_k, len(eligible_rows))
        stage1 = fn(query_a, space_a, eligible_rows=eligible_rows, top_k=fan, spy=spy)
        cand_rows = tuple(sorted(r for r, _ in stage1))
        return fn(query_b, space_b, eligible_rows=cand_rows, top_k=top_k, spy=spy)

    if fusion == "sum":
        # Exact sum d_A(i) + d_B(i) for i in E; native enforces |E| <= 1024 via fanout rule
        n_e = len(eligible_rows)
        res_a = fn(query_a, space_a, eligible_rows=eligible_rows, top_k=n_e, spy=spy)
        res_b = fn(query_b, space_b, eligible_rows=eligible_rows, top_k=n_e, spy=spy)
        da = {r: d for r, d in res_a}
        db = {r: d for r, d in res_b}
        combined = [(da[r] + db[r], r) for r in eligible_rows]
        combined.sort(key=lambda pair: (pair[0], pair[1]))
        return [(r, d) for d, r in combined[:top_k]]

    raise ValueError(f"Unsupported fusion rule: {fusion!r}")


# ---------------------------------------------------------------------------
# SLM-5: Frozen BCIRQ8 Query Projection (T_q^s via bcir_ai_q8_rows_dot_f64)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FrozenQ8Projection:
    name: str
    dim_in: int
    dim_out: int
    group_size: int
    generation: str
    tensor: Any          # NativeQuantizedTensor from bcir_native.quantize_q8
    digest: str

    @classmethod
    def build(
        cls,
        *,
        name: str,
        weights_row_major: list[float],
        dim_in: int,
        dim_out: int,
        generation: str,
        group_size: int = 64,
    ) -> "FrozenQ8Projection":
        if len(weights_row_major) != dim_in * dim_out:
            raise ValueError("weights_row_major length mismatch")
        if dim_in % group_size != 0:
            raise ValueError(f"dim_in={dim_in} must be divisible by group_size={group_size}")
        qt = bcir_native.quantize_q8(weights_row_major, group_size=group_size)
        h = hashlib.sha256()
        h.update(qt.codes)
        h.update(qt.exponent_bytes_le)
        h.update(canonical_sha256({"name": name, "in": dim_in, "out": dim_out, "gen": generation}).encode("ascii"))
        return cls(
            name=name,
            dim_in=dim_in,
            dim_out=dim_out,
            group_size=group_size,
            generation=generation,
            tensor=qt,
            digest=h.hexdigest(),
        )


def project_hidden_native(h_vec: list[float], proj: FrozenQ8Projection) -> tuple[tuple[float, ...], array]:
    """u = bcir_ai_q8_rows_dot_f64(h, T_q^s); q_s = quantize_q15(u / ||u||)."""
    if len(h_vec) != proj.dim_in:
        raise ValueError(f"Hidden dim {len(h_vec)} != projection dim_in {proj.dim_in}")
    u = bcir_native.q8_rows_dot(h_vec, proj.tensor, rows=proj.dim_out)
    norm = math.sqrt(sum(v * v for v in u))
    unit = [v / norm for v in u] if norm > 0.0 else [0.0] * len(u)
    return u, embed_chunks.quantize_q15([unit])


def project_hidden_reference(h_vec: list[float], proj: FrozenQ8Projection) -> tuple[tuple[float, ...], array]:
    """Exact FP64 reference matching bcir_ai_q8_rows_dot_f64 + embed_chunks.quantize_q15."""
    if len(h_vec) != proj.dim_in:
        raise ValueError(f"Hidden dim {len(h_vec)} != projection dim_in {proj.dim_in}")
    codes = proj.tensor.codes
    exps = proj.tensor.exponents
    gs = proj.group_size
    g_per_row = proj.dim_in // gs
    out: list[float] = []
    for r in range(proj.dim_out):
        acc = 0.0
        row_off = r * proj.dim_in
        exp_off = r * g_per_row
        for j in range(proj.dim_in):
            b = codes[row_off + j]
            c = b - 256 if b >= 128 else b
            e = exps[exp_off + (j // gs)]
            acc += float(h_vec[j]) * math.ldexp(float(c), e)
        out.append(acc)
    norm = math.sqrt(sum(v * v for v in out))
    unit = [v / norm for v in out] if norm > 0.0 else [0.0] * len(out)
    return tuple(out), embed_chunks.quantize_q15([unit])


# ---------------------------------------------------------------------------
# SLM-2: LookupRequest, 6 Appended Legality Rules, Pricing & Theta Coupling
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class QuerySpec:
    space_name: str
    provider_model: str
    provider_revision: str
    provider_dim: int
    vector: array


@dataclass(frozen=True)
class LookupRequest:
    catalog_ids: tuple[str, ...]
    catalog_manifest_digest: str
    unicode_generation: str
    source_admission: bcir_sources.Admission | None
    live_registry_head: str | None
    protected: bool
    spaces: tuple[ShardedQ15Space, ...]
    queries: tuple[QuerySpec, ...]
    top_k: int
    fusion: str = "single"            # "single" | "cascade" | "sum"
    cascade_b: int = CASCADE_FANOUT_B
    objective: bcir_plan.Objective = bcir_plan.Objective.LATENCY
    require_exact: bool = True
    want_text: bool = True
    theta: Theta = field(default_factory=Theta.cool)
    predicate_engine_columns: tuple[str, ...] = ()
    compute_engine_at_query: bool = False
    projection: FrozenQ8Projection | None = None
    expected_projection_digest: str | None = None
    expected_projection_generation: str | None = None
    unicode_image_sha256: str = "043430c6f58cdadec68f45e4931f415530ceb4bf2cde7659c695f4ea99f7c1fc"
    available_backends: frozenset[str] = field(
        default_factory=lambda: frozenset({"reference", "native", "q8", "both"})
    )
    kernel_cached: bool = True
    files_touched: int = 1


@dataclass(frozen=True)
class LookupCandidate:
    backend: str
    materialize: str
    legal: bool
    refusals: tuple[str, ...]
    base_cost: CostVector
    coupled_cost: CostVector
    admitted_count: int


def slm2_legality(
    req: LookupRequest,
    backend: str,
    materialize: str,
) -> tuple[str, ...]:
    """Evaluate all 4 base BCIR rules + 6 appended SLM-2 rules BEFORE pricing or reads.

    Pure structural predicate over manifests, admissions, and kernel bounds — NEVER reads
    `req.theta` or any wall-clock measurement (cool vs hot legality identity invariant).
    """
    rows_total = len(req.catalog_ids)
    admitted = req.source_admission.rows if req.source_admission is not None else tuple(range(rows_total))
    sel = bcir_plan.Selection(
        rows=admitted,
        estimated=len(admitted),
        estimate_exact=True,
        predicates=(),
    )

    # 1..4 Base BCIR rules (`exactness`, `availability`, `coverage`, `materialization`)
    refusals = list(
        bcir_plan.legality(
            backend,
            sel,
            require_exact=req.require_exact,
            available_backends=req.available_backends,
            rows_total=rows_total,
            materialize=materialize,
            want_text=req.want_text,
        )
    )

    # 5. `binding`: space ids & corpus digest must match catalog; protected lookup needs live admission
    if req.protected and req.source_admission is None:
        refusals.append("binding: protected lookup missing live source registry admission")
    if req.source_admission is not None and req.source_admission.catalog != req.catalog_manifest_digest:
        refusals.append("binding: source admission catalog digest disagrees with open catalog")
    for sp in req.spaces:
        if sp.manifest.corpus_digest != req.catalog_manifest_digest:
            refusals.append(f"binding: space {sp.manifest.space_name} corpus digest mismatch")
        elif sp.ids != req.catalog_ids:
            refusals.append(f"binding: space {sp.manifest.space_name} row ids disagree with catalog")

    # 6. `space`: query provider (model, revision, dim) must match space manifest & projection dims
    if len(req.spaces) != len(req.queries) or not req.spaces:
        refusals.append("space: query count does not match bound space count")
    else:
        for sp, q in zip(req.spaces, req.queries):
            m = sp.manifest
            if (q.provider_model, q.provider_revision, q.provider_dim) != (m.model, m.revision, m.dim):
                refusals.append(
                    f"space: query provider ({q.provider_model}, {q.provider_revision}, {q.provider_dim}) "
                    f"disagrees with space {m.space_name} ({m.model}, {m.revision}, {m.dim})"
                )
            elif len(q.vector) != m.dim:
                refusals.append(f"space: query vector len {len(q.vector)} != space dim {m.dim}")
        if req.projection is not None and req.projection.dim_out != req.spaces[0].manifest.dim:
            refusals.append(
                f"space: projection dim_out {req.projection.dim_out} != space dim {req.spaces[0].manifest.dim}"
            )

    # 7. `generation`: unicode generation, spaces, live source registry head, and projection must agree
    if req.protected and not req.live_registry_head:
        refusals.append("generation: protected lookup requires live_registry_head")
    if req.live_registry_head and req.source_admission is not None:
        if req.source_admission.generation != req.live_registry_head:
            refusals.append("generation: stale source admission generation != live registry head")
    for sp in req.spaces:
        if sp.manifest.generation != req.unicode_generation:
            refusals.append(
                f"generation: space {sp.manifest.space_name} generation disagrees with request generation"
            )
    if req.projection is not None:
        if req.projection.generation != req.unicode_generation:
            refusals.append("generation: frozen projection generation disagrees with request generation")
        if req.expected_projection_generation and req.projection.generation != req.expected_projection_generation:
            refusals.append("generation: projection generation disagrees with expected pin")
        if req.expected_projection_digest and req.projection.digest != req.expected_projection_digest:
            refusals.append("generation: projection digest disagrees with expected pin")

    # 8. `bounds`: kernel limits checked BEFORE cost and BEFORE C ever sees the call
    if req.top_k < 1 or req.top_k > BCIR_AI_MAX_TOP_K:
        refusals.append(f"bounds: top_k={req.top_k} outside [1, {BCIR_AI_MAX_TOP_K}]")
    for sp in req.spaces:
        if sp.manifest.dim < 1 or sp.manifest.dim > BCIR_AI_MAX_DIMENSION:
            refusals.append(f"bounds: dim={sp.manifest.dim} exceeds BCIR_AI_MAX_DIMENSION={BCIR_AI_MAX_DIMENSION}")
        if any(c > BCIR_AI_MAX_PATTERNS for c in sp.shard_row_counts):
            refusals.append(f"bounds: shard row count exceeds BCIR_AI_MAX_PATTERNS={BCIR_AI_MAX_PATTERNS}")
        if backend == "q8" and sp.manifest.rows_total * sp.manifest.dim > Q8_MAX_ELEMENTS:
            refusals.append(f"bounds: q8 view elements exceed 2^26 ({Q8_MAX_ELEMENTS})")
        if backend == "q8" and (sp.manifest.dim % bcir_native.DEFAULT_GROUP_SIZE) != 0:
            refusals.append(
                f"bounds: q8 backend requires dim={sp.manifest.dim} divisible by {bcir_native.DEFAULT_GROUP_SIZE}"
            )

    # 9. `fanout`: two-space fusion fanout bounds
    if len(req.spaces) == 2:
        if req.fusion == "sum" and backend in ("native", "both") and len(admitted) > BCIR_AI_MAX_TOP_K:
            refusals.append(
                f"fanout: sum fusion on {backend} requires |E|={len(admitted)} <= {BCIR_AI_MAX_TOP_K}"
            )
        if req.fusion == "cascade" and req.cascade_b * req.top_k > BCIR_AI_MAX_TOP_K:
            refusals.append(
                f"fanout: cascade({req.cascade_b}) * top_k({req.top_k}) > {BCIR_AI_MAX_TOP_K}"
            )
        if req.fusion not in ("cascade", "sum"):
            refusals.append(f"fanout: two-space request requires cascade or sum, got {req.fusion!r}")
    elif len(req.spaces) == 1 and req.fusion != "single":
        refusals.append(f"fanout: single-space request cannot use fusion={req.fusion!r}")

    # 10. `engine`: engine columns must be pre-stored, never computed at query time;
    #     protected lookup refuses any engine (`q8`) that cannot restrict scoring up front!
    if req.compute_engine_at_query:
        refusals.append("engine: query-time engine computation is forbidden; read stored columns only")
    if req.predicate_engine_columns and req.spaces:
        stored = set(req.spaces[0].manifest.stored_engine_columns)
        missing = sorted(c for c in req.predicate_engine_columns if c not in stored)
        if missing:
            refusals.append(f"engine: unstored engine column(s) {missing}")
    if req.protected and backend == "q8":
        refusals.append(
            "engine: protected lookup refuses q8 because bcir_ai_q8_rows_dot_f64 cannot apply the source mask up front"
        )

    return tuple(refusals)


def slm2_price(
    req: LookupRequest,
    backend: str,
    materialize: str,
    *,
    model: bcir_plan.CostModel = bcir_plan.DEFAULT_MODEL,
) -> tuple[CostVector, CostVector]:
    """Compute base 12-axis CostVector (summed across shards & second call) and Theta-coupled CostVector."""
    rows_total = len(req.catalog_ids)
    admitted = req.source_admission.rows if req.source_admission is not None else tuple(range(rows_total))
    n_admitted = len(admitted)
    sp0 = req.spaces[0]
    dim0 = sp0.manifest.dim

    # Sum exact per-shard scan counts for space 0
    total_compute = 0
    total_memory = 0
    for si, sh_rows in enumerate(sp0.shard_row_counts):
        base = si * sp0.manifest.shard_size
        end = base + sh_rows
        sh_elig = sum(1 for r in admitted if base <= r < end)
        scan_rows = sh_rows if backend == "q8" else sh_elig
        kmacs = max(0, (scan_rows * dim0 + 1023) // 1024)
        per_kmac = {
            "reference": model.ns_per_kmac_reference,
            "native": model.ns_per_kmac_native,
            "q8": model.ns_per_kmac_q8,
            "both": model.ns_per_kmac_reference + model.ns_per_kmac_native,
        }[backend]
        total_compute += kmacs * per_kmac
        total_memory += scan_rows * dim0 * 2 + sh_rows

    # Second space call (cascade(b) or sum)
    if len(req.spaces) == 2:
        sp1 = req.spaces[1]
        dim1 = sp1.manifest.dim
        scan2 = (
            min(req.cascade_b * req.top_k, n_admitted)
            if req.fusion == "cascade"
            else (rows_total if backend == "q8" else n_admitted)
        )
        kmacs2 = max(0, (scan2 * dim1 + 1023) // 1024)
        per_kmac = {
            "reference": model.ns_per_kmac_reference,
            "native": model.ns_per_kmac_native,
            "q8": model.ns_per_kmac_q8,
            "both": model.ns_per_kmac_reference + model.ns_per_kmac_native,
        }[backend]
        total_compute += kmacs2 * per_kmac
        total_memory += scan2 * dim1 * 2 + rows_total

    if backend in ("reference", "both"):
        total_compute += rows_total * model.ns_per_row_derived_stored
    if backend == "q8":
        total_compute += rows_total * model.ns_per_row_q8_quantize

    if materialize == "full":
        total_compute += rows_total * model.ns_per_row_full_scan
        total_memory += rows_total * 1024
    elif materialize == "seek":
        total_compute += req.top_k * model.ns_per_row_seek + req.files_touched * model.ns_per_file_open
        total_memory += req.top_k * 1024

    compile_units = (
        (model.ns_load_cached_kernel if req.kernel_cached else model.ns_compile_kernel)
        if backend in bcir_plan.COMPILED_BACKENDS
        else 0
    )
    accuracy = 0 if backend in bcir_plan.EXACT_BACKENDS else req.top_k * model.accuracy_penalty_per_result
    verification = n_admitted * model.verification_units_per_row if backend == "both" else 0

    base_cv = CostVector.of(
        compute=total_compute,
        memory=total_memory * model.memory_units_per_byte,
        compile=compile_units,
        accuracy=accuracy,
        verification=verification,
    )
    coupled_cv = base_cv.couple(theta_factor(req.theta))
    return base_cv, coupled_cv


def slm2_candidates(
    req: LookupRequest,
    *,
    model: bcir_plan.CostModel = bcir_plan.DEFAULT_MODEL,
) -> list[LookupCandidate]:
    rows_total = len(req.catalog_ids)
    admitted_count = len(req.source_admission.rows) if req.source_admission is not None else rows_total
    materializations = ("seek", "full") if req.want_text else ("none",)
    out: list[LookupCandidate] = []
    for backend in bcir_plan.BACKENDS:
        for mat in materializations:
            refs = slm2_legality(req, backend, mat)
            base_cv, coupled_cv = slm2_price(req, backend, mat, model=model)
            out.append(
                LookupCandidate(
                    backend=backend,
                    materialize=mat,
                    legal=(len(refs) == 0),
                    refusals=refs,
                    base_cost=base_cv,
                    coupled_cost=coupled_cv,
                    admitted_count=admitted_count,
                )
            )
    return out


def slm2_choose(
    candidates: list[LookupCandidate],
    objective: bcir_plan.Objective,
) -> LookupCandidate:
    """Legality first, always. Never picks a cheaper illegal candidate."""
    legal = [c for c in candidates if c.legal]
    if not legal:
        msg = "no legal lookup plan:\n" + "\n".join(
            f"  {c.backend}/{c.materialize}: {'; '.join(c.refusals)}" for c in candidates
        )
        raise bcir_plan.PlanError(msg)
    weights = bcir_plan._weights(objective.value)
    order = {id(c): i for i, c in enumerate(candidates)}
    return min(legal, key=lambda c: (c.coupled_cost.dot(weights), order[id(c)]))


# ---------------------------------------------------------------------------
# SLM-4: Canonical DER `LookupEnvelope` (Append-only extension of `BCIR-Unicode`, Laws A1–A5)
# ---------------------------------------------------------------------------
LOOKUP_ENVELOPE_OID = der_uc.UNICODE_MODULE_OID
_ENVELOPE_ROOT = "LookupEnvelope"

_SHA_STR = Primitive(Universal.UTF8_STRING, "HexDigest", Size(ValueRange(64, 64)))
_SHORT_STR = Primitive(Universal.UTF8_STRING, "ShortLabel", Size(ValueRange(1, 128)))
_REFUSAL_STR = Primitive(Universal.UTF8_STRING, "RefusalText", Size(ValueRange(1, 256)))
_NONNEG = Primitive(Universal.INTEGER, "U64", ValueRange(0, (1 << 63) - 1))
_BOOL = Primitive(Universal.BOOLEAN, "BoolFlag")

_COST_AXES = SequenceOf(_NONNEG, "CostAxes12", Size(ValueRange(12, 12)))
_REFUSALS = SequenceOf(_REFUSAL_STR, "RefusalList", Size(ValueRange(0, 16)))

_CAND_REC = Sequence(
    (
        Component("backend", _SHORT_STR, tag=0),
        Component("materialize", _SHORT_STR, tag=1),
        Component("legal", _BOOL, tag=2),
        Component("refusals", _REFUSALS, tag=3),
        Component("costAxes", _COST_AXES, tag=4),
    ),
    "CandidateRecord",
)
_CAND_LIST = SequenceOf(_CAND_REC, "CandidateList", Size(ValueRange(1, 16)))

_ROW_HIT = Sequence(
    (
        Component("rowIndex", _NONNEG, tag=0),
        Component("distance", _NONNEG, tag=1),
    ),
    "RowHit",
)
_ROW_LIST = SequenceOf(_ROW_HIT, "RowHitList", Size(ValueRange(0, 1024)))

_LOOKUP_ENVELOPE = Sequence(
    (
        Component("unicodeGeneration", _SHORT_STR, tag=0),
        Component("unicodeImageSha", _SHA_STR, tag=1),
        Component("sourceRegistryHead", _SHA_STR, tag=2),
        Component("catalogManifestSha", _SHA_STR, tag=3),
        Component("embeddingSetSha", _SHA_STR, tag=4),
        Component("projectionSha", _SHA_STR, tag=5, optional=True),
        Component("policyPurpose", _SHORT_STR, tag=6),
        Component("policyClock", _NONNEG, tag=7),
        Component("admittedCount", _NONNEG, tag=8),
        Component("fusionRule", _SHORT_STR, tag=9),
        Component("topK", _NONNEG, tag=10),
        Component("objective", _SHORT_STR, tag=11),
        Component("selectedBackend", _SHORT_STR, tag=12),
        Component("candidates", _CAND_LIST, tag=13),
        Component("returnedRows", _ROW_LIST, tag=14),
    ),
    _ENVELOPE_ROOT,
)

_EXTENDED_TYPES = dict(der_uc.MODULE.types)
for _t in (
    _SHA_STR,
    _SHORT_STR,
    _REFUSAL_STR,
    _NONNEG,
    _BOOL,
    _COST_AXES,
    _REFUSALS,
    _CAND_REC,
    _CAND_LIST,
    _ROW_HIT,
    _ROW_LIST,
    _LOOKUP_ENVELOPE,
):
    _EXTENDED_TYPES[_t.name] = _t

LOOKUP_ENVELOPE_MODULE = Module("BCIR-Unicode", LOOKUP_ENVELOPE_OID, _EXTENDED_TYPES)


def embedding_set_commitment(spaces: tuple[ShardedQ15Space, ...]) -> str:
    """Ordered commitment to all participating embedding spaces (single digest if 1 space,
    canonical SHA-256 of the ordered digest list for two-space cascade/sum fusion)."""
    if len(spaces) == 1:
        return spaces[0].manifest.digest
    return canonical_sha256([sp.manifest.digest for sp in spaces])


def encode_lookup_envelope(
    req: LookupRequest,
    candidates: list[LookupCandidate],
    chosen: LookupCandidate,
    hits: list[tuple[int, int]],
) -> tuple[bytes, str]:
    """Encode a canonical DER `LookupEnvelope` and return `(der_bytes, sha256_hex)`."""
    zero64 = "0" * 64
    val: dict[str, Any] = {
        "unicodeGeneration": req.unicode_generation,
        "unicodeImageSha": req.unicode_image_sha256,
        "sourceRegistryHead": req.source_admission.generation if req.source_admission is not None else zero64,
        "catalogManifestSha": req.catalog_manifest_digest,
        "embeddingSetSha": embedding_set_commitment(req.spaces),
        "policyPurpose": req.source_admission.purpose if req.source_admission is not None else "retrieve",
        "policyClock": req.source_admission.at if req.source_admission is not None else 0,
        "admittedCount": chosen.admitted_count,
        "fusionRule": req.fusion if req.fusion != "cascade" else f"cascade({req.cascade_b})",
        "topK": req.top_k,
        "objective": req.objective.name.lower(),
        "selectedBackend": f"{chosen.backend}/{chosen.materialize}",
        "candidates": [
            {
                "backend": c.backend,
                "materialize": c.materialize,
                "legal": c.legal,
                "refusals": [r[:256] for r in c.refusals],
                "costAxes": list(c.coupled_cost.v),
            }
            for c in candidates
        ],
        "returnedRows": [{"rowIndex": int(r), "distance": int(d)} for r, d in hits],
    }
    if req.projection is not None:
        val["projectionSha"] = req.projection.digest
    der_bytes = LOOKUP_ENVELOPE_MODULE.encode(_ENVELOPE_ROOT, val)
    return der_bytes, hashlib.sha256(der_bytes).hexdigest()


def decode_lookup_envelope(raw: bytes, *, strictness: Strictness = Strictness.DER) -> dict[str, Any]:
    return LOOKUP_ENVELOPE_MODULE.decode(_ENVELOPE_ROOT, raw, strictness=strictness)


def verify_lookup_envelope_replay(
    der_bytes: bytes,
    *,
    expected_unicode_gen: str,
    expected_unicode_image_sha: str,
    expected_registry_head: str,
    expected_catalog_sha: str,
    expected_set_sha: str,
    expected_projection_sha: str | None = None,
) -> dict[str, Any]:
    """Verify strict canonical DER envelope & every pinned digest; raise on any mismatch."""
    decoded = decode_lookup_envelope(der_bytes, strictness=Strictness.DER)
    re_encoded = LOOKUP_ENVELOPE_MODULE.encode(_ENVELOPE_ROOT, decoded)
    if re_encoded != der_bytes:
        raise Asn1Error("noncanonical DER LookupEnvelope")
    if decoded["unicodeGeneration"] != expected_unicode_gen:
        raise ValueError("LookupEnvelope unicodeGeneration pin mismatch")
    if decoded["unicodeImageSha"] != expected_unicode_image_sha:
        raise ValueError("LookupEnvelope unicodeImageSha pin mismatch")
    if decoded["sourceRegistryHead"] != expected_registry_head:
        raise ValueError("LookupEnvelope sourceRegistryHead pin mismatch")
    if decoded["catalogManifestSha"] != expected_catalog_sha:
        raise ValueError("LookupEnvelope catalogManifestSha pin mismatch")
    if decoded["embeddingSetSha"] != expected_set_sha:
        raise ValueError("LookupEnvelope embeddingSetSha pin mismatch")
    if expected_projection_sha is not None and decoded.get("projectionSha") != expected_projection_sha:
        raise ValueError("LookupEnvelope projectionSha pin mismatch")
    return decoded


# ---------------------------------------------------------------------------
# End-to-End SLM-2..5 Authorized Lookup Runner (Zero Unauthorized Reads!)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class LookupExecutionResult:
    chosen: LookupCandidate
    candidates: tuple[LookupCandidate, ...]
    hits: tuple[tuple[int, int], ...]
    fetched_records: dict[int, dict[str, Any]]
    envelope_der: bytes
    envelope_sha256: str
    spy: AccessSpy
    abstained: bool


def execute_authorized_lookup(
    req: LookupRequest,
    *,
    registry: bcir_sources.Registry | None = None,
    catalog: Any | None = None,
    fetch_at: int | None = None,
    model: bcir_plan.CostModel = bcir_plan.DEFAULT_MODEL,
) -> LookupExecutionResult:
    """Run SLM-2 legality -> pricing -> choice -> SLM-3 search -> Registry.fetch -> SLM-4 DER envelope.

    Guarantees ZERO byte reads (`spy.total_bytes_read == 0`) on any illegal/refused request!
    """
    spy = AccessSpy()
    cands = slm2_candidates(req, model=model)
    chosen = slm2_choose(cands, req.objective)  # raises PlanError BEFORE any vector/catalog read!

    if req.protected:
        if registry is None or catalog is None or req.source_admission is None:
            raise bcir_plan.PlanError(
                "generation: protected lookup execution requires live registry, catalog, and admission"
            )
        adm = req.source_admission
        at_now = fetch_at if fetch_at is not None else adm.at
        if at_now < adm.at:
            raise bcir_plan.PlanError(
                "generation: protected lookup execution clock precedes source admission clock"
            )
        live_head = registry.current()
        if live_head is None or live_head != req.live_registry_head or adm.generation != live_head:
            raise bcir_plan.PlanError(
                "generation: protected admission does not match live registry.current() before search"
            )
        live_adm = registry.admit(
            catalog,
            adm.terms,
            org=adm.org,
            user=adm.user,
            purpose=adm.purpose,
            at=at_now,
        )
        if live_adm.generation != adm.generation or live_adm.catalog != adm.catalog:
            raise bcir_plan.PlanError(
                "generation: protected admission generation/catalog changed before search"
            )
        if not set(adm.rows).issubset(set(live_adm.rows)):
            raise bcir_plan.PlanError(
                "generation: protected admission contains stale, expired, or unauthorized rows at execution clock"
            )

    admitted = (
        req.source_admission.rows
        if req.source_admission is not None
        else tuple(range(len(req.catalog_ids)))
    )
    if not admitted:
        # Explicit abstention: 0 eligible rows, 0 vector reads, 0 catalog reads!
        der_b, der_sha = encode_lookup_envelope(req, cands, chosen, [])
        return LookupExecutionResult(
            chosen=chosen,
            candidates=tuple(cands),
            hits=(),
            fetched_records={},
            envelope_der=der_b,
            envelope_sha256=der_sha,
            spy=spy,
            abstained=True,
        )

    # Execute exact search over live admitted mask
    if len(req.spaces) == 1:
        sp = req.spaces[0]
        qv = req.queries[0].vector
        if chosen.backend == "native":
            hits = sharded_q15_topk_native(qv, sp, eligible_rows=admitted, top_k=req.top_k, spy=spy)
        elif chosen.backend == "reference":
            hits = sharded_q15_topk_reference(qv, sp, eligible_rows=admitted, top_k=req.top_k, spy=spy)
        elif chosen.backend == "q8":
            hits = sharded_q8_topk_native(qv, sp, eligible_rows=admitted, top_k=req.top_k, spy=spy)
        elif chosen.backend == "both":
            h_nat = sharded_q15_topk_native(qv, sp, eligible_rows=admitted, top_k=req.top_k, spy=spy)
            h_ref = sharded_q15_topk_reference(qv, sp, eligible_rows=admitted, top_k=req.top_k, spy=spy)
            if h_nat != h_ref:
                raise RuntimeError(f"SLM-3 native/reference parity failure: {h_nat} != {h_ref}")
            hits = h_nat
        else:
            raise bcir_plan.PlanError(f"Unsupported execution backend {chosen.backend}")
    else:
        sp_a, sp_b = req.spaces
        qa, qb = req.queries[0].vector, req.queries[1].vector
        if chosen.backend == "both":
            h_nat = fuse_two_spaces(
                "native", qa, sp_a, qb, sp_b,
                eligible_rows=admitted, top_k=req.top_k, fusion=req.fusion, cascade_b=req.cascade_b, spy=spy,
            )
            h_ref = fuse_two_spaces(
                "reference", qa, sp_a, qb, sp_b,
                eligible_rows=admitted, top_k=req.top_k, fusion=req.fusion, cascade_b=req.cascade_b, spy=spy,
            )
            if h_nat != h_ref:
                raise RuntimeError(f"SLM-3 two-space parity failure: {h_nat} != {h_ref}")
            hits = h_nat
        else:
            hits = fuse_two_spaces(
                chosen.backend, qa, sp_a, qb, sp_b,
                eligible_rows=admitted, top_k=req.top_k, fusion=req.fusion, cascade_b=req.cascade_b, spy=spy,
            )

    fetched: dict[int, dict[str, Any]] = {}
    if req.want_text and hits and catalog is not None:
        hit_rows = [r for r, _ in hits]
        if req.protected:
            if registry is None or req.source_admission is None:
                raise bcir_plan.PlanError("protected fetch requires live registry and admission")
            at_now = fetch_at if fetch_at is not None else req.source_admission.at
            fetched = registry.fetch(catalog, req.source_admission, hit_rows, at=at_now)
        else:
            fetched = catalog.fetch(hit_rows)
        spy.fetch_calls += 1
        for rec in fetched.values():
            spy.catalog_bytes_read += len(json.dumps(rec, sort_keys=True).encode("utf-8"))

    der_b, der_sha = encode_lookup_envelope(req, cands, chosen, hits)
    return LookupExecutionResult(
        chosen=chosen,
        candidates=tuple(cands),
        hits=tuple(hits),
        fetched_records=fetched,
        envelope_der=der_b,
        envelope_sha256=der_sha,
        spy=spy,
        abstained=False,
    )


# ---------------------------------------------------------------------------
# Reversible Unsupported-Span Policy (Zero Paragraph Drops + Explicit Coverage Flags)
# ---------------------------------------------------------------------------
def _script_bucket(cp: int) -> str:
    if cp < 0x0080:
        return "ASCII"
    if (0x0080 <= cp <= 0x024F) or (0x1E00 <= cp <= 0x1EFF):
        return "Latin"
    if (0x0370 <= cp <= 0x03FF) or (0x1F00 <= cp <= 0x1FFF):
        return "Greek"
    if 0x0400 <= cp <= 0x052F:
        return "Cyrillic"
    if 0x0600 <= cp <= 0x06FF:
        return "Arabic"
    if (0x2000 <= cp <= 0x2BFF) or (0x2E00 <= cp <= 0x2E7F):
        return "Common_Math_Symbol"
    if (0x4E00 <= cp <= 0x9FFF) or (0x3400 <= cp <= 0x4DBF):
        return "Han_CJK"
    if cp >= 0x1F000:
        return "Emoji_Symbol"
    return "Other"


def load_der_latin_codepoints(records_der_path: Path, records_sha256: str) -> set[int]:
    recs = der_uc.load_records(records_der_path, records_sha256=records_sha256)
    return {int(r["codePoint"]) for r in recs}


def annotate_reversible_spans(text: str, admitted_cps: set[int]) -> dict[str, Any]:
    """Normalize via BCIR `nfc_lf` (never host `unicodedata`) and partition into reversible
    `(start_byte, end_byte, supported, script_bucket)` spans with ZERO paragraph drops."""
    norm = nfc_lf(text)
    raw = norm.encode("utf-8")
    spans: list[dict[str, Any]] = []
    missing_by_script: dict[str, int] = {}
    n_supported_scalars = 0
    n_unsupported_scalars = 0
    off = 0
    for ch in norm:
        cp = ord(ch)
        blen = len(ch.encode("utf-8"))
        sup = cp in admitted_cps
        bkt = "Admitted_DER" if sup else _script_bucket(cp)
        if sup:
            n_supported_scalars += 1
        else:
            n_unsupported_scalars += 1
            missing_by_script[bkt] = missing_by_script.get(bkt, 0) + 1
        if spans and spans[-1]["supported"] == sup and spans[-1]["bucket"] == bkt:
            spans[-1]["end_byte"] = off + blen
            spans[-1]["scalars"] += 1
        else:
            spans.append({
                "start_byte": off,
                "end_byte": off + blen,
                "supported": sup,
                "bucket": bkt,
                "scalars": 1,
            })
        off += blen

    # Verify exact byte-for-byte reversibility!
    reconstructed = b"".join(raw[s["start_byte"] : s["end_byte"]] for s in spans)
    if reconstructed != raw:
        raise RuntimeError("Reversible unsupported-span reconstruction mismatch!")

    # Compare against strict paragraph-drop policy (like PR #244's 21% drop)
    paras = [p for p in norm.split("\n\n") if p.strip()]
    strict_dropped_paras = sum(1 for p in paras if any(ord(c) not in admitted_cps for c in p))
    strict_dropped_bytes = sum(
        len(p.encode("utf-8")) for p in paras if any(ord(c) not in admitted_cps for c in p)
    )
    total_para_bytes = sum(len(p.encode("utf-8")) for p in paras)

    return {
        "norm_bytes": len(raw),
        "supported_scalars": n_supported_scalars,
        "unsupported_scalars": n_unsupported_scalars,
        "span_count": len(spans),
        "reversible_byte_exact": True,
        "paragraphs_total": len(paras),
        "reversible_policy_dropped_paragraphs": 0,
        "strict_drop_policy_dropped_paragraphs": strict_dropped_paras,
        "strict_drop_policy_dropped_bytes": strict_dropped_bytes,
        "strict_drop_policy_loss_pct": round(100.0 * strict_dropped_bytes / max(1, total_para_bytes), 2),
        "missing_by_script": dict(sorted(missing_by_script.items(), key=lambda kv: -kv[1])),
    }
