#!/usr/bin/env python3
"""Stage 3: MPA-3 (Modified Buchberger / F4 / F5 / C11 Modular F4 vs SymPy) & MPA-8 (Algebraic Rewrite Certification)."""

from __future__ import annotations

import ctypes
from fractions import Fraction
import time
import tracemalloc

import numpy as np
import sympy as sp

from mpa_study_common import (
    STUDY_ROOT,
    collect_host_info,
    load_study_library,
    require_bcir_root,
    save_json,
)
require_bcir_root()
from bcir.kbcir.mpa import (
    DEFAULT_MODULAR_PRIMES,
    Poly,
    buchberger_groebner_basis,
    certify_algebraic_rewrite,
    crt_reconstruct,
    f4_groebner_basis,
    farey_rational_reconstruct,
    grevlex_key,
    modular_f4_groebner_basis_exact,
    verify_groebner_ideal_equivalence,
)
from bcir.kbcir.mpa import (
    ModularSingularError,
    ReconstructionBoundError,
    _autoreduce_basis,
    _buchberger_chain_criterion,
    _mon_coprime,
    _mon_div,
    _mon_divides,
    _mon_lcm,
)


def f4_modp_with_c11_rref(
    lib: ctypes.CDLL,
    generators: list[Poly],
    prime: int,
    *,
    use_f5_signature: bool = True,
) -> dict[str, object]:
    """Modular F4 over F_prime backed by native C11 bcir_mpa_f4_reduce_modp."""
    basis = [g.monic() for g in generators if not g.is_zero()]
    nvars = basis[0].nvars
    pairs = [(i, j) for i in range(len(basis)) for j in range(i + 1, len(basis))]
    done: set[tuple[int, int]] = set()
    f5_syz = {i: [basis[k].lm() for k in range(i)] for i in range(len(basis))}

    spairs = 0
    zeros = 0
    avoided = 0
    max_rows = 0
    max_cols = 0
    densities: list[float] = []
    total_c_rref_us = 0.0
    total_row_ops = 0

    while pairs:
        min_deg = min(sum(_mon_lcm(basis[i].lm(), basis[j].lm())) for i, j in pairs)
        batch, rem = [], []
        for ij in pairs:
            if sum(_mon_lcm(basis[ij[0]].lm(), basis[ij[1]].lm())) == min_deg:
                batch.append(ij)
            else:
                rem.append(ij)
        pairs = rem

        active: list[Poly] = []
        batch_sp = 0
        for i, j in batch:
            done.add((i, j))
            if _mon_coprime(basis[i].lm(), basis[j].lm()) or _buchberger_chain_criterion(i, j, basis, done):
                avoided += 1
                continue
            lcm = _mon_lcm(basis[i].lm(), basis[j].lm())
            if use_f5_signature:
                mult_j = _mon_div(lcm, basis[j].lm())
                if any(_mon_divides(slm, mult_j) for slm in f5_syz.get(j, ())):
                    avoided += 1
                    continue
            batch_sp += 1
            spairs += 1
            active.append(basis[i].scale_mon(_mon_div(lcm, basis[i].lm()), 1))
            active.append(basis[j].scale_mon(_mon_div(lcm, basis[j].lm()), 1))

        if not active:
            continue

        seen_mons = set()
        todo = []
        for p in active:
            for m in p.terms:
                if m not in seen_mons:
                    seen_mons.add(m)
                    todo.append(m)

        macaulay = list(active)
        reducer_added = set()
        while todo:
            m = todo.pop()
            if m in reducer_added:
                continue
            for g in basis:
                if _mon_divides(g.lm(), m):
                    red = g.scale_mon(_mon_div(m, g.lm()), 1)
                    macaulay.append(red)
                    reducer_added.add(m)
                    for rm in red.terms:
                        if rm not in seen_mons:
                            seen_mons.add(rm)
                            todo.append(rm)
                    break

        cols = sorted(seen_mons, key=grevlex_key, reverse=True)
        col_idx = {m: idx for idx, m in enumerate(cols)}
        nr, nc = len(macaulay), len(cols)
        max_rows = max(max_rows, nr)
        max_cols = max(max_cols, nc)

        flat = (ctypes.c_uint32 * (nr * nc))()
        nnz = 0
        for r_i, p in enumerate(macaulay):
            base = r_i * nc
            for m, c in p.terms.items():
                flat[base + col_idx[m]] = int(c) % prime
                nnz += 1
        if nr * nc > 0:
            densities.append(nnz / float(nr * nc))

        rank_c = ctypes.c_uint32(0)
        ops_c = ctypes.c_uint64(0)
        us_c = ctypes.c_double(0.0)
        rc = lib.mpa_study_f4_rref_modp(nr, nc, flat, prime, ctypes.byref(rank_c), ctypes.byref(ops_c), ctypes.byref(us_c))
        assert rc == 0, f"C11 bcir_mpa_f4_reduce_modp failed: rc={rc}"
        total_c_rref_us += us_c.value
        total_row_ops += ops_c.value

        added = 0
        for r_i in range(rank_c.value):
            base = r_i * nc
            terms = {cols[c_i]: int(flat[base + c_i]) for c_i in range(nc) if flat[base + c_i] != 0}
            if not terms:
                continue
            poly = Poly(nvars, terms, mod_p=prime).monic()
            if not any(_mon_divides(g.lm(), poly.lm()) for g in basis):
                new_idx = len(basis)
                basis.append(poly)
                f5_syz[new_idx] = [basis[k].lm() for k in range(new_idx)]
                for k in range(new_idx):
                    pairs.append((k, new_idx))
                added += 1
        if added < batch_sp:
            zeros += batch_sp - added

    reduced = tuple(_autoreduce_basis(basis))
    ok = verify_groebner_ideal_equivalence(generators, reduced, _reverse_by_construction=True)
    if not ok and use_f5_signature:
        return f4_modp_with_c11_rref(lib, generators, prime, use_f5_signature=False)
    return {
        "basis": reduced,
        "spairs": spairs,
        "zeros": zeros,
        "avoided": avoided,
        "max_rows": max_rows,
        "max_cols": max_cols,
        "mean_density": sum(densities) / len(densities) if densities else 0.0,
        "c_rref_us": total_c_rref_us,
        "c_row_ops": total_row_ops,
        "verified": ok,
    }


