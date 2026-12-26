# Stage 0 gate: GQA in the AMX ext engine vs bcir_decoder_train (2026-12-16)

Code: PR #844 head 1616820d (branch claude/mixer-ext-amx-bf16). Host: Xeon 6 model 173, 4 vCPU, AMX BF16 (host.txt).
Model: R1 shape, 8.62M params, d256, 6 layers, 4 heads / 2 KV heads, ff 704, BxT 8x512, 1,000 steps,
lr 1e-3, wd 0 (the engines differ on norm-gain decay), 2% warmup, cosine to 10%, 4 threads, dense contract 0x5A.
Data: stand-in. The frozen bake-off mix is not built (its Wikipedia stage needs Hugging Face), so a BPE-8192
was trained on the first 20 MB of curated_train.txt and the first 30 MB encoded (7.56M tokens).
Both engines start from the same weights (step-0 loss identical, 9.0600911) and read the same windows.

| run | last-50 train loss gap | held-out gap @1000 | speed vs dense |
|---|---|---|---|
| ext, fp64 guard off | -0.0083 | -0.025 | 0.908 (12,256 vs 13,502 tok/s) |
| ext, fp64 guard on (default) | -0.0048 | +0.020 | 0.750 (10,804 vs 14,408 tok/s) |
| noise floor: dense BF16 vs dense FP32 | +0.0116 | -0.0004 | n/a |
| dense vs dense, one FP32 ulp in one weight | 0.0000 | 0.0000 | n/a (absorbed by BF16 rounding) |

Per-100-step gaps swing both ways by 0.01-0.03 nats in every pair, including dense against itself.

Verdict against the plan as written:
- Loss (within 1e-3 nats): FAIL as written, but the gap is no larger than the dense trainer's own drift between
  its BF16 and FP32 runs (0.012 nats), so the 1e-3 limit sits below run-to-run noise at 1,000 steps.
- Speed (at least 90% of dense): PASS with the fp64 guard off (90.8%, thin; host timing noise is ~10%),
  FAIL with the default guard on (75%).
