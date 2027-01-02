"""Check the pinned C wedge against a scalar directional derivative."""

import ctypes as ct
import json
import math
from pathlib import Path
import sys


def value(z, smooth):
    a, b, c, x, y, t = z
    p, q, r = x * b - y * a, x * c - t * a, y * c - t * b
    square = p * p + q * q + r * r
    n = math.sqrt(square + 1e-12 if smooth else max(square, 1e-12))
    u = math.sqrt(max(x * x + y * y + t * t, 1e-12))
    return (p + q / 2 + r / 4 + ((x * p - t * r) * 0.25 - (x * q + y * r) * 0.125) / u) / n


def verify(library, smooth):
    lib = ct.CDLL(str(library.resolve()))
    F = ct.c_float * 6
    result = []
    for case, eps, index, tied in [
        ("shared", 0, 4, True),
        ("independent", 0, 4, False),
        ("below", 0.8e-6, 4, False),
        ("above", 1.2e-6, 5, False),
        ("ordinary", 0.02, 5, False),
    ]:
        z = F(1, 0, 0, 1, eps, 0)
        v, p, c, dz = F(), F(), F(), F()
        dp, dc = F(0, 0, 0, 1, 0.5, 0.25), F(0, 0, 0, 0, 0.25, -0.125)
        ids = (ct.c_uint32 * 2)(1, 1 if tied else 2)
        lib.bcir_asm_avx2_wedge_fwd_pool(None, 1, 2, 3, z, v, p, c)
        if lib.bcir_tied_wedge(1, 2, 3, ids, 2, z, 6, dp, 6, dc, 6):
            raise ValueError(case)
        lib.bcir_asm_avx2_wedge_bwd_pool(None, 1, 2, 3, z, v, p, dp, dc, dz)
        derivative = dz[index] + (dz[index - 3] if tied else 0)
        h = max(eps, 1e-6) * 1e-5

        def loss(step, z=z, index=index, tied=tied):
            x = list(z)
            x[index] += step
            if tied:
                x[index - 3] += step
            return value(x, smooth)

        reference = (loss(h) - loss(-h)) / (2 * h)
        if not math.isclose(derivative, reference, abs_tol=0.001, rel_tol=3e-6):
            raise ValueError((case, derivative, reference))
        result.append(dict(case=case, eps=eps, h=h, c=derivative, numeric=reference))
    return result


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    tests = {
        name: verify(folder / (name + ".so"), name == "smooth") for name in ("stable", "smooth")
    }
    Path(__file__).with_suffix(".json").write_text(json.dumps(tests, indent=2) + "\n")