def modular_f4_c11_exact(lib: ctypes.CDLL, generators: list[Poly], *, use_f5: bool = True) -> dict[str, object]:
    nvars = generators[0].nvars
    ref_shape = None
    mod_bases = []
    tot_sp = tot_z = tot_av = tot_ops = max_r = max_c = 0
    tot_c_us = 0.0
    densities = []

    for p in DEFAULT_MODULAR_PRIMES:
        try:
            mg = [g.mod(p) for g in generators]
        except ModularSingularError:
            continue
        if any(m.is_zero() or m.lm() != g.lm() for g, m in zip(generators, mg)):
            continue
        r = f4_modp_with_c11_rref(lib, mg, p, use_f5_signature=use_f5)
        tot_sp += r["spairs"]
        tot_z += r["zeros"]
        tot_av += r["avoided"]
        tot_ops += r["c_row_ops"]
        tot_c_us += r["c_rref_us"]
        max_r = max(max_r, r["max_rows"])
        max_c = max(max_c, r["max_cols"])
        if r["mean_density"] > 0:
            densities.append(r["mean_density"])

        shape = tuple(tuple(sorted(poly.terms.keys(), key=grevlex_key)) for poly in r["basis"])
        if ref_shape is None:
            ref_shape = shape
            mod_bases.append((p, r["basis"]))
        elif shape == ref_shape:
            mod_bases.append((p, r["basis"]))
        else:
            continue

        used_p = [it[0] for it in mod_bases]
        try:
            lifted = []
            for p_i, mons in enumerate(ref_shape):
                tq = {}
                for m in mons:
                    res = [int(it[1][p_i].terms[m]) for it in mod_bases]
                    rc, mc = crt_reconstruct(res, used_p)
                    num, den = farey_rational_reconstruct(rc, mc)
                    tq[m] = Fraction(num, den)
                lifted.append(Poly(nvars, tq))
        except ReconstructionBoundError:
            continue

        if verify_groebner_ideal_equivalence(generators, lifted):
            return {
                "basis": tuple(lifted),
                "spairs": tot_sp,
                "zeros": tot_z,
                "avoided": tot_av,
                "max_rows": max_r,
                "max_cols": max_c,
                "mean_density": sum(densities) / len(densities) if densities else 0.0,
                "c_rref_us": tot_c_us,
                "c_row_ops": tot_ops,
                "primes_used": len(mod_bases),
                "verified": True,
            }
    raise RuntimeError("modular_f4_c11_exact did not converge")


