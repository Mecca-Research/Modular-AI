# Key-value design testing: a deeper and wider plan (2026-12-24)

Plan only. Figures marked **M** were measured on this host today (speed probes of a few steps on random
tokens, `size-ladder-2026-12-24/kv_probe.py`, raw output `kv_probe.jsonl`); **E** marks estimates.
Paper results are the papers' own claims, read from the 14 papers' PDFs; none was reproduced here.
The survey's v1 and v11 files differ in bytes but their extracted text reads the same, so it is cited once.

## Where key-value work stands

| Design | What was tested | Result | Source |
|---|---|---|---|
| GQA (B0, A2) | 4 heads, 2 key-value groups only, d 128 / 256 | B0 kv1 51.7%, A2 63.8% at 0.74M; MQAR-16 at chance for every arm | R0 2026-12-20, R0b 12-23 |
| Delta-rule state (GDN-2, KDA, Keyed-Wedge) | pure and 3:1, 2:1, 1:1 hybrids | kv1 0.4-7.5%, all below the keep rule | R0, R0b |
| MLA | only inside H1 hybrids (NoPE, Canon, mHC) | 1.6-4.1% kv1; never tested alone against GQA | R0, R0b |
| MPK Kalman slots | 16 and 32 slots, 1:1 beside GQA and alone | MH11 kv1 72.0%, passkey 49%; pure MPK 77.7% kv1 but no ordered copy; the Markov chain adds nothing beside attention | MPK pilot 12-24 |
| Learned memory (Titans MAG) | one branch at 4.8M | no recall gain, did not store facts | memory ablation 12-16 |
| Structured retrieval | exact joins outside attention, answer and per-hop readouts | 96.8% unseen two-hop; answer readout 100% one-hop; unseen paths seed-dependent | memory ablation 12-16 to 12-24 |

What has never been varied: the number of key-value groups, head size, MLA's latent size alone against
GQA, how much of the key carries position, slot count past 32, where in depth the key-value layers sit,
per-layer budgets, stored precision, any eviction or merging, and the memory layout of the cache itself.
Multi-query recall (MQAR-16/32) has never been above chance, so the hardest task is still untested.

## Measured on this host (M): speed and decode state at the R0 shape

d 128, 4 layers, 4 heads, vocabulary 512, batch 16 x 256, AMX, 4 threads. 4K state is one sequence's
cache at 4,096 tokens in FP32.

| Setting | Non-embedding | tok/s | 4K state |
|---|---:|---:|---:|
| B0: GQA, 4 heads / 2 groups | 787,584 | 86,761 | 8,192 KiB |
| MHA: 4 groups | 853,120 | 83,504 | 16,384 KiB |
| MQA: 1 group | 754,816 | 90,329 | 4,096 KiB |
| 8 heads / 2 groups (head size 16) | 754,816 | 71,840 | 8,192 KiB |
| 2 heads / 1 group (head size 64) | 787,584 | 96,756 | 8,192 KiB |
| MLA x 4, latent 64 | 861,568 | 72,630 | 5,120 KiB |
| MLA x 4, latent 32 | 812,288 | 74,519 | 3,072 KiB |
| MLA x 4, no position | 820,608 | 83,471 | |
| GQA x 4, no position | 787,584 | 87,345 | 8,192 KiB |
| SWA window 32 / GQA, 1:1 | 787,584 | 53,724 | 8,192 KiB (engine counts the full cache) |
| SWA window 128 / GQA, 1:1 | 787,584 | 26,605 | same |
| MPK/GQA 1:1, 16 slots | 827,608 | 56,680 | 4,130 KiB |
| MPK/GQA 1:1, 64 slots | 870,616 | 21,966 | 4,232 KiB |
| MPK/GQA 1:1, 128 slots | 985,304 | 8,634 | 4,368 KiB |
| MPK, MPK, MPK, GQA (3:1) | 847,620 | 48,816 | |
| MPK, GQA, GQA, MPK | 827,608 | 57,556 | |
| pure MPK, 16 slots | | | 68 KiB |

Two engine limits show up before any training:
- **Windowed attention is slower than full attention** (window 128 runs at a third of B0's speed at
  T 256), and its state is counted as the full cache. The SWA kernel needs fixing before any
  local/global sweep means anything for speed or memory.
- **MPK slot counts above 32 cost too much** (64 slots 2.6x, 128 slots 6.6x slower than 16), because
  the core is scalar FP64. A vectorized FP32 forward comes before the slot-count sweep.

## The tracks

Each track names its arms, what it needs first, and its size on this host. Every training arm keeps B0's
non-embedding count within 2%, uses the R0b keep rule against B0, and reports recall, BPB where it applies,
tok/s and decode bytes, so all arms land on one chart: recall and BPB against bytes of state.

