"""Recompute accuracy and precision contracts on the saved operands, with Python -S."""

from collections import Counter
from fractions import Fraction
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from statistics import median
import struct
import sys

sys.path.insert(0, str(Path.cwd()))
from bcir.kbcir.precision_contracts import (
    RationalInterval,
    detect_interval_cancellation,
    higham_dot_gamma,
    multiply_error_bound,
    quantization_error_bound_real,
    signed_dot_accumulator_bits,
)

HERE = Path(__file__).resolve().parent
P3 = HERE.parents[1] / "bcir-intel-phase3"
MODES = (
    "blocked",
    "serial",
    "separate",
    "horizontal8",
    "horizontal16",
    "store64",
    "store80",
    "q8",
    "scaled16",
    "openvino",
)
ALL = (*MODES, "raw64", "raw80")
# Each binary32 operand is a multiple of 2^-149. Products and sums use
# 2^-298 as the exact common unit. No floating summation defines the oracle.
UNIT = 1 << 149
DEN = UNIT * UNIT
LIMIT = 32767
INSTRUCTIONS = {
    "blocked": [r"vfmadd\d+ss", "vaddss"],
    "serial": [r"vfmadd\d+ss"],
    "separate": ["vmulss", "vaddss"],
    "wide": ["vmulsd", "vaddsd"],
    "extended": ["fmuls", "faddp"],
    "store80": ["fstps"],
    "horizontal8": [r"vfmadd\d+ps .*%ymm"],
    "horizontal16": [r"vfmadd\d+ps .*%zmm"],
    "avx2_rows": [r"vfmadd\d+ps .*%ymm"],
    "wide8": [r"vfmadd\d+ps .*%zmm"],
    "wide12": [r"vfmadd\d+ps .*%zmm"],
    "measure": [r"call +\*"],
    "q8": ["vcvtss2si", "imul"],
    "scaled16": ["vcvtss2si", "imul"],
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def read(path):
    return json.loads(path.read_bytes())


def verify_control(control):
    # Nearest-even, FTZ/DAZ disabled, x87 precision control 64 bits.
    require(control & 0xE040 == 0 and (control >> 24) & 15 == 3, "floating control state")


def validate_capture(record, raw, smoke):
    ref = read(P3 / "native/phase3-101.json")
    plan = read(P3 / "native/calibration.json")
    steps = (1,) if smoke else (1, 20, 60, 120)
    require(
        record["seed"] == 101
        and record["steps"] == steps[-1]
        and record["windows"] == ref["windows"]
        and record["masks"] == [[0], [2]]
        and record["original"] == plan["compilers"]["gcc"][1],
        "training identity",
    )
    require(sha256(raw).hexdigest() == record["vectors"], "captured bytes")
    prefix = b"".join(
        struct.pack("<dd", a, b) for a, b in zip(ref["loss"], ref["gradient"], strict=True)
    )[: 16 * steps[-1]]
    require(sha256(prefix).hexdigest() == record["trajectory"], "trajectory")
    require(smoke or ref["sha256"] == record["sha256"], "checkpoint")
    stages = ("dx", "dw", "vocabulary", "vocabulary_dx", "vocabulary_dw", "residual")
    sizes = (42, 42, 1, 1, 1, 12)
    expected = {
        (s, t, c, ix)
        for s in steps
        for t, num in zip(stages, sizes)
        for c in range(num)
        for ix in range(6 if num == 1 else 1)
    }
    for r in record["rows"]:
        sid = stages.index(r["stage"])
        step, t, c, ix = r["step"], r["stage"], r["call"], r["index"]
        expected.remove((step, t, c, ix))
        m, n, k = r["m"], r["n"], r["k"]
        dim, inner = (
            (256, 688),
            (688, 256),
            (688, 256),
            (256, 256),
            (256, 256),
            (128, 256),
            (128, 256),
        )[c % 7]
        shape = (
            (2048, inner, dim),
            (dim, inner, 2048),
            (2048, 4096, 256),
            (2048, 256, 4096),
            (4096, 256, 2048),
            (2048, 256, 688 if c % 2 else 256),
        )[sid]
        require(
            shape == (m, n, k)
            and r["tier"] == plan["choices"]["gcc"][t]
            and r["i"] == (73 * step + 107 * c + 19 * sid + 353 * ix) % m
            and r["j"] == (37 * step + 181 * c + 23 * sid + 67 * ix) % n,
            "coordinate",
        )
    require(not expected, "stage coverage")


def shift_round(v, shift):
    """Round an integer divided by 2**shift to nearest, ties to even."""
    q, r = divmod(v, 1 << shift)
    return q + int((r << 1) > (1 << shift) or ((r << 1) == (1 << shift) and q & 1))


def rounded(v, bits=24):
    shift = max(149 if bits == 24 else 0, abs(v).bit_length() - bits)
    return shift_round(v, shift) << shift


def dyadic(value, scale=298):
    require(math.isfinite(value), "nonfinite observation")
    v = math.ldexp(value, scale)
    require(v.is_integer(), "non-dyadic observation")
    return int(v)


def x87(token):
    # Intel extended storage, including explicit leading bit. Ignore ABI padding.
    raw = int.from_bytes(bytes.fromhex(token), "little")
    sign, exp, frac = raw >> 79, (raw >> 64) & 32767, raw & ((1 << 64) - 1)
    if not exp and not frac:
        return 0
    require(sign in (0, 1) and 0 < exp < 32767 and frac >> 63 == 1, "x87 value")
    shift = exp - 16383 - 63 + 298
    require(shift >= 0 or frac % (1 << (-shift)) == 0, "x87 lattice")
    return (-1 if sign else 1) * (frac << shift if shift >= 0 else frac >> -shift)


def partition(left):
    while left:
        size = 448 if left >= 896 else ((left // 2 + 15) // 16) * 16 if left > 448 else left
        yield size
        left -= size


def depth(k):
    # A term sees the remaining FMAs in its own block, its first add to
    # the running output and one add per following block. Other blocks'
    # internal FMAs do not operate on it.
    lengths = list(partition(k))
    return max(size + len(lengths) - i for i, size in enumerate(lengths))


def reference(terms, base):
    """Replay distinct rounding schedules using integer operations only."""
    serial = split = wide = extended = 0
    p = 0
    blocked = base
    for size in partition(len(terms)):
        part = 0
        for term in terms[p : p + size]:
            part = rounded(part + term)
            serial = rounded(serial + term)
            split = rounded(split + rounded(term))
            wide = rounded(wide + term, 53)
            extended = rounded(extended + term, 64)
        blocked = rounded(blocked + part)
        p += size
    r64, r80 = rounded(base + wide, 53), rounded(base + extended, 64)
    return dict(
        blocked=blocked,
        serial=rounded(base + serial),
        separate=rounded(base + split),
        raw64=r64,
        raw80=r80,
        store64=rounded(r64),
        store80=rounded(r80),
    )


def grid(v, fixed):
    peak = max(map(abs, v))
    if fixed:
        shift = 141
    elif peak:
        shift = max(0, peak.bit_length() - 15)
        shift += int(peak > (LIMIT << shift))
    else:
        shift = 149
    require(peak <= (LIMIT << shift), "out-of-range input")
    codes = [shift_round(x, shift) for x in v]
    error = quantization_error_bound_real(shift - 149, range_proved=True)
    return codes, shift, error


def integer(a, b, base, fixed):
    """Predict the integer paths independently, including their output grids."""
    aa, sa, ea = grid(a, fixed)
    bb, sb, eb = grid(b, fixed)
    k = len(a)
    width = signed_dot_accumulator_bits(16, 16, k)
    bound = (
        multiply_error_bound(
            Fraction(sum(map(abs, a)), UNIT * k), Fraction(sum(map(abs, b)), UNIT * k), ea, eb
        ).amount
        * k
    )
    if fixed:
        require(abs(base) <= LIMIT << 290, "out-of-range base")
        acc = shift_round(base, 290) * 256
    else:
        acc = 0
    worst = k * LIMIT**2 + (LIMIT * 256 if fixed else 0)
    require(worst < 1 << 63, "int64 range")
    peak = abs(acc)
    overflow32 = False
    lost = nonzero = 0
    for u, v, x, y in zip(aa, bb, a, b, strict=True):
        acc += u * v
        peak = max(peak, abs(acc))
        overflow32 |= not (-(1 << 31) <= acc < 1 << 31)
        if x and y:
            nonzero += 1
            lost += int(not u or not v)
    if fixed:
        final = shift_round(acc, 8)
        require(abs(final) <= LIMIT, "out-of-range output")
        value = final << 290
        bound += 2 * ea.amount
    else:
        original = base + (acc << (sa + sb))
        value = rounded(rounded(original, 53))
        bound += Fraction(abs(original), DEN) * (
            (1 + Fraction(1, 1 << 53)) * (1 + Fraction(1, 1 << 24)) - 1
        )
    return (
        value,
        bound,
        dict(
            width=width, worst=worst, peak=peak, nonzero=nonzero, lost=lost, overflow32=overflow32
        ),
    )


def rank(v):
    """Binary32 ordinal distance treats both signed zeros alike."""
    code = struct.unpack("<I", struct.pack("<f", math.ldexp(abs(v), -298)))[0]
    return -code if v < 0 else code


def compute(row, a, b, actual):
    k = row["k"]
    base = dyadic(row["base"])
    terms = [x * y for x, y in zip(a, b, strict=True)]
    spread = abs(base) + sum(map(abs, terms))
    total = base + sum(terms)
    # A common power-of-two lattice is preserved by rounding to coarser grids.
    # For these vectors it also excludes tiny nonzero intermediates.
    lattice = min(((x & -x).bit_length() - 299 for x in [base, *terms] if x), default=0)
    require(lattice >= -126 and spread < DEN << 126, "FP32 range assumptions")
    oracle = reference(terms, base)
    require(actual["blocked"] == dyadic(row["result"]), "native tile mismatch")
    require(all(oracle[key] == actual[key] for key in oracle), "rounding schedule")
    pos, neg = Fraction(spread + total, 2 * DEN), Fraction(spread - total, 2 * DEN)
    gamma = {p: higham_dot_gamma(k + 1, Fraction(1, 1 << p)) for p in (24, 53, 64)}

    def risk(factor):
        def interval(v):
            return RationalInterval(v * (1 - factor), v * (1 + factor))

        return detect_interval_cancellation(interval(pos), interval(neg)).zero_in_diff

    local = higham_dot_gamma(depth(k), Fraction(1, 1 << 24))
    local_bound = local * spread
    local_error = abs(total - actual["blocked"])
    require(local_error <= local_bound, "blocked path envelope")
    bounds = {key: gamma[24] * Fraction(spread, DEN) for key in MODES}
    for p, suffix in ((53, "64"), (64, "80")):
        bounds["raw" + suffix] = gamma[p] * Fraction(spread, DEN)
        bounds["store" + suffix] = bounds["raw" + suffix] * (1 + Fraction(1, 1 << 24)) + Fraction(
            abs(total), DEN << 24
        )
    codes = {}
    for key in ("q8", "scaled16"):
        result, bounds[key], codes[key] = integer(a, b, base, key == "q8")
        require(result == actual[key], "integer reconstruction " + key)
    errors = {}
    for key, v in actual.items():
        err = Fraction(abs(total - v), DEN)
        bound = bounds[key]
        require(err <= bound, "outside local envelope " + key)
        errors[key] = (
            float(err),
            float(err / bound) if bound else 0.0,
            abs(rank(rounded(total)) - rank(v)) if not key.startswith("raw") else None,
            bool(total and not v),
            total * v < 0,
        )
    return dict(
        stage=row["stage"],
        exact_numerator=total,
        exact_zero=total == 0,
        lattice=lattice,
        overlap=risk(gamma[24]),
        path_overlap=risk(local),
        path_ratio=float(local_error / local_bound) if local_bound else 0.0,
        condition=spread / abs(total) if total else None,
        codes=codes,
        errors=errors,
    )


def timings(groups, blocks, calls, kind, mode):
    # One cycle covers every shape once per randomized block.
    denom = sum(g["n"] for g in groups) * calls
    means = sorted(sum(g["ns"][kind][mode][i] for g in groups) / denom for i in range(blocks))
    return dict(
        median_ns=median(means), p10_ns=means[blocks // 10], p90_ns=means[-1 - blocks // 10]
    )


def validate_measurements(measured, rows, smoke):
    require(measured["masks"] and all(ms == [0] for ms in measured["masks"]), "thread placement")
    instructions = measured["build"]["instructions"]
    for fn, patterns in INSTRUCTIONS.items():
        for expr, line in zip(patterns, instructions[fn], strict=True):
            require(re.search(expr, line), "instruction evidence " + fn)
    groups = measured["groups"]
    blocks = 1 if smoke else 19
    calls = measured["calls"]
    require(measured["blocks"] == blocks and calls == 16, "trial design")
    require(
        {g["k"]: g["n"] for g in groups} == Counter(r["k"] for r in rows)
        and len(groups) == len({g["k"] for g in groups}),
        "timing panel coverage",
    )
    for g in groups:
        for state in g["control"].values():
            verify_control(state)
        require(
            set(g["flags"]) == set(MODES[:-1]) and not any(g["flags"].values()), "arithmetic flags"
        )
        ops = g["ops"]
        require(
            ops["streams"] == ops["threads"] == 1
            and ops["nodes"]
            and all(n["runtimePrecision"] == "f32" for n in ops["nodes"]),
            "OpenVINO runtime type",
        )
        for key in ("api", "inner"):
            require(set(g["ns"][key]) == set(MODES if key == "api" else MODES[:-1]), "timing arms")
            for times in g["ns"][key].values():
                require(len(times) == blocks and min(times) > 0, "timing samples")
    return {
        kind: {mode: timings(groups, blocks, calls, kind, mode) for mode in groups[0]["ns"][kind]}
        for kind in ("api", "inner")
    }


def accuracy(metrics, key):
    errors, ratios, distances, zeros, opposite = zip(*(m["errors"][key] for m in metrics))
    result = dict(
        max_abs=max(errors),
        mae=math.fsum(errors) / len(errors),
        peak_fraction_of_bound=max(ratios),
        silent_zeros=sum(zeros),
        sign_changes=sum(opposite),
    )
    if not key.startswith("raw"):
        result["correctly_rounded_fp32"] = distances.count(0)
        result["median_fp32_steps"] = median(distances)
        result["max_fp32_steps"] = max(distances)
    return result


def audit(root=HERE, smoke=False):
    record = read(root / "capture.json")
    raw = gzip.decompress((root / "operands.f32.gz").read_bytes())
    validate_capture(record, raw, smoke)
    rows = record["rows"]
    measured = read(root / "measurements.json")
    times = validate_measurements(measured, rows, smoke)
    values = measured["values"]
    require(
        set(values) == set(ALL) and all(len(col) == len(rows) for col in values.values()),
        "result panel",
    )
    metrics = []
    p = 0
    for j, row in enumerate(rows):
        k = row["k"]
        operands = [dyadic(v, 149) for v in struct.unpack_from(f"<{2 * k}f", raw, p)]
        p += 8 * k
        actual = {
            key: (x87(col[j]) if key == "raw80" else dyadic(col[j])) for key, col in values.items()
        }
        require(
            all(rounded(actual[key]) == actual[key] for key in MODES), "stored result precision"
        )
        metrics.append(compute(row, operands[:k], operands[k:], actual))
    require(p == len(raw), "operand panel size")
    stages = {}
    for stage in sorted({m["stage"] for m in metrics}):
        subset = [m for m in metrics if m["stage"] == stage]
        stages[stage] = dict(n=len(subset), accuracy={key: accuracy(subset, key) for key in MODES})
    integer_diagnostics = {}
    for key in ("q8", "scaled16"):
        counts = [m["codes"][key] for m in metrics]
        integer_diagnostics[key] = dict(
            products_nonzero=sum(c["nonzero"] for c in counts),
            products_erased=sum(c["lost"] for c in counts),
            max_dot_bits=max(c["width"] for c in counts),
            max_abs_bound=max(c["worst"] for c in counts),
            max_abs_prefix=max(c["peak"] for c in counts),
            dots_exceeding_int32=sum(c["overflow32"] for c in counts),
        )
    conditions = [m["condition"] for m in metrics if m["condition"] is not None]
    worst = max(range(len(metrics)), key=lambda j: metrics[j]["condition"] or 0)
    return dict(
        max_condition_row=worst,
        max_condition_exact_numerator=str(metrics[worst]["exact_numerator"]),
        overlapping_rows=[j for j, m in enumerate(metrics) if m["overlap"]],
        path_overlapping_rows=[j for j, m in enumerate(metrics) if m["path_overlap"]],
        path_peak_fraction_of_bound=max(m["path_ratio"] for m in metrics),
        path_depth={str(r["k"]): depth(r["k"]) for r in rows},
        n=len(rows),
        terms=len(raw) // 8,
        exact_zero=sum(m["exact_zero"] for m in metrics),
        min_lattice_exp=min(m["lattice"] for m in metrics),
        interval_overlap=sum(m["overlap"] for m in metrics),
        max_condition=max(conditions),
        median_condition=median(conditions),
        kappa_over_1000=sum(c > 1000 for c in conditions),
        integer=integer_diagnostics,
        accuracy={key: accuracy(metrics, key) for key in ALL},
        timing=times,
        stages=stages,
    )


if __name__ == "__main__":
    report = audit()
    require(report == read(HERE / "summary.json"), "recomputed arithmetic report")
    print("Training arithmetic replay verified", report["n"], "dots", report["terms"], "products")