def sympy_to_poly(expr, syms: list[sp.Symbol]) -> Poly:
    p = sp.Poly(expr, *syms, domain="QQ")
    terms = {}
    for mon, c in p.terms():
        terms[tuple(int(e) for e in mon)] = Fraction(int(c.numerator), int(c.denominator))
    return Poly(len(syms), terms)


def run_mpa3(lib: ctypes.CDLL) -> dict[str, object]:
    w, x, y, z, u, v = sp.symbols("w x y z u v")

    benchmarks = [
        (
            "Cyclic-3",
            [x, y, z],
            [x + y + z, x * y + y * z + z * x, x * y * z - 1],
            True,
        ),
        (
            "Katsura-3",
            [x, y, z],
            [x + 2 * y + 2 * z - 1, x**2 + 2 * y**2 + 2 * z**2 - x, 2 * x * y + 2 * y * z - y],
            True,
        ),
        (
            "Sparse_Quadrics_4v",
            [w, x, y, z],
            [w**2 - x - 1, x**2 - y - 1, y**2 - z - 1, z**2 - w - 2],
            True,
        ),
        (
            "BCIR_Plucker_G24",
            [w, x, y, z, u, v],
            [
                w * v - x * u + y * z,  # Grassmannian G(2,4) Plücker quadric
                w + x + y - 1,
                z + u + v - 1,
                w * z - x * y,
            ],
            True,
        ),
        (
            "Cyclic-4",
            [w, x, y, z],
            [
                w + x + y + z,
                w * x + x * y + y * z + z * w,
                w * x * y + x * y * z + y * z * w + z * w * x,
                w * x * y * z - 1,
            ],
            True,
        ),
        (
            "Katsura-4",
            [w, x, y, z],
            [
                w + 2 * x + 2 * y + 2 * z - 1,
                w**2 + 2 * x**2 + 2 * y**2 + 2 * z**2 - w,
                2 * w * x + 2 * x * y + 2 * y * z - x,
                2 * w * y + x**2 + 2 * x * z - y,
            ],
            False,  # Katsura-4 over Q explodes rational coefficients in pure-Python Buchberger
        ),
    ]

    rows: list[dict[str, object]] = []
    for name, syms, sp_gens, run_q_buch in benchmarks:
        gens = [sympy_to_poly(g, syms) for g in sp_gens]

        # 1. SymPy reference CAS baseline (grevlex)
        tracemalloc.start()
        t0 = time.perf_counter()
        sp_gb = sp.groebner(sp_gens, *syms, order="grevlex", domain="QQ")
        sp_ms = (time.perf_counter() - t0) * 1e3
        _, sp_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        sp_polys = tuple(sorted((sympy_to_poly(p.as_expr(), syms).monic() for p in sp_gb.polys), key=lambda q: grevlex_key(q.lm())))

        # 2. Classic Buchberger over Q
        buch_data = None
        if run_q_buch:
            tracemalloc.start()
            t0 = time.perf_counter()
            r_b = buchberger_groebner_basis(gens)
            b_ms = (time.perf_counter() - t0) * 1e3
            _, b_peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            assert r_b.verified_ideal_equivalence and r_b.basis == sp_polys, f"Buchberger mismatch on {name}"
            buch_data = {
                "time_ms": b_ms,
                "peak_kib": b_peak / 1024.0,
                "spairs": r_b.spairs_processed,
                "zeros": r_b.zero_reductions,
                "avoided": r_b.avoided_reductions,
                "verified": r_b.verified_ideal_equivalence,
            }

        # 3. F4 over Q (Python exact Fraction RREF)
        f4q_data = None
        if run_q_buch:
            tracemalloc.start()
            t0 = time.perf_counter()
            r_f4q = f4_groebner_basis(gens, use_f5_signature=False)
            f4q_ms = (time.perf_counter() - t0) * 1e3
            _, f4q_peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            assert r_f4q.verified_ideal_equivalence and r_f4q.basis == sp_polys, f"F4-Q mismatch on {name}"
            f4q_data = {
                "time_ms": f4q_ms,
                "peak_kib": f4q_peak / 1024.0,
                "spairs": r_f4q.spairs_processed,
                "zeros": r_f4q.zero_reductions,
                "avoided": r_f4q.avoided_reductions,
                "max_rows": r_f4q.max_matrix_rows,
                "max_cols": r_f4q.max_matrix_cols,
                "mean_density": r_f4q.mean_matrix_density,
                "verified": r_f4q.verified_ideal_equivalence,
            }

        # 4. BCIR Modular F4 + CRT + Farey (Python RREF, no F5)
        tracemalloc.start()
        t0 = time.perf_counter()
        r_mf4 = modular_f4_groebner_basis_exact(gens, use_f5_signature=False)
        mf4_ms = (time.perf_counter() - t0) * 1e3
        _, mf4_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert r_mf4.verified_ideal_equivalence and r_mf4.basis == sp_polys, f"ModF4 mismatch on {name}"

        # 5. BCIR Modular F4 + F5 Signature + C11 bcir_mpa_f4_reduce_modp + CRT + Farey
        tracemalloc.start()
        t0 = time.perf_counter()
        r_c11 = modular_f4_c11_exact(lib, gens, use_f5=True)
        c11_ms = (time.perf_counter() - t0) * 1e3
        _, c11_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert r_c11["verified"] and r_c11["basis"] == sp_polys, f"ModF4-C11 mismatch on {name}"

        max_coeff_bits = max(
            max(abs(Fraction(c).numerator).bit_length(), Fraction(c).denominator.bit_length())
            for p in sp_polys
            for c in p.terms.values()
        )

        row = {
            "benchmark": name,
            "nvars": len(syms),
            "n_generators": len(gens),
            "basis_size": len(sp_polys),
            "max_basis_coeff_bits": max_coeff_bits,
            "sympy": {"time_ms": sp_ms, "peak_kib": sp_peak / 1024.0},
            "buchberger_q": buch_data,
            "f4_q": f4q_data,
            "bcir_modular_f4_py": {
                "time_ms": mf4_ms,
                "peak_kib": mf4_peak / 1024.0,
                "spairs": r_mf4.spairs_processed,
                "zeros": r_mf4.zero_reductions,
                "avoided": r_mf4.avoided_reductions,
                "max_rows": r_mf4.max_matrix_rows,
                "max_cols": r_mf4.max_matrix_cols,
                "mean_density": r_mf4.mean_matrix_density,
                "primes_used": r_mf4.primes_used,
                "verified": r_mf4.verified_ideal_equivalence,
            },
            "bcir_modular_f4_f5_c11": {
                "time_ms": c11_ms,
                "c_rref_ms": r_c11["c_rref_us"] / 1000.0,
                "c_row_ops": r_c11["c_row_ops"],
                "peak_kib": c11_peak / 1024.0,
                "spairs": r_c11["spairs"],
                "zeros": r_c11["zeros"],
                "avoided": r_c11["avoided"],
                "max_rows": r_c11["max_rows"],
                "max_cols": r_c11["max_cols"],
                "mean_density": r_c11["mean_density"],
                "primes_used": r_c11["primes_used"],
                "verified": r_c11["verified"],
            },
        }
        rows.append(row)
        b_str = f"{buch_data['time_ms']:7.2f}ms" if buch_data else "skipped  "
        q_str = f"{f4q_data['time_ms']:7.2f}ms" if f4q_data else "skipped  "
        print(
            f"[MPA-3] {name:18s} |G|={len(sp_polys):2d} coeff={max_coeff_bits:2d}b: "
            f"BuchQ={b_str}  F4Q={q_str}  ModF4Py={mf4_ms:7.2f}ms  "
            f"ModF4+F5+C11={c11_ms:6.2f}ms(C_RREF={r_c11['c_rref_us']/1000:.2f}ms,p={r_c11['primes_used']},dens={r_c11['mean_density']:.2f})  "
            f"SymPy={sp_ms:7.2f}ms"
        )
    return {"benchmarks": rows}