### K1. Shape sweep with the engine as it is (no engine work)

Arms at R0 (3 seeds each; about 3 minutes a run, **M**):
- Groups: MQA (1), GQA (2), MHA (4) at 4 heads; 8 heads with 1 and 2 groups; 2 heads with 1 group.
- MLA alone against GQA at equal cache bytes: latent 32 (3,072 KiB) against MQA (4,096 KiB), latent 64
  against GQA-2. TransMLA argues MLA is more expressive than GQA at the same cache size, and EfficientLLM
  reports MLA with the lowest perplexity at 0.5-3B; this tests both at our size.
- How much of the key carries position: MLA with no position, and with decoupled RoPE dims 4, 8 and 16
  (MHA2MLA keeps position only on the dims that matter most to the scores).
- MPK placement: 1:1 MPK first (MH11, done), M-G-G-M, 3:1, and MH11 with 4 groups or 8 heads.

Then the four best by the keep rule and the cache-bytes chart go to R1 (4.4M, 20M tokens; about
17 minutes a run, **M**-based), 3 seeds.

Size: about 2.5 hours at R0 and 3.5 hours at R1 (**E**).

### K2. Engine work the later tracks need

1. Vectorized FP32 MPK forward (and backward), so 64 and 128 slots train near the 16-slot speed.
2. A real sliding-window kernel and a state count that keeps only the window.
3. Per-layer shapes in the spec: key-value groups and MLA latent size per layer (an ABI 6 extension,
   like `mpk_states` and `wedge_rank`), so per-layer budgets can be trained rather than only applied.
4. A key-value hook for evaluation: a reference forward (numpy is enough at these sizes) that reads a
   trained checkpoint and lets a test evict, merge, factor or quantize K and V before attention reads them.
   The engine has no cached decode, so this is the cheapest way to test compression on trained models.

Size: one or two working sessions, no training (**E**).

### K3. Per-layer and per-head budgets (project idea 1, with PyramidKV, LAVa, RAPID and DynaCalKV)

Two forms, so the post-hoc result tells the trained one where to spend.

