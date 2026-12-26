"""Offline regressions. Supply KV_CLI and KV_MODEL for compiled checks."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

import numpy as np

import stage3_posthoc_kv_and_transmla as kv


class Review(unittest.TestCase):
    def test_manifest(self):
        root = Path(__file__).resolve().parents[1]
        manifest = json.loads((root / "MANIFEST.json").read_bytes())
        files = {entry["path"]: entry for entry in manifest["files"]}
        self.assertEqual(len(files), manifest["file_count"])
        self.assertEqual(set(files), {
            p.relative_to(root).as_posix() for p in root.rglob("*")
            if p.is_file() and p.name != "MANIFEST.json" and "__pycache__" not in p.parts
            and p.suffix not in (".pyc", ".so", ".kvckpt")
        })
        for name, entry in files.items():
            data = (root / name).read_bytes()
            self.assertEqual(len(data), entry["bytes"], name)
            self.assertEqual(hashlib.sha256(data).hexdigest(), entry["sha256"], name)

    def test_no_lookahead(self):
        rng = np.random.default_rng(12)
        x = rng.normal(size=(48, 32)).astype(np.float32)
        for bits, rotate, split in ((4, False, 0), (4, True, 0), (4, False, .02), (8, False, 0)):
            y = x.copy()
            y[23:, :16] *= 10000
            a = kv.quant_dequant_per_chan(x, bits, rotate, split)
            b = kv.quant_dequant_per_chan(y, bits, rotate, split)
            np.testing.assert_array_equal(a[:23], b[:23])
        with self.assertRaises(ValueError):
            kv.quant_dequant_per_chan(x[:, :-1], 4, True)

    def test_bpb_bounds(self):
        ck = type("Fixture", (), {"vocab": 4})()
        for x in ([], [1, 2], [1, 2, 4]):
            with self.assertRaises(ValueError):
                kv.eval_bpb_windows(ck, np.array(x), np.ones(4), 2, 1)

    @unittest.skipUnless(os.getenv("KV_MODEL"), "requires an R0 A1 checkpoint")
    def test_budget(self):
        ck = kv.KVCheckpoint(Path(os.environ["KV_MODEL"]))
        x = np.arange(256)
        base = kv.run_seq_with_kv_hook(ck, x)
        for policy in ("Uniform", "ConflictCut_Exact50", "RAPID_Curvature_SVD"):
            log = []
            y = kv.run_seq_with_kv_hook(ck, x, budget_policy=policy, budget_frac=.125, budget_log=log)
            self.assertEqual(len(log), ck.layers)
            if policy != "RAPID_Curvature_SVD":
                self.assertEqual(log[0]["retained_per_head"], 24)
            np.testing.assert_allclose(y[:128], base[:128], atol=1e-5, rtol=1e-5)

    @unittest.skipUnless(os.getenv("KV_CLI"), "requires compiled runner")
    def test_rejections(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "train"
            out = Path(tmp) / "metrics.json"
            args = [os.environ["KV_CLI"], "train_recall", "A1_GQA_B0", "1", path,
                    tmp, "1", "1", "0.001", Path(tmp) / "ckpt", out]
            def refuses(argv):
                proc = subprocess.run(argv, capture_output=True, timeout=5)
                self.assertEqual(proc.returncode, 1)
                self.assertFalse(out.exists())
            refuses(args[:-1])
            for i, bad in ((3, "-1"), (6, "0"), (7, "65"), (8, "NaN")):
                refuses(args[:i] + [bad] + args[i + 1:])
            for version, n, t in [(0, 1, 256), (1, 0, 256), (1, 1, 0xffffffff), (1, 1, 256)]:
                path.write_bytes(struct.pack("<8s5I36x", b"BCIRRCL1", version, 512, n, t, 100)
                                 + b"\xff" * 1284)
                refuses(args)
            for name in ("train", "dev", "test_bcir", "test_gpt"):
                (Path(tmp) / (name + ".bin")).write_bytes(b"\x01\x00")
            (Path(tmp) / "tok_byte_lens.u8").write_bytes(b"\x01" * 4096)
            refuses([args[0], "train_lm", *args[2:4], tmp, "1", "1", "256", *args[8:]])


if __name__ == "__main__":
    unittest.main()