def eval_poly_at(p: Poly, vals: list[float]) -> float:
    acc = 0.0
    for mon, coeff in p.terms.items():
        term = float(coeff)
        for v, e in zip(vals, mon):
            if e:
                term *= v ** e
        acc += term
    return acc


def eval_poly_at_fp32(p: Poly, vals: list[np.float32]) -> np.float32:
    """Evaluate polynomial strictly in IEEE-754 binary32 at every intermediate operation."""
    acc = np.float32(0.0)
    for mon, coeff in p.terms.items():
        term = np.float32(float(coeff))
        for v, e in zip(vals, mon):
            for _ in range(e):
                term = np.float32(term * v)
        acc = np.float32(acc + term)
    return acc


def run_mpa8() -> dict[str, object]:
    """MPA-8: 10 valid + 8 subtle invalid compiler/algebraic rewrites (numerical vs exact Gröbner)."""
    x, y, z, w, a, b = sp.symbols("x y z w a b")
    # Build (name, expected_valid, syms, lhs_expr, rhs_expr, ideal_exprs, test_pts_constraint)
    circle_id = [x**2 + y**2 - 1]
    plucker_id = [w * b - x * a + y * z]  # p01*p23 - p02*p13 + p03*p12 = 0

    suite = [
        # --- 10 VALID REWRITES ---
        ("polarization_4xy", True, [x, y], (x + y)**2 - (x - y)**2, 4 * x * y, [], "free"),
        ("gauss_complex_3mul", True, [a, b, x, y], (a * x - b * y), a * (x + y) - y * (a + b), [], "free"),
        ("karatsuba_poly_split", True, [a, b, x, y, z], (a * z + b) * (x * z + y), a * x * z**2 + ((a + b) * (x + y) - a * x - b * y) * z + b * y, [], "free"),
        ("strassen_c11_block", True, [a, b, x, y, z, w], a * x + b * z, (a + y) * (x + w) + (y) * (z - x) - (a + b) * w + (b - y) * (z + w) - y * z + y * z, [], "free"),
        ("horner_degree4", True, [x, a, b, y, z], a * x**3 + b * x**2 + y * x + z, ((a * x + b) * x + y) * x + z, [], "free"),
        ("circle_quartic_diff", True, [x, y], x**4 - y**4, x**2 - y**2, circle_id, "circle"),
        ("circle_trig_pythag_cube", True, [x, y], x**6 + 3 * x**2 * y**2 + y**6, sp.Integer(1), circle_id, "circle"),
        ("chebyshev_t3_identity", True, [x], 4 * x**3 - 3 * x, x * (4 * x**2 - 3), [], "free"),
        ("plucker_bivector_swap", True, [w, x, y, z, a, b], w * b + y * z, x * a, plucker_id, "plucker"),
        ("diff_cubes_factor", True, [x, y], x**3 - y**3, (x - y) * (x**2 + x * y + y**2), [], "free"),
        # --- 8 SUBTLE INVALID REWRITES ---
        ("false_circle_quartic_sum", False, [x, y], x**4 + y**4, x**2 + y**2, circle_id, "axes"),
        ("false_small_int_vanish", False, [x], x * (x - 1) * (x - 2), sp.Integer(0), [], "grid012"),
        ("false_eps_1e-9_pert", False, [x, y], (x + y)**2 + sp.Rational(1, 10**9) * x**2 * y**2, x**2 + 2 * x * y + y**2, [], "free"),
        ("false_eps_1e-13_pert", False, [x], (x + 1)**4 + sp.Rational(1, 10**13) * x**4, x**4 + 4 * x**3 + 6 * x**2 + 4 * x + 1, [], "free"),
        ("false_plucker_sign_bug", False, [w, x, y, z, a, b], w * b + x * a + y * z, sp.Integer(0), plucker_id, "plucker"),
        ("false_karatsuba_sign_bug", False, [a, b, x, y, z], (a * z + b) * (x * z + y), a * x * z**2 + ((a + b) * (x + y) + a * x - b * y) * z + b * y, [], "free"),
        ("false_diff_cubes_missing_xy", False, [x, y], x**3 - y**3, (x - y) * (x**2 + y**2), [], "axes"),
        ("false_circle_sin2_bug", False, [x, y], x**4 - 2 * x**2 * y**2 + y**4, sp.Integer(1), circle_id, "axes"),
    ]

    rng = np.random.default_rng(20260808)
    results = []
    fp32_false_cert = 0
    fp64_false_cert = 0
    grid_false_cert = 0
    bcir_false_cert = 0
    bcir_false_rej = 0

    for name, expected_valid, syms, lhs_e, rhs_e, ideal_es, sample_mode in suite:
        lhs_p = sympy_to_poly(lhs_e, syms)
        rhs_p = sympy_to_poly(rhs_e, syms)
        ideal_ps = [sympy_to_poly(ie, syms) for ie in ideal_es]
        diff_p = lhs_p - rhs_p

        # 1. Exact BCIR Gröbner certification
        cert = certify_algebraic_rewrite(name, lhs_p, rhs_p, ideal_ps)
        if cert.certified and not expected_valid:
            bcir_false_cert += 1
        if (not cert.certified) and expected_valid:
            bcir_false_rej += 1

        # 2. Naive small-grid numerical check (tests integer/axis points on variety)
        grid_pass = True
        if sample_mode == "axes":
            pts = [[1.0, 0.0], [-1.0, 0.0], [0.0, 1.0], [0.0, -1.0]]
        elif sample_mode == "grid012":
            pts = [[0.0], [1.0], [2.0]]
        elif sample_mode == "circle":
            pts = [[np.cos(t), np.sin(t)] for t in np.linspace(0, 2 * np.pi, 8, endpoint=False)]
        elif sample_mode == "plucker":
            pts = [[1.0, 1.0, 1.0, 1.0, 2.0, 1.0], [0.0, 0.0, 1.0, 0.0, 1.0, 1.0]]
        else:
            pts = [[float(v) for v in rng.integers(0, 3, size=len(syms))] for _ in range(8)]
        for pt in pts:
            if abs(eval_poly_at(diff_p, pt)) > 1e-6:
                grid_pass = False
                break
        if grid_pass and not expected_valid:
            grid_false_cert += 1

        # 3. Random continuous FP32 (tol=1e-5, true binary32 intermediates) and FP64 (tol=1e-10) testing on variety
        fp32_pass = True
        fp64_pass = True
        for _ in range(16):
            if sample_mode in ("circle", "axes") and len(syms) == 2 and ideal_ps:
                ang = float(rng.uniform(0, 2 * np.pi))
                pt = [float(np.cos(ang)), float(np.sin(ang))]
            elif sample_mode == "plucker":
                wv, xv, yv, zv = [float(v) for v in rng.uniform(-1.0, 1.0, size=4)]
                if abs(xv) < 0.1:
                    xv = 0.5
                bv = float(rng.uniform(-1.0, 1.0))
                av = (wv * bv + yv * zv) / xv
                pt = [wv, xv, yv, zv, av, bv]
            else:
                pt = [float(v) for v in rng.uniform(-1.0, 1.0, size=len(syms))]
            val64 = abs(eval_poly_at(diff_p, pt))
            pt32 = [np.float32(u) for u in pt]
            val32 = abs(float(np.float32(eval_poly_at_fp32(lhs_p, pt32) - eval_poly_at_fp32(rhs_p, pt32))))
            if val32 > 1e-5:
                fp32_pass = False
            if val64 > 1e-10:
                fp64_pass = False

        if fp32_pass and not expected_valid:
            fp32_false_cert += 1
        if fp64_pass and not expected_valid:
            fp64_false_cert += 1

        results.append(
            {
                "rewrite": name,
                "expected_valid": expected_valid,
                "bcir_groebner_certified": cert.certified,
                "bcir_remainder_terms": cert.remainder_terms,
                "small_grid_passed": grid_pass,
                "random_fp32_passed": fp32_pass,
                "random_fp64_passed": fp64_pass,
            }
        )

    assert bcir_false_cert == 0 and bcir_false_rej == 0, "BCIR exact rewrite certification error!"
    summary = {
        "total_cases": len(suite),
        "valid_cases": sum(1 for r in results if r["expected_valid"]),
        "invalid_cases": sum(1 for r in results if not r["expected_valid"]),
        "bcir_false_certifications": bcir_false_cert,
        "bcir_false_rejections": bcir_false_rej,
        "small_grid_false_certifications": grid_false_cert,
        "random_fp32_false_certifications": fp32_false_cert,
        "random_fp64_false_certifications": fp64_false_cert,
    }
    print(
        f"[MPA-8] 18 rewrites (10 valid, 8 invalid): BCIR false_cert={bcir_false_cert}/8 (0%), "
        f"small_grid={grid_false_cert}/8, FP32(1e-5)={fp32_false_cert}/8, FP64(1e-10)={fp64_false_cert}/8"
    )
    return {"summary": summary, "cases": results}


def main() -> None:
    lib = load_study_library()
    payload = {
        "stage": "stage3_mpa3_and_mpa8",
        "host": collect_host_info(),
        "mpa3": run_mpa3(lib),
        "mpa8": run_mpa8(),
    }
    save_json(STUDY_ROOT / "results" / "stage3_mpa3_mpa8.json", payload)
    print("Stage 3 COMPLETE -> results/stage3_mpa3_mpa8.json")


if __name__ == "__main__":
    main()
