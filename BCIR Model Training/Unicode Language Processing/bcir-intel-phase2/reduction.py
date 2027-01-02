"""Exploratory L0 adjoint decomposition on copies of the step-17 tensors."""

import ctypes as ct


def measure(read, lib, m, pos, expected, duplicate):
    import numpy as np

    def verify(ok, message):
        if not ok:
            raise ValueError(message)

    def norm(x):
        return float(np.linalg.norm(x.astype(np.float64)))

    fp = ct.POINTER(ct.c_float)
    read.phase2_row.argtypes = [ct.c_void_p, ct.c_uint]
    read.phase2_row.restype = fp

    def copy(k, cols):
        addr = read.phase2_row(m.ptr, k)
        verify(bool(addr), "unregistered WG11 shape")
        return np.ctypeslib.as_array(addr, shape=(2048, cols)).copy()

    x, z, v, p, dp, dc, dz = (copy(i, n) for i, n in enumerate((256, 22, 22, 231, 231, 22, 22)))
    row = pos * 256
    verify(np.array_equal(x[row], x[row + 1]) == duplicate, "normalized input identity")
    verify(np.array_equal(z[row], v[row + 1]), "first prefix")
    verify(np.array_equal(z[row], z[row + 1]) == duplicate, "tied vectors")
    adjoint = lib.bcir_asm_avx2_wedge_bwd_pool
    adjoint.argtypes = [ct.c_void_p, *([ct.c_size_t] * 3), *([fp] * 6)]
    adjoint.restype = None
    dw = lib.bcir_asm_avx2_mm_kblock_dw_gnorm_pool
    dw.argtypes = [
        ct.c_void_p,
        ct.c_int,
        ct.c_int,
        *([ct.c_size_t] * 3),
        ct.c_float,
        fp,
        fp,
        ct.c_float,
        fp,
        ct.POINTER(ct.c_double),
    ]
    dw.restype = None

    def backward(a, b):
        result = np.empty_like(z)
        adjoint(None, 8, 256, 22, *(t.ctypes.data_as(fp) for t in (z, v, p, a, b, result)))
        return result

    def reduce(u):
        out = np.zeros((22, 256), np.float32)
        sq = ct.c_double()
        dw(
            None,
            1,
            0,
            22,
            256,
            2048,
            1,
            u.ctypes.data_as(fp),
            x.ctypes.data_as(fp),
            1,
            out.ctypes.data_as(fp),
            ct.byref(sq),
        )
        verify(np.isclose(norm(out) ** 2, sq.value, rtol=1e-5), "squared norm")
        return out

    def wide(u):
        return u.astype(np.float64).T @ x.astype(np.float64)

    verify(backward(dp, dc).tobytes() == dz.tobytes(), "adjoint replay")
    verify(reduce(dz).tobytes() == expected.tobytes(), "weight gradient replay")
    # Keep only the second output as the source of the reverse pass.
    a, b = np.zeros_like(dp), np.zeros_like(dc)
    a[row + 1] = dp[row + 1]
    b[row + 1] = dc[row + 1]
    pair = backward(a, b)
    rest = backward(dp - a, dc - b)
    verify(np.count_nonzero(pair[:row]) + np.count_nonzero(pair[row + 2 :]) == 0, "causal prefix")
    opposite = np.array_equal(pair[row], -pair[row + 1])
    combined = dz.copy()
    native_pair = reduce(pair)
    matched = 0
    if duplicate:
        # A binary64 product of two binary32 values is exact here. The second
        # FMA subtracts that product from the rounded first product.
        product = np.outer(pair[row].astype(np.float64), x[row].astype(np.float64))
        residual = (product.astype(np.float32).astype(np.float64) - product).astype(np.float32)
        matched = int(np.count_nonzero(native_pair == residual))
        verify(matched == 22 * 256, "FMA residual")
        # Only identical normalized input rows allow this reassociation.
        combined[row] = dz[row].astype(np.float64) + dz[row + 1]
        combined[row + 1] = 0
        verify(opposite and norm(wide(pair)) == 0, "paired cancellation")
    native_rest = reduce(rest)
    return dict(
        duplicate=duplicate,
        opposite=bool(opposite),
        dz_first=norm(pair[row]),
        dz_second=norm(pair[row + 1]),
        pair_native=norm(native_pair),
        fma_equal=matched,
        combined=norm(reduce(combined)),
        combined_gap=norm(reduce(combined).astype(np.float64) - wide(dz)),
        pair_wide=norm(wide(pair)),
        full_native=norm(expected),
        full_wide=norm(wide(dz)),
        rest_native=norm(native_rest),
        rest_wide=norm(wide(rest)),
        difference=norm(expected - native_rest),
        residual_gap=norm(expected.astype(np.float64) - native_rest - native_pair),
        dz_rounding=norm(dz.astype(np.float64) - pair - rest),
    )
