# 1. Computer Science / AI (core realm): BCIR now, K_BCIR and the training line

Part of the research digest, built 2026-12-16. See README.md. Precursors (Binary Mathematics, BDI, Chimera) are in 1b-bcir-precursors.md.


**Sources**
- BCIR repo docs checkout at BCIR repo : HEAD 1d579eb5, 2026-12-14, 2,818 commits. Only the docs are checked out, so code, training/ and runtime sources were not read.
- The Modular-AI "BCIR Model Training" study folders.
- Notes from earlier sessions under /mnt/project-files/modular-ai.
- GPT Data transcripts.

**How to read this file**
- Transcript start dates come from decoding the conversation-ID hex prefix as epoch seconds. They are marked (inferred).
- "User" means the owner's own words. "Model" means text proposed by ChatGPT, Codex or Claude.
- Private and health content inside the transcripts has been left out.

---

## (a) What BCIR is now: one paragraph

BCIR stands for "Kolmogorov Binary Correspondence Intermediate Representation". It is a legality-first compiler and runtime stack at package version 0.2.0, under the BCIR Non-Commercial License 1.0.

- **The program model.** A program is a registry of typed claims over resources, ordered in phases and typed by lane.
- **The K_BCIR optimizer** chooses the cheapest legal plan for a given hardware state:
  - it prices a 12-axis integer/Q8 cost vector with min-plus search;
  - it uses measured, frozen cost tables;
  - only after the 25 laws R1–R25 have refused illegal candidates.
- **The Graph Execution Model (GEM/StreamPack)** executes the plan.
- **Four parallel rails** implement this:
  - a Python oracle;
  - an MLIR "law" rail in C++23 on LLVM 22/23;
  - a C23/C11 runtime;
  - a C++ seam.
- **Around this core** sit:
  - a subset C23 compiler (cfront) aimed at drivers;
  - an ASN.1/ECN and JSON serialization portfolio;
  - a hosted training lab and a native C decoder trainer;
  - a retrieval database;
  - early driver work (a UART simulator) and a planned native kernel.

Per README and docs/STATUS.md (generated, 2026-12-14), the measured footprint is:

| Item | Count |
|---|---|
| Python test functions | 5,171 |
| MLIR ops | 134 |
| Passes | 37 |
| Runtime C files | 500 |
| Modelled or real hardware channels | 9 |

The owner's stated purpose, in your words (Dec 2026):
- test whether database query, model optimization and a metaprogramming backend can replace monolithic model training and conventional coding agents, at a fraction of the cost and size;
- find the minimal SLM/MoE configuration;
- test architecture proposals directly.

The current evidence base for that goal:
- small CPU-trained models, up to about 11.5M parameters trained properly;
- larger 50M–600M models built and profiled but trained only a few steps.

Most of the AI-system, driver/kernel, Unicode/SLM-database and language-tooling ambitions are still roadmap (see (b)).

---

## (b) Subsystem map and maturity

Sources:
- docs/STATUS.md (2026-12-14);
- docs/BCIR_MASTER_ROADMAP.md §2.3 and §11;
- docs/REPO_CURRENT_STATE_AUDIT.md (audit header dated 2026-07-22, with later changelog entries);
- docs/BCIR_LANGUAGE_AND_SYSTEMS_ROADMAP.md (2026-12-11).

