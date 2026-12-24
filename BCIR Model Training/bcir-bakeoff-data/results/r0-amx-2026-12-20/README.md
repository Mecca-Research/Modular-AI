# Bake-off Stage 0 gate and R0 on the MIXER-EXT AMX engine (2026-12-16 and 2026-12-20)

Raw records for the section "Bake-off Stage 0 and R0 on this engine" of BCIR's
`docs/research/BCIR_MIXER_EXT_AMX_PORT_2026-12-14.md` (BCIR draft PR #844). The R0 driver and aggregator are
BCIR's `tools/models/bakeoff_r0/`. Hosts: 4-vCPU Xeon with AVX-512 and AMX BF16, 15 GiB (family 6 model 173 on
2026-12-16, model 167 on 2026-12-20).

| path | what it holds |
|---|---|
| `runs/ARM_sSEED.json` | R0 at lr 5e-4: 7 arms (B0, B1, R1, R2, H1, H2, H3) x seeds 101, 202, 303. Loss curve, tok/s, non-finite count, accuracy on every `recall/eval/` set up to T = 1,024 |
| `r0_results.md`, `r0_summary.json` | mean ± sd per arm and the R0 keep rule adopted on 2026-12-22 |
| `speed4t.json` | each arm's tok/s alone on 4 threads (120 steps, 2026-12-20) |
| `lrcheck/` | seed-101 learning-rate and batch checks (B0 at 1.25e-4 to 1e-2, batch 4 and 8; B1, R1, R2, H1 at other rates) |
| `diag/` | GDN-2 with Canon-A (`R1c`), and GDN-2 under the reference policy against the AMX policy over 300 steps |
| `stage0-gate/` | the 1,000-step GQA gate against `bcir_decoder_train` (2026-12-16: `RESULTS.md`, `gate_guard{0,1}.txt`, the dense noise floor `dd_*.txt`) and the 2026-12-20 speed recheck (`speed_g{0,1}_{a,b}`) |

Short version: the GQA arm's loss gap to the dense trainer sits inside the dense trainer's own BF16/FP32 drift,
and it runs at 91-93% of the dense trainer's speed with the FP64 guard off (74-75% with it on). In R0, only the
attention arms learn recall in one pass over the 5M-token stream (B0 kv1 51.7 ± 5.9%, B1 22.7 ± 3.2%); every
delta-rule and hybrid arm stays at chance, under the reference policy and with Canon-A too. No arm meets the
plan's original kv1 >= 99% rule; the rule adopted on 2026-12-22 (within 5 points of the best attention arm on kv1
and MQAR-16) keeps B0 alone.

The R0 training stream and eval sets are this folder's `recall` stage (built 2026-12-15, sha256 in
`reference/manifest_2026-12-15_partial.json`). The gate used stand-in data (a BPE-8192 trained on the first 20 MB
of the curated corpus), because the Wikipedia stage needs Hugging Face, which that host could not reach.