**K3a, after training (needs K2.4 only).** On the seed-101 checkpoints of stage 1 (B0, A2, MH11 at R0 and
R1, B0 at L1), fix a total cache budget of 50%, 25%, 12.5% and 6% of full FP32 and split it by:
- uniform (the control);
- pyramid, more in lower layers (PyramidKV's finding that attention narrows with depth);
- the inverse pyramid;
- sensitivity: each layer's and head's second-order attention-output error, as RAPID and LAVa derive it,
  or a gradient-based Fisher score, with rank (SVD of each head's K and V) and bits
  (BF16, INT8, INT4) chosen together under the budget;
- head grouping by similarity (DynaCalKV groups key heads by CKA and gives each group its own rank).

Score kv1, passkey, ordered recall and L1 dev BPB at each budget. No training, so about 2-3 hours of
evaluation for all of it (**E**).

**K3b, trained.** Train B0's shape with the per-layer latent sizes or group counts that K3a's best
allocation picked, against uniform at the same total bytes, at R0 and R1, 3 seeds. This answers whether
a model trained with a budget does better than a model compressed after training. About 3 hours (**E**,
after K2.3).

### K4. Learned compression under a memory limit (project idea 2, with MTLA and the learned first-stage paper)

New mixer kinds, each with the same gradient and thread checks the wedge port passed today:
- **Temporal merging (MTLA):** a small network writes the weights that merge each run of s adjacent
  latent vectors into one (s = 2 and 4), with MTLA's stride-aware causal mask so training matches what
  decode would see. The paper reports 5.3x speed and 8.3x less GPU memory than MHA on speech translation.
- **Learned retention:** a per-token, per-head keep gate trained with a Gumbel-sigmoid relaxation and a
  penalty on the kept fraction above a target (12.5% and 25%), hard eviction at test time. A variant lets
  the target float, as GVote and the budget-free ICLR 2026 paper argue for.
- **Merge where keys don't conflict:** the first-stage compression paper (2612.33628) places run borders
  where merging would mix conflicting keys and values and keeps half the budget as exact tokens; a
  trainable form is the retention gate above plus a learned merge for the rest.
- Controls at the two ends: MPK (fixed state, 68 KiB pure) and structured retrieval (state outside the
  model).

Arms at R0, then the best two at R1, 3 seeds; about 4 hours of training after one to two sessions of
engine work (**E**). RoCoKV's uncertainty-guided pruning and SeKV's zoom-in recall target long generated
reasoning and 100K-token contexts, so they are noted as later baselines, not arms at this size.

### K5. Cache layouts that fit the hardware (project idea 3)

A C microbenchmark of single-sequence decode attention over a cache of 1K to 64K tokens on this host:
- layouts: token-major, head-major, and AMX-packed BF16 blocks of 16 tokens x 32 values (one 1 KiB tile
  per load, 16 cache lines), plus INT8 blocks with one scale each for the INT8 tile instruction;
- block sizes swept across the 48 KiB L1, 2 MiB L2 and the roughly 100 MiB usable L3 share measured
  on Dec 14;
- software prefetch of the next block while the tiles multiply the current one.

Report GB/s against the 51-56 GB/s DRAM read rate measured on Dec 14, and the share of time the loads
hide behind the multiplies. This CPU has no DMA engine for this; prefetch is its version of overlapping
transfer with compute. True DMA overlap needs a GPU or an accelerator, so that part goes to other
hardware. About 1 hour of compute per host (**E**). The winning layout then becomes the layout of the
engine's decode path, which has to be written first (the engine only does whole-sequence forwards today).

### K6. Harder recall so the sweeps can separate

MQAR-16 and MQAR-32 sit at chance for every arm, B0 included, so they can't rank designs yet. Add an
MQAR-weighted training stream (`recall_gen` makes any mix locally), and score ordered recall and passkey at
2,048 and 4,096 tokens with the engine's online softmax, which keeps evaluation memory linear.

## Order and size on this host

| Step | Needs | Host time (**E**) |
|---|---|---:|
| K1 at R0, then R1 | nothing | about 6 hours |
| K6 streams and long-T scoring | nothing | under 1 hour |
| K2 engine work | | 1-2 sessions |
| K3a post-hoc budgets on stage-1 checkpoints | K2.4 | about 3 hours |
| K5 layout microbenchmark | | about 1 hour |
| K4 learned compression arms | K2, new mixers | about 4 hours |
| K3b trained budgets | K2.3, K3a | about 3 hours |

This runs after the size ladder's stage 1 (now running, about 10 hours) or between its stages; the host
runs one training job at a time.

## Other platforms

- **K5 on every host available:** the layout result depends on the cache sizes and vector units, so the
  same microbenchmark on the 2-core Haswell (Gemini/Antigravity, AVX2, no AMX) and on Codex's EPYC
  (AVX-512 without AMX) is the hardware-portable method the project's plan calls for. A GPU host is where DMA
  overlap and tensor-core tiling can be measured.
- **K1 and K4 winners up the size ladder:** they join the ladder's 13M and 24M rungs here and its 65M
  and 165M rungs on a many-core machine, so a design that only helps at small size shows up.

## Decision rules

- A design is kept when it passes R0b's keep rule against B0 and sits on the recall-or-BPB against
  decode-bytes front at two rungs, with seed noise taken into account (kv1 differences under 5 points and
  BPB differences under 0.015 are noise at 3 seeds).
- For budgets (K3): a non-uniform allocation wins when it beats uniform at the same bytes on recall at two
  budget levels, on all three seeds.
- For learned compression (K4): a trained-with-budget arm wins when it beats the same budget applied after
  training (K3a) by more than noise.
- The project's middle-ground rule decides between front members: the smaller or faster design, unless the larger
  one's accuracy gain is past noise.

## Papers read and what each supplies

| Paper | Used for |
|---|---|
| Multi-head Temporal Latent Attention (NeurIPS 2025) | K4 temporal-merge arm, stride-aware mask |
| KV cache optimization survey (2603.20397) | taxonomy: eviction, compression, hybrid memory, new attention, combinations |
| TransMLA (2502.07864) | K1 claim to test: MLA beats GQA at equal cache |
| MHA2MLA (ACL 2025) | K1 partial-RoPE arms; joint SVD for K3a |
| LAVa (2509.09754) | K3a sensitivity-based layer and head budgets |
| PyramidKV (2406.02069) | K3a pyramid allocation |
| Adaptive budget without manual setting, GVote (2509.03136) | K4 floating-target retention |
| DynaCalKV (2607.24331) | K3a head grouping and adaptive rank |
| RAPID (2612.32443) | K3a rank and precision allocation from second-order error |
| SeKV (2606.31145) | later baseline: resolution-adaptive recall for long contexts |
| Learned first-stage compression (2612.33628) | K4 conflict-aware merging, budget by marginal gain |
| RoCoKV (2611.25433) | later baseline: pruning for long reasoning traces |
| EfficientLLM (2505.13840) | K1 reference: MQA best memory, MLA best perplexity at 0.5-3B |