| Subsystem | Implemented on main | Boundary / roadmap only |
|---|---|---|
| **K_BCIR planner** (bcir/kbcir oracle plus MLIR law) | Min-plus search over a 12-axis Q8 vector; soft-DP temperature; Bayesian/conformal cost tables; MDL retune; e-graph; provenance manifest; measured dispatch inside K_BCIR (#822, 2026-10-29) | Learned priors never decide legality (by design). Device-specific certified priors wait on hardware rigs. |
| **Laws R1–R25** | 25 of 25 negative fixtures on both rails; 421 expected-error markers | PTL17 ("an agent may not edit its own verifier") is proposed only (12-11) |
| **GEM+/TMSAO** | GEM+ items G0–G31 landed (#740, 08-10, and later); TMSAO-1 (exact) and TMSAO-2 (bounded gap) certificates exist | TMSAO-3 (best measured) is an explicit hardware skip because there is no PMU/RAPL in the cloud VMs; it is not a target certificate |
| **IR levels** | BCIR-0 to BCIR-5 described as normative (LANGREF v0.2.0) | — |
| **C compiler** (cfront, bcir-cc) | Broad driver-oriented C23 subset, built in about 250 PRs in June; about 21 miscompiles found and fixed; CSUB-1 to CSUB-8 audits (Nov to Dec) | Not full ISO C23; `_Decimal*` blocked; CSUB-2 named "next" in §11. Draft **0.3b** is an unreleased candidate milestone for a freestanding, driver-oriented compiler/runtime (§6.2). |
| **Codegen / asm** | Portable C23 backend, LLVM/llc/lli/WASM, ELF objects for x86-64/aarch64/eBPF; ASM1–ASM3b x86 asm edge; bcir_asm_avx2.c 6×16 kernels (#845, 12-14) | No BCIR-native instruction selection. The #592 verdict was "do not build a general register-machine backend". BCIR cannot emit a standalone asm file: MC3 is open and no assembler exists. |
| **Hardware channels** | 9 channels: arm64_neon, arm64_sve, fpga_systolic, hbm_pim, nvidia_ptx, nvme_stream, riscv_rvv, x86_avx2, x86_avx512 | fpga_systolic, nvme_stream and hbm_pim are *modelled* with no resident driver; energy figures are models |
| **Serialization** | ASN.1 X.690/PER/OER/XER/JER and X.692 ECN in all three parts (#702–#730, Jul to Aug); laws R24/R25; JSON J1–J6 and P0–P6; BCAB v1 artifact container | BCAB has integrity checks but no signatures or trusted loader (MC14) |
| **AI training** | Hosted lab (Llama decoder; AdamW; SFT/DPO/PPO); native C decoder trainer (FP32 Llama/SwiGLU forward and backward, AdamW, PyTorch parity); BCIRQ8 v1 with TinyLlama parity gate; ExecutionPlan/StreamPack-driven training with BF16 arena (#820); MPA library (#843); numerical-contract propagation (#834) | The 32M/byte-native/progressive models are untrained at useful scale. No whole-decoder Q4, GPU kernel or serving. Hardware RL is simulated. **The MIXER-EXT ABI 6 runtime (Arch-7d engine) is not on main**; it lives only on branch claude/mixer-ext-amx-bf16 and unmerged PR #833. |
| **HAM** (memory residency planner) | Plans residency, prefetch and eviction; modelled to 3.18B params in 7.8 GiB (12-02 study) | Has no physical adapter and no transfers |
| **Databases** | Retrieval DB slices S1–S19 landed | Unicode 17 DB (UC-1 to UC-8) and SLM (SLM-1 to SLM-7): planned, no slice landed |
| **Interface phase** (IF-1 to IF-25, UDSI) | IF-1 and IF-2 landed (12-01 to 12-05) | IF-3, IF-4a–g, IF-5a–c, IF-6, IF-7a–c and BCIR-GEN GEN-0–5 exist only on PR #838's branch (open, 12-12). UDSI-4, UDSI-5 and UDSI-8 are deferred. |
| **AI system** (AIS-0, 11-08) | Design document only | AIS-1 to AIS-9: none landed (inferred from the absence of changelog entries) |
| **Drivers** | D0–D7 ladder defined; UART U0–U2 (device registry, protocol laws, polled driver against a simulated 16550); telemetry envelope ABI v0 plus SPSC live ring | No resident driver, Linux module, UAPI, IRQ service or IPC. Order is UART → virtio → PCIe/NVMe. |
| **Kernel** | BCIR-Linux fork as oracle (concept) | The native kernel track is roadmap. Under the §8 decision boundary, the Linux fork is used only for measured gaps. |
| **Ports from Python to native** | PORT-0 to PORT-6 and PORT-9; N3, N10–N14 and N13; Philox RNG; hardware SHA/CRC; native data loader; EM1–EM6 explicit stacks | PORT-7 (N6) and PORT-10 (N8) are recorded as STOP decisions |
| **Language & Systems** (Program Model, PTS, RFL, NET/Wasm, federated memory, sandbox, BENCH) | Roadmap merged 12-13 (#842) | All proposed. §11 item 8 says this order is "proposed, not accepted". |

**Structural risk named by the docs themselves.** "Intelligence ahead of substrate": learned components exceed the hardware evidence that would certify them (REPO_CURRENT_STATE_AUDIT, limitation 4).

---

## (c) K_BCIR: definitions, maths, lineage

### c.1 Current state (latest normative version)

Source: docs/BCIR_LANGREF.md v0.2.0, README.

1. **Central equation (constrained series-parallel)**

   `K_BCIR(G | H, Θ) = min_{π ∈ Legal(G,H)} M(π, Θ)  s.t.  R(π, Θ) ⪯ B(H, Θ)`

   - G is the claim graph.
   - H is the hardware state.
   - Θ is policy and parameters.
   - Legal(G,H) is the set of plans surviving R1–R25. Legality is decided *before* pricing.
   - M is the makespan of the canonical schedule: (max,+) over parallel branches, (min,+)⊗ composition over series.
   - R is an additive 12-dimensional resource/cost vector.
   - B is the live budget.

2. **Degenerate (sum) form**, the original 06-07 oracle:

   `K_BCIR = min_π Σ_i T_i ⊗ f_i(π) = min_π C_H(π,Θ)`

   - Per-item score = w(H,Θ,phase,policy)·(T_i ⊗ f_i).
   - ⊗ is element-wise Q8 coupling.
   - LANGREF's worked example, vec16, scores 7808.

3. **The 12 cost axes** (LANGREF line 132; kbcir/cost.py per transcript): compute, memory, fabric, sync, compile, thermal, power, reliability, security, accuracy, contention, verification.

4. **Temperature / soft-DP**
   - `F_T = −T·log Σ_π exp(−score(π)/T)`. This is a Gibbs free energy over plans.
   - It is differentiable: ∂F_T/∂w = E_π[C]. It is implemented as kbcir.softdp.
   - In use it is annealed, then frozen to a T = 0 table, which recovers the tropical (min,+) optimum.

5. **Measured costs**
   - Cost tables are a Bayesian posterior with conformal intervals.
   - The L3 retune law is MDL/BIC: ΔL = Σ regret_i/best_i − (k/2)·ln N > 0.
   - A provenance manifest acts as the plan's "commit hash".
   - Learning sits at levels L0–L3. "Learning proposes, certificates dispose": the learned model ranks candidates and never decides legality (R13 quarantine).

6. **Rewrite and memory laws (LANGREF §11)**
   - E-graph equality saturation realises a "liked/unliked-pair model".
   - Res(·) is one round of rewriting.
   - "Axiom of Memory Modules": a = Lim(Res(U)), a Knaster–Tarski least fixpoint.
   - Memory = Extract(Lim(Res(U))), admissible only if saturated.

7. **Two-truth separation (MOPC, §14)**
   - Classical truth v is kept separate from graded truth (v, w).
   - The graded algebra g_and/g_or/g_not gives "dynamic truth tables that learn".

8. **Enriched-operad memory interface (§15)**: O_L = ((O_L(n)), γ_L, η_L, L, I), with labels, a content-addressed index, and a trace of 2-cells.

9. **TMSAO ladder**: plan quality certificates TMSAO-1 (exact), TMSAO-2 (bounded gap), TMSAO-3 (best measured), TMSAO-4 (heuristic).

10. **Measured dispatch (#822, 2026-10-29)**
    - Real kernel timings now feed K_BCIR.
    - Example: a 9.84M decoder step is 79.5 ms on the preferred BF16 path versus 18.8 s on the portable path.
    - The ALIAS-SWEEP and the PX/GEO-3 workspace/rematerialisation plans (#820) are priced by K_BCIR. Result: BF16 arena 194.0 → 166.2 MB.
    - The 12-01 Pareto DAG for Arch-7d saved 11.9–27.4% (MODEL_ARCHITECTURE_ROADMAP, law 7).

### c.2 Variants

- **K_BCIR^UDSI** (Language & Systems roadmap §4.7, 2026-12-11; also PR #838 UDSI §11.7). Status: **proposed mapping only**, not a replacement for the normative vector.
  - `K_BCIR^UDSI = min_{π∈L} C_H(π,Θ) s.t. R ⪯ B`, with π = (S, E, L, M, Q, T): schema mapping, encoding, memory layout, materialisation, query/access, transport/storage.
  - Weights cover encode, decode, memory, query, network, storage, compile and verify.
  - WORM cost: C_total = C_write + N·C_read + C_storage + C_transfer.
  - The aim is a Pareto frontier over eight measurement dimensions.
  - Origin: model text in "AI Consciousness and BCIR Architecture Blueprint", Msg 22 §17 ("K_BCIR: optimizing the entire information lifecycle", about Nov to Dec 2026, inferred). The same model text said security must be a constraint, not a weight.
- **K_BCIR for virtual memory**: π covers page granularity, placement, allocation, prefetch, compression and sharing. Model proposal, same transcript Msg 24 §11. Not in the repo as normative (inferred: not found in docs beyond proposals).
- **Driver-local K_BCIR**: user decision in "AI Infrastructure Race" Msg 38 (about Nov 2026, inferred).
  - A master K_BCIR blueprint.
  - Templates and generics stay in MLIR.
  - Hardware-specific optimisers live *inside each driver*, so the JIT microkernel stays small.
  - Drivers self-optimise, and IPC aggregates telemetry.
  - The model then produced optimisation levels O1–O7 and a C interface.
- **Proposed cost terms on other roadmaps**: GEN-13 (K_BCIR grammar cost), PTS-16 (K_BCIR transformation cost), RFL-11 (reflection), NET profiles priced by K_BCIR. All proposed, all from the 12-11 roadmap.
- **13-axis question**: the user asked about a "13 dimension cost vector" (AI Infrastructure Race, Msg 36). The model answered that the code has 12 axes and no 13th is needed: keep the 12-axis ABI and add a candidate model underneath. The AIS-0 doc (11-08) also says no new cost axes; instead it populates the fabric and sync axes.

### c.3 Constructs borrowed from UTC / CMF / Axiom Mathematics

The user's own framing (Dec 16, 2026): the CMF/UTC modelling "has remained relevant as seen in K_BCIR algorithm optimizations". Concrete traceable borrowings:

| K_BCIR construct | Borrowed from | Evidence |
|---|---|---|
| Kolmogorov / "Binary Kolmogorov Complexity" framing; minimise E_gate × T_cycle against "the Physical Reality of the Lattice" | User's BDI-era text | "AI Legacy Bloat Issues", Msg 5 (2026-04-24, inferred). Part of it reads as pasted from another model (inferred). |
| min_π Σ T_i ⊗ f_i(π) tensor-coupled sum | User's formula | Posted by the user in "Executable Physical Complexity" (2026-05-24, inferred) |
| Least-action principle; thermodynamic layer ("pure UTC/USMI fuel"); tropical (min,+) semiring / shortest path over representation space | **Model** expansion of the user's formula, in UTC vocabulary | Same transcript. The tropical semiring and the free-energy temperature dial (F_T) are the surviving pieces in LANGREF. |
| Registry-aware Axiom module M = (X, R, P, T) → M_reg with Identity, Encoding/Layout, State/Registry, Claim/Execution, Verification and Θ layers; Reg = (rID, Domain, Base, Address, Size, Payload, Gens) | User asked that the Axiom module be "registry aware"; the model proposed the layers | "Axiom Math to Execution" (2026-05-12, inferred). The user cited the PDF "Logic, Math and Computational Primitives, The Binary Correspondence v2, GEM v7, C23 Driver Subset, GEM v8 Thesis…" (dated 2026-03-07) and said Axiom Maths and BCIR "remain separated". This is the likely origin of BCIR's claim registry (inferred). |
| "Axiom of Memory Modules" a = Lim(Res(U)) | Axiom Mathematics naming carried into LANGREF §11 | LANGREF §11. Phase "memory-module fixpoint" (June #163–#211). |
| Graded "dynamic truth tables that learn"; two-truth separation | Binary Correspondence as a Curry–Howard successor (user) | "Binary-correspondence-breakdown" (2025-09-20, inferred); "Analyze BCIR Repository", Msg 3 (about 10-13, inferred) |
| UTC framing of domains, constraints and limits ("use only the precision needed"); Smart Numbers, MPAT and AEDACI | User | "Floating Point Precision Limits", Msgs 1 and 5 (about 11-22, inferred). Led to the numerical contracts (#834, NUMERICAL_CONTRACT 11-23: "No universal format wins; select by role") and the AEDACI analysis in FP_400M (12-01). |
| Farey sequences, divisor and totient functions | User question | Same transcript, Msg 13. Became CRT + Farey rational reconstruction in the MPA library (#843, 12-13; MPA report 12-10). |
| Ford circles / Apollonian networks for tracking network growth | User | Same transcript, Msg 15. Became G1–G4 Apollonian/expander growth in GRAPH_PRECISION_G5 (#841, 12-07/12-13). Measured: topology changes BF16 error by 8.16×. |
| Grassmann / Plücker wedge ("geometric head") | Geometric-algebra line (Codex studies extending arXiv:2512.19428) | GEOMETRIC_HEAD_REVIEW 10-19. Later **retired** (see (d)). |

### c.4 Evolution (dated)

| Date | Event |
|---|---|
| 2025-09-20 (inferred) | Binary Correspondence framed by the user as a Curry–Howard successor |
| 2026-03-07 | PDF thesis bundle (BC v2, GEM v7/v8, C23 driver subset, BCIR, ROP/macro-assembly) cited by the user |
| 2026-04-24 (inferred) | K_BDI(G) = min(E_gate × T_cycle) (user); model refines it to K_BDI(G\|H,Θ) = min_π C_H(π,Θ) |
| 2026-05-24 (inferred) | User posts the Σ T_i ⊗ f_i form; model adds least-action, thermodynamic and tropical semiring layers |
| 2026-06-07 | "BCIR Stack pivot" (#153): renamed **K_BCIR**; Python oracle, MLIR/IRDL law, LangRef |
| 2026-06-12 to 06-16 | RCSP/Pareto (#175); calibration; regret ledger; soft-DP temperature; MDL; Bayesian/conformal; GNN-MoE gate; propose-verify; provenance; e-graph; memory fixpoint; two-truth; operad. First measured wins about 6.5× and 16× (#200–#201). |
| 2026-08-10 | GEM+/TMSAO architecture (#740) |
| 2026-10-29 | Measured dispatch inside K_BCIR (#822) |
| 2026-11-08 | AIS-0: one 12-axis planner for the whole AI system |
| Nov 2026 (inferred) | 13-axis question resolved as "keep 12"; driver-local K_BCIR decision |
| 2026-12-11 | K_BCIR^UDSI proposed mapping (merged as a roadmap 12-13) |

---

## (d) AI architecture and training studies, October to December 2026

### d.1 Current state (latest)

Latest result: **BCIR_ASM_XEON report 2026-12-14** (Modular-AI PR #240, pinned 6a258a47), a 10-arm architecture bake-off. Host: 2-core Haswell-EP with AVX2 + F16C. Each arm trained on only **123K–164K tokens**.

**R0 recall at about 0.73M params**

| Arm | Score | Outcome |
|---|---|---|
| B0 vanilla GQA | 0.503 | best |
| B1 | 0.475 | |
| G1 global wedge | 0.223 | **RETIRED** |
| R1 GDN-2, R2 KDA, H3 | — | retired |
| R3, W1, H2, H1 | — | promoted |

**R1 language modelling at about 4.8M params (val BPB, lower is better)**

| Rank | Arm | BPB | Note |
|---|---|---|---|
| 1 | **H1 Arch-7d** | **2.7050 ± 0.0131** | 4K state −87% |
| 2 | W1 DeltaProduct | 2.7168 | |
| 3 | B1 | 2.7193 | |
| 4 | H2 | 2.7268 | |
| 5 | R3 | 2.7814 | |
| 6 | B0 | 2.7825 | |

**R2 at 11.5M params**: H1 2.7392, B1 2.7803, B0 2.8309. The ranking is preserved.

**Other measured results**
- MoE (1 shared + 8 routed, top-2): −0.01766 BPB at −7.4% speed.
- F16C AdamW: −48% optimiser state, +5.4% speed.
- ASM-6 end to end: 1.04–1.17×.
- Gradcheck: 11 of 11.

**Recommendation in the report (model-written)**: H1 (Arch-7d hybrid), plus MoE when memory allows; W1 (DeltaProduct) for O(1)-state targets.

**Next step being prepared (12-14 to 12-16)**
- A frozen bake-off data set, pinned to BCIR 1d579eb5 and Modular-AI 6c5218f1:
  - 40 recall sets: MQAR, KV, value-swap, query-change, ordered, passkey;
  - BPE-8192 tokenizer;
  - 500M-token Wikipedia/curated 80/20 mix with per-seed orders;
  - held-out sets and a fact probe.
- Plan doc: "BCIR architecture bake-off plan" (a Claude Doc, not read here).
- Engine work on branch claude/mixer-ext-amx-bf16, latest commit 1616820d (12-16): "Read the bake-off's frozen data in the MIXER-EXT engine".
- AMX speed-ups on that branch:
  - mixer engine at 7.36M: 2,577 → 15,626 tok/s;
  - 33.7M GDN: 782 → 5,290 tok/s;
  - dense C AMX at 7.36M: 15,970 tok/s.

### d.2 The line of studies (dated)

| Date | Study / PR | Key measured result | Status / decision |
|---|---|---|---|
| 10-13 to 10-18 | Codex wedge studies (gp-global, wedge-next, wedge-integrated, wedge-query-aware, wedge-pr818) on AMD EPYC 9V74 | Rank-22 Grassmann/Plücker global wedge in a 525,696-param byte decoder (d=128, L=3). Ordered recall at T2048: 69.27% → 89.06% query-aware (95.31% BF16), against attention32 at 93.23%. **KV association at chance.** | GEOMETRIC_HEAD_REVIEW 10-19; GEO-2 rerun 10-22; GEO-3 adopted for workspace/remat |
| 10-09 to 10-29 | #810 native decoder training; #819 BF16 attention; #820 ExecutionPlan-driven training; #821 Triton/UDSI/driver-IPC qualification; #822 measured dispatch | 9.84M decoder BF16 79.5 ms/step; arena 194.0 → 166.2 MB | Merged (#821 was reported unmergeable / 255 commits behind in a 10-22 transcript; its later fate was not verified) |
| 11-04 | BCIR-50M-Study (on #822) | wide50m at 50.54M selected; weight-space Exp D 0/4 | Selected 50.5M wide |
| 11-21 | MODEL_ARCHITECTURE_ROADMAP | Six structural laws. Single-vector prefix compression hits a write-side binding wall (single-pair KV 5.34% vs attention 100%; chance 6.25%). Static local/global mixing trades language against recall. NoPE for global states. Dense projections take 70.9% of time. MLP sparsity in wide50m. Sub-1-bit only for wide layers. | Proposed MIXER-EXT ABI 6, Arch-1 to Arch-6 (DeltaNet, Hybrid-SWA, Keyed-Wedge, MLA, BLT, MoE), ARCH-GATE |
| 11-21 | TRAINING_STRATEGY_AND_OPTIMIZATION_ROADMAP | — | TRAIN-OPT-1–10, WSP-1–4, COMP-1, Precision Policy P1–P6 |
| 11-22 to 11-27 | littlebit (#832 merged 11-23); precision-arch on Xeon 6985P-C; NUMERICAL_CONTRACT (11-23) | "No universal format wins" | Numerical contracts by role (#834, 12-02) |
| 11-27 | mixer-ext-abi6; arch7d-10m (10,036,768 params, d512 L4, 1.114M WikiText-2 bytes); wsp-sim-hybrid | Arch-7d = 3:1 GDN-2 + G1-NoPE-MLA + Canon-AC + mHC; Q8-Muon 7.07 B/param. Qwen3.5-0.8B is also 3:1 GDN. Repetition attractor; L3.wdown deflation. | ABI 6 runtime commit e50dd89c (11-27) is **only on the branch / PR #833** |
| 11-28 | arch7d-upgrades; arch7d-100m-200m-longctx (102.455M, 208.741M) | NoPE entropy rises ln 2 per context doubling; GQA collapses past 2× training length; RoPE-MLA doubles the needle horizon | — |
| 12-01 | Law 7: Arch7d-400M (405.055M; 20L = 15 GDN-2 + 5 MLA) | −0.1973 CE versus GQA_Full; 128K context in 888.3 MiB; Pareto DAG −11.9 to −27.4% | Near-untrained models (see caveats) |
| 12-01/02 | FP_400M (Modular-AI #234) | AEDACI; always-FP64 on scalar x86 | — |
| 12-02 to 12-06 | 600M_OPT_ASN1_PYTORCH (#235; repo #835 merged 12-05, reverted, restored by #837 12-07) | 600M Arch7d-MoE decode 5.71× PyTorch; HAM to 3.18B in 7.8 GiB | Training was 6 steps × 128 tokens; val loss about 8.5 versus 9.01 for a uniform guess |
| 12-06/07 | 17PAPER (#839; Modular-AI #236/#237) | 28.6M-token corpus built from GPT Data and BCIR docs | v1 **retracted**; v2 audit-corrected (#840, 12-07) |
| 12-07/08 | GRAPH_PRECISION_G5 (#841 merged 12-13; Modular-AI #238) | Topology changes BF16 error 8.16×; G1–G4 Apollonian/expander growth | The 12-11 review found bugs: MXFP4 round-to-nearest-even tie, frexpf scale, posit regime; N2 Kahan comparison used double compensators; G5 result is in-sample. #841 had four open P2 findings when merged (inferred from transcript plus merge date). |
| 12-10/13 | MPA (#843; Modular-AI #239) | L1–L5; 10 domains including cyclotomic Q(ζ_n), balls, posit_quire; CRT + Farey; NTT; F4/F5; benchmarked against GMP/MPFR/FLINT | Merged |
| 12-14 | asm-training-sizing (Granite Rapids, 4-core, AMX) | C trainer AMX BF16 325M at 808 tok/s (1.58 TFLOP/s); FP32 AVX-512 203 tok/s; 17M 10,643, 60M 3,769, 98M 2,451 tok/s; AMX peak 13.0 TFLOP/s. Compute-optimal estimate: 33M per day, 87M per week today; 54M per day and 140–180M per week with tuned asm (estimate). | — |
| 12-14 | asm-layer-bench | Hand NASM AMX SwiGLU block is bit-identical but runs at 0.92× (98M) and 0.87× (325M) of C. An earlier 2.5–3× claim was a thread-pinning harness bug. | **Verdict: don't extend hand asm**; the remaining gains are in C (prepacking, fusing into the A-pack, blocking) |
| 12-14 | ASM_XEON bake-off (#845 in repo; Modular-AI #240) | See d.1 | H1 Arch-7d wins LM; G1 wedge retired |

### d.3 Winners and losers

**Won (provisionally, at tiny scale)**
- H1 Arch-7d: 3:1 Gated-DeltaNet-2 / MLA hybrid with NoPE-global MLA, Canon and mHC.
- W1 DeltaProduct for O(1) state.
- Shared + routed MoE as an add-on.
- BF16/AMX C kernels over hand assembly.
- Role-selected numerical formats over a single format.

**Lost or retired**
- G1 global Grassmann wedge head. It went from the October centrepiece to retired on 12-14.
- R1 pure GDN-2.
- R2 KDA.
- H3.
- Single-vector prefix compression for KV recall.
- Hand AMX asm.
- Llama-style baseline B0, for LM. It still leads small-scale recall.

**Unresolved**
- KV / associative recall has not been shown above chance at useful length for any recurrent or wedge design.
- The 12-11 review recommended one long associative-recall run: 10–20M Arch7d versus GQA, 8–16 keys, 3+ seeds. The frozen bake-off data (12-16) appears to be the preparation for it (inferred).

### d.4 Open PRs and branches (as of 12-16)

| Item | Status as last seen |
|---|---|
| **BCIR #833**: MIXER-EXT ABI 6 / 50M precision study | Unmerged. Reported "open" in a transcript of about 11-23. |
| **BCIR #838**: interface backend IF-3 to IF-7c, BCIR-GEN | Open, 12-12 |
| **BCIR #844**: AMX | Draft, unmerged |
| **Branch origin/claude/mixer-ext-amx-bf16** | Base 15c7287e (11-22); 17 commits ahead; carries the ABI 6 runtime, COMP-1/P1–P6, LUT4-LANES, BCIRQ8 v2 (43fce0c0, 11-24), the AMX commits (12-14), and 1616820d (12-16) |
| **Modular-AI branch claude/bakeoff-data-build** | 8631ed2 (12-16): "Add the bake-off data build and run instructions". Likely draft PR #241 (inferred). |
| **Modular-AI #228** | Reported open in the precision transcript. Current state not verified. |

### d.5 Decisions by the user (vs model)

**Decisions and steering from the user**
- Compiler first, then reverse engineering ("AI Infrastructure Race", Msg 5).
- Driver-local optimisers (Msg 38).
- Interface phase before drivers: the "owner observed…" changelog entry, INTERFACE-PHASE, 11-07/08.
- DB/Unicode/SLM treated as one system (Msg 34, which led to AIS-0).
- UART first.
- "We went too far ahead in the architecture design" leading to an ABNF interop pull-back ("AI Consciousness…", Msg 19).
- Requests that seeded studies: precision via UTC limits; Farey/totient; Apollonian growth; root-of-unity tests (12-10 transcript).
- An open-science comparison against labs such as Ai2 and LLM360 ("Compare AI Training Research", about 12-10).
- The original model was Llama-based.

**Model-originated**
- Specific architectures (Arch-1 to Arch-7d, H1/W1).
- The bake-off design.
- Verdicts such as "retire G1" and "don't extend asm".
- K_BCIR^UDSI and the virtual-memory K_BCIR.
- The structural laws.

The repo docs write these as recommendations. Whether the user formally accepted the 12-14 bake-off verdict is **not recorded** in the sources read.

---

## (e) Open questions and next steps stated in the docs

**Master roadmap §11 priority queue (current)**
1. IF-3 (IF-1 and IF-2 landed; PORT-9 landed).
2. UC-1, then the SLM slices.
3. CSUB-2.
4. Drivers in §5.6 order (UART → virtio → PCIe/NVMe).
5. The Language & Systems order is proposed and not accepted.

**ML active queue (§4.4, 12 items)**, among them:
- whole-decoder Q4;
- two-target schedules;
- TinyStories-32M qualification;
- GPU SDPA.

**Draft 0.3b (§6.2)**: its gating conditions for the freestanding driver-oriented C compiler/runtime milestone are not yet met. It is unreleased.

**Audit "recommended next milestones"**
- First driver emitting through telemetry ABI v0.
- UART D0–D3.
- virtio-console/virtio-blk D0–D3, then freezing UAPI v1.
- Measured calibration on a PMU/RAPL rig (TMSAO-3).
- Hardware-policy and HAM evidence on two physical targets.

**AI evidence gaps**
- Long-horizon associative recall above chance.
- Real training budgets: the compute-optimal estimates are 33M params per day or 87M per week on the 4-core AMX VM.
- Merging or landing the MIXER-EXT ABI 6 runtime (PR #833 / AMX branch) so studies stop "linking production ABI 6" that is not on main.
- Fixing the #841 numerics bugs.
- Running the frozen bake-off with 3+ seeds.

**Proposed but not accepted**
- AIS-1 to AIS-9.
- PTS, RFL-L0 to L5, NL0–NL8/NET-0–17, Wasm guests, federated memory, sandbox/VM.
- BENCH-1 to BENCH-4 (a benchmark programme to measure the "fraction of the cost" claim; inferred link to the stated goal).
- PTL17.

**Owner goal not yet operationalised in the docs**: the doc search found no dated experiment testing "query + optimisation + metaprogramming replaces monolithic training / coding agents". The closest items are:
- the OPENAI_BCIR_INTEGRATION_RESEARCH idea of "frontier-inference bootstrapping": student models trained from a validated experience buffer;
- the planned SLM-1 to SLM-7.

**Open asm question**: MC3. BCIR cannot emit standalone asm because no assembler exists; only the ASM1 inline edge has landed.

---

## (f) Dated timeline of BCIR itself

### Precursors (BDI, Chimera, Binary Correspondence)

| Date | Event |
|---|---|
| 2025-09-08 | AI-project consolidation chat; no BCIR mentions |
| 2025-09-20 (inferred) | Binary Correspondence breakdown |
| 2026-03-07 | Thesis PDF bundle (BC v2, GEM v7/v8, C23 driver subset, BCIR, ROP/macro-assembly) |
| 2026-04-11 (inferred) | User's thesis: AI coding agents are the new declarative layer; LLVM IR is the precedent |
| 2026-04-24 (inferred) | K_BDI |
| 2026-05-12 / 05-24 (inferred) | Axiom ↔ registry; Σ T⊗f form |

### Repo phases (git; commits per month)

| Month | Commits |
|---|---|
| Apr | 24 |
| May | 44 |
| Jun | 1,216 |
| Jul | 252 |
| Aug | 209 |
| Sep | 275 |
| Oct | 557 |
| Nov | 176 |
| Dec (to 12-14/16) | 65 |

| Date | PRs | Phase |
|---|---|---|
| 2026-04-23 | #2–#12 | One-day C++ skeleton (Codex); later retired |
| 2026-05-26/27 | #13–#31 | LLVM-first seed (.ll modules); retired |
| 05-28 to 06-06 | #32–#152 | training/llvm corpus; #32 is the first Claude Code PR |
| **06-07/08** | #153–#161 | **BCIR Stack pivot**: K_BCIR oracle, MLIR law, LangRef/PARITY, bcir-opt, frozen StreamPack ABI, C runtime, per-target codegen. The C++ ir/ skeleton was removed 06-07. |
| 06-12 to 06-16 | #163–#211 | R1–R12 on both rails; Phases 12–26 (learning, e-graph, fixpoint, two-truth, operad); first measured wins |
| 06-16/17 | #212–#253 | BCIR versus Clang (parity on dense, 6–14× on intent); C++ MLIR optimiser port; LLVM 22; R17/R18 |
| 06-18 | #254–#262 | ARM first-class; hardware channels; generated STATUS |
| 06-18 to 06-25 | #263–#510 | cfront C-compiler arc; R19–R21 |
| 06-25 to 06-30 | #511–#604 | ML roadmap; red-team RT1–RT7; vision audit G1–G8; telemetry T1–T4; SYCL; M1–M3/E1–E7; ASM1–ASM3b; #592 no-general-backend verdict; driver roadmap #594 |
| July | #605–#683 | OpenAI integration research; docs reset; MC1–MC15 audit; license change; hosted model lab; HAM baseline; Python/native boundary (07-19); BCAB v1 (07-22); audit snapshot 07-22 |
| Late Jul to Aug | #689–#748 | J5/J6 JER; ECN series #702–#730; GEM+/TMSAO #740 (08-10); security #746–#749 |
| September | #749–#796 | Analysis report; "lucid-euler" series |
| October | #797–#822 | Native decoder training; GEM+ ASN.1 perf; wedge/geometric-head studies; BF16; ExecutionPlan training; UDSI plan (10-20); measured dispatch (10-29) |
| November | #823–#832 | UART driver start (11-07); CI-ONCE; INTERFACE-PHASE; AIS-0 (11-08); FOUNDATION-SIZING; native ports and C-subset audits (11-09 to 11-30); architecture and training roadmaps (11-21); littlebit (11-23); EM1–EM6 (11-28) |
| December | #834–#845 | Numerical contracts (12-02); CSUB-7/8, IF-1, IF-2, PORT-9 (12-01 to 12-05); 600M study (merged, reverted, restored 12-05 to 12-07); 17-papers plus audit correction (12-07); Language & Systems roadmap (12-11, merged 12-13); G5 (12-13); MPA (12-13); Xeon asm kernels (12-14, HEAD) |
| 12-16 | branches only | Bake-off data build; MIXER-EXT engine reads frozen data |

**Versions**
- Package 0.2.0 throughout: README, LANGREF v0.2.0, MASTER_ROADMAP 0.2.0.
- **0.3b is a draft, unreleased candidate milestone** (MASTER_ROADMAP §6.2).
- No release tags were inspected (gap).

---

## Summary by field

**BCIR / K_BCIR**
1. Current state: 0.2.0, HEAD 1d579eb5 (12-14). 12-axis min-plus planner, legality-first, measured costs. Variants are proposed.
2. Key claims and mechanisms: see (a) and (c).
3. User decisions: see c.2 and d.5.
4. Open questions: see (e).
5. What superseded what:
   - K_BDI → K_BCIR (06-07);
   - C++ skeleton and LLVM seed → BCIR Stack (06-07);
   - sum form → constrained series-parallel makespan form (normative in LANGREF);
   - 13 axes → kept at 12 (Nov);
   - general native backend → rejected (#592).
6. Sources: listed under each section.

**AI architecture line**
1. Current state: 12-14 bake-off; H1 Arch-7d leads LM.
2. Key claims and mechanisms: see (d).
3. User decisions: see d.5.
4. Open questions: see (e).
5. What superseded what:
   - wedge head (Oct) → Arch-7d (11-27) → bake-off H1 (12-14);
   - TinyStories-32M Llama → Arch-7d (in studies, not in README);
   - hand asm → C AMX (12-14);
   - 17-paper v1 → v2 (12-07).
6. Sources: listed under each section.

---

## Could not read / gaps

- The repo checkout is docs only. Not read: training/ (SLM_ROADMAP, UNICODE_ROADMAP, DATABASE_ROADMAP), the bcir/ Python sources (including kbcir/cost.py), mlir/, runtime/ C, and tests. Cost-axis names come from LANGREF and from transcript quotes of cost.py.
- GitHub PR pages were not queried (no network writes and no gh calls). "Open" status for #833, #838, #844 and Modular-AI #228 comes from git branch state and transcripts dated about 11-23 to 12-12, so it may be stale.
- The "BCIR architecture bake-off plan" Claude Doc was not read; Docs tools are prohibited.
- The tar/1.6 GB training logs mentioned in "Analyze BCIR Repository", Msg 9, were not available.
- Conversation dates are inferred from ID prefixes.
- The user's exact stated-goal wording ("monolithic model training… fraction of the cost") was not found in any repo doc or transcript searched. It comes from your messages in this project (Dec 11 and 16, 2026).
- Release tags and CHANGELOG version history beyond 0.2.0 were not inspected.
- What became of #821 after the "unmergeable" note was not verified.

## Looks out of date or conflicting

- **12 versus 13 cost axes**: the user spoke of a "13 dimension cost vector". Code and docs have 12. The newest docs (AIS-0, LANGREF) say 12, with no new axes.
- **Next model**: README names "BCIR-TinyStories-32M" (Llama-style) as the next qualification model. The newer studies (11-27 to 12-14) favour Arch-7d (H1), and the README has not been updated.
- **MIXER-EXT ABI 6**: several study folders describe linking the "production ABI 6", but the runtime (e50dd89c) exists only on claude/mixer-ext-amx-bf16 and in PR #833, not on main. STATUS.md lists no bcir_mixer_ext.c.
- **Large-model claims** (400M, 600M, 1B, 3.18B HAM): these rest on near-untrained models (6 steps × 128 tokens) or on memory modelling. They are architectural and profiling results, not quality results. The 17-paper v1 was retracted.
- **Cross-study speeds are not comparable**. Hosts differ:
  - EPYC 9V74 (Oct);
  - Xeon 6985P-C (Nov);
  - 2-core Haswell-EP (12-14 bake-off);
  - 4-core Granite Rapids AMX (12-14 sizing / AMX branch).
- **Hand asm**: the AVX2 Haswell asm gives 1.04–1.17× end to end, but AMX hand asm is 0.87–0.92× of C. An earlier 2.5–3× claim was a harness bug.
- **Wedge head**: October docs present it as a recall win (89–95% ordered recall). The 12-14 bake-off retires G1 (recall 0.223). KV association was at chance throughout.
- **#835**: merged, reverted (6d8a944c) and restored (#837) all between 12-05 and 12-07. The report is present on main.
- **REPO_CURRENT_STATE_AUDIT header** is dated 2026-07-22, though its changelog runs into December. Its limitation list may lag the newest work.
- **STATUS.md** notes earlier count drift (580/615/631). Use the generated 12-14 figures.
- **K_BCIR^UDSI** is described in two places (the 12-11 roadmap and PR #838 §11.7). Both say "proposed mapping", so they agree, but it is not normative.
