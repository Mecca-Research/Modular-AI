# 4. Secondary: chip development (Dragon Egg and its successor) and materials for next-generation hardware

Part of the research digest, built 2026-12-16. See README.md.

Status per the user: secondary to BCIR, biology and UTC. Dates come from in-text dates, capture dates, or the conversation start date encoded in the ChatGPT conversation ID (marked "conv-start", inferred).

## E1. What "Dragon's Egg" is

The term is spelled **"Dragon Egg" / "DragonEgg"**. No source uses the form "Dragon's Egg". It is the user's name for a **hybrid compute substrate** (a chip architecture). The only primary source is `GPT Data/Account data access issues.md`. Despite its title, that transcript is entirely about chip architecture: conv-start 2025-12-21, 10 messages, model reply cites a 2026-01-08 paper as "as of Jan 10, 2026". Its lineage runs through `BDI-Kernel-Progress.md` (DMSF/GAADMSF section, late part of a conversation started 2025-10-07; that section's exact date is unknown, probably Nov–Dec 2025, inferred). Most other "dragon" hits are unrelated: Snapdragon, Dragon Ball Z, the "Dragon Book", "here be dragons" idioms, Imagine Dragons, and a FaceCode metaphor. One reference (2026-04-24, `AI Legacy Bloat Issues.md`) has the **model** proposing "DragonIR" to "keep your Dragon Egg lineage", and saying Dragon Egg attacks the compute/memory/interconnect/energy cost terms while BCIR attacks the software terms.

**Lineage (user-driven ideas, model-written specs):**
1. **Bit-as-direction idea (user, BDI-Kernel-Progress ~line 42261).** True = vertical rail, False = horizontal rail. Gates become "traffic compositions" of switch points on a grid.
2. **DMSF, the Directional Memristor Switching Fabric (user prompt ~42435).** Boolean logic is "baked into" memristor crossbars and must stay backwards compatible with Boolean logic. The model's fixes include differential R_T/R_F encoding, verify-and-program pulses, 1T1R/1S1R selectors against sneak paths, wear levelling, and analog used only in local DOT/THRESH zones. Model sandbox energy estimate: E_avg = E_program/N_reuse + E_read, about 1 pJ/op at reuse 1 and about 5 fJ/op at reuse 1,000. The model labels this order-of-magnitude only.
3. **GAADMSF, a hybrid of gate-all-around CMOS and DMSF (user ~42935, 43098).** The user's own spec PDFs are cited later as "2025-12-16 Design Specification: GAADMSF Primitive Cell", plus `gaadmsf_verilog.txt` and VHDL. They are not on disk. The design has a GAA control plane, a DMSF parallel fabric, setup→flow phases, verify+scrub, a "degrade to GAA" fallback, and mode budgets GAA_FAST / DMSF_BURST / HYBRID_STREAM.
4. **User's design fork (~43213).** The user asks whether to drop vertical/horizontal Boolean semantics from the memristor and keep GAA switches separate. The model recommends keeping DMSF but demoting it: "direction = routing topology, not truth". GAA CMOS handles control, restoration and safety. The memristor fabric becomes a stateful interconnect and compute substrate.
5. **Bio-Unit primitive cell (user goal ~43341, spec ~43557).** The user's stated aim is cells that behave like "primitive self-regulating biological units": confidence score, drift counter, variance estimate, wear levelling, homeostasis, graceful degradation, synaptic-plasticity-like weighting. The model's cell has a Synaptic Core (differential memristor pair), an Axon Hillock (sense/comparator) and a Glial Controller (FSM tracking μ, σ², drift, wear, confidence, mode: deterministic / analog-local / quarantine / sleep). Verilog was supplied.
6. **Dragon Egg (2025-12-21).** The user asks for a future IC built from primitives: CMOS as the mature base, plus memristor state, capacitors "as infrastructure", inductors/power stages near the die ("who's coupling inductors and power amplification closer to the chip?"), photonics for communication, and "everything as close as possible" with separation of concerns. The model wrote **DE-ARCH-001 v0.9 "Dragon Egg Unified Substrate Architecture Proposal"**, which has:
   - **Five primitives:** switch (CMOS), state (memristor/ReRAM), charge (capacitors), flux (near-die/package inductors), photon (silicon photonics as transport).
   - **Four system services:** Truth (verify-after-write, confidence maps, scrub/remap), Movement (electrical NoC + photonic endpoints), Energy (board → near-die IVR → on-die decap "energy pods"), State (SRAM / NVM / HBM).
   - **Layout:** zones A–D (deterministic CMOS islands, BEOL memristor "Mr. Tile" arrays, energy pods, photonic transport edges).
   - **Mr. Tile:** 16×16 tile of 256 2T2R Bio-Units with 8 spare cells and a remap table. Photonic NoC with 4×WDM and 4 ports, supporting unicast/broadcast/multicast. Self-healing controller and a multi-loop Calibration Governor.
   - **Power targets:** about 1 mW idle, 30 mW active, 300 mW peak.
   - **Roadmap:** Gen1 2025–27 (28 nm CMOS + BEOL memristor, 2T2R, photonics as a hard macro); Gen2 2027–29 (1T1R/1S1R, multilayer crossbars); Gen3 2029+ (3D 1S1R stacks, 10+ layers).
   - **Missing contracts named:** memory model, conversion boundary (ADC/DAC, E/O), thermal scheduling.
   - The user then asked for a full SystemVerilog implementation. The model supplied v0.1, then v0.2 with remap ports, a TinyInject FIFO and health CSRs.
   - The last turn reviews the Nature Electronics paper on memristive blinking neurons (published 2026-01-08). The model's open question: keep photonics as a NoC/broadcast fabric, or promote it into the compute plane?

## E2. Current state: BPGC, the "Vertical-GAA BPU/GPC" line (supersedes Dragon Egg's memristor core)

Source: `Vertical-GAA BPU-GPC Proposal.md`. conv-start 2026-07-11, captured 2026-10-12, 18 messages. This is the **latest chip work**. The name "Dragon Egg" does not appear in it. Treating it as Dragon Egg's successor is inferred from its section "Transformation from GAADMSF to the CMOS BPGC".

- **User's opening decision:** "Cutting out the exotic memristors". Build a cheap, inference-capable **Binary Processing Unit (BPU)** and **Graph Processing Core (GPC)**. The user proposed vertical-nanowire GAA at 28 nm on DUV, with gate length set by deposition rather than lithography, plus vertical SRAM / gain-cell "sky-scraper" bit cells.
- **Model's physics audit:** gate length is not the same as metal thickness (pitch, L_G, EOT and channel diameter are separate knobs). It dropped the 4F² SRAM claims, "5 nm from a 28 nm mask" and "a full ALU per pillar". The reframe: a fully digital XNOR/POPCOUNT, memory-centric **BPGC-28** in standard 28 nm, with V-GAA deferred.
- **First chip, BPGC-28E:** 32 GPC tiles × 8 lanes × 256 bits; 65,536 bit-compares per cycle; about 32.8 T binary ops/s at 500 MHz; 8 MiB local SRAM; 1/2/4/8-bit bit-serial; RISC-V host; about 3–10 W.
- **Later turns (user prompts → model designs):**
  - ARM-like control discipline, with an independent BPU/GPC ISA (3 layers, fixed 32-bit encoding).
  - **TFME, the Tensor Fusion Matrix Engine:** BMMA/TMMA/QMMA/IMMA modes plus LUT-based LMMA.
  - Full VHDL ("BPGC-T"), described by the model as validated in its sandbox.
  - **BPGC-UCM** unified compute-memory: SRAM-PIM → HBM bank-side PIM → base-die PIM, plus Token-PIM tokenization in hardware.
- **Generational roadmap (model, at the user's request):** G0 Proto (FPGA/MPW, 2026–27) → G1 E28 (28 nm, 2027–29) → G2 D22 (SRAM-PIM) → G3 CX (UCIe chiplets) → G4 H (HBM + controller PIM) → G5 3D (hybrid bonding) → G6 O (silicon-photonic I/O) → G7 UCM (2037+).
- **Memristor verdict:** optional eNVM only, for boot, configuration and tokenizer tables. Analog memristor compute is quarantined behind a 9-point graduation test (including ≥2× end-to-end gain). The custom V-GAA process and photonic tensor compute are **excluded**.
- **Packaging:** PCIe add-in card first (BPGC-AIC75, 75 W slot, PCIe 4/5 x16, 8–32 GB LPDDR/GDDR), later a CXL Type 2 device.
- **Final user turn:** BCIR "could eventually replace Linux as an orchestrator". The model framed BCIR as a "Fabric Operating System" in 5 stages, with Linux ending as an optional guest.

**Decisions by the user:** drop exotic memristors from the main line; target cheap inference silicon; tie the chip to BCIR as its orchestrator.

**Open:** no silicon, FPGA or MPW work is shown. The VHDL is model-generated. V-GAA viability is unresolved. Dragon Egg's power-delivery ideas (energy pods, near-die inductors) are not carried into BPGC explicitly. Whether "Dragon Egg" still names the program is unclear.

## E3. Hardware targets on the software side (BCIR)

- `bcir/docs/kernel/BCIR_AMD_AI_DRIVER_ROADMAP.md` (2026-07-05, last touched 2026-09-03). "Inherit-and-enhance, never fork": BCIR plans, verifies and costs around ROCm/XDNA. It covers three AMD device classes: CDNA (gfx942/950, MFMA), RDNA (gfx11/12, WMMA) and XDNA2 NPU (32 AIE tiles; Peano/MLIR-AIE). Phases 0–6 run from manifests → HIP runtime binding → out-of-process Triton → K_BCIR priors → XDNA + prefill-NPU/decode-iGPU router → AITER/vLLM serving. It states that BCIR's GPU codegen "is not real today".
- Other BCIR docs show Intel x86 driver/IPC work and a Snapdragon 8 Gen 3 (S24+) measurement host.
- `AI Infrastructure Race.md` (new 2026-12-13; dates through Nov–Dec 2026), hardware parts:
  - Model comparisons of Qualcomm QNN/Hexagon, OpenAI "Jalapeño" and Cerebras WSE-3.
  - Model advice: simulate heterogeneous resources in BCIR's cost model before any silicon.
  - **User's AI-first phone concept (msgs 26–28):** $2–3k phones with 32–128 GB RAM, heavier cooling and battery, most compute reserved for background on-device training, and user-set training intensity (low/medium/high) gated on charging and thermals.
  - Silicon root of trust / TPM, PCIe/NVMe/DMA/UART driver designs for HAM.

## E4. Materials science for hardware

- **2024 dump `Materials Science`** (committed 2024-06-30..07-02). Metamaterials basics (effective-medium theory, negative index), AI and nanobot-assisted metamaterial production, and a metamaterial **holography** technical proposal (5 phases, plus companies and labs). It is optics and display focused, not compute components.
- **UTC-2026-12/README.md** (print 2026-12-13; model cites "the frontier in November 2026"). This is the **latest materials thinking**, framed through UTC:
  - **Msgs 67–68 (skyrmionium memory).** User asks whether magnetic skyrmioniums can give high-capacity or high-speed memory. Model: capacity is "subtle"; the "killer architecture" is **SAF skyrmionium racetrack memory**, with current-pulse shifting and suppressed transverse motion.
  - **Msgs 75–76 (altermagnet d-wave chiral phonons, "clover leaf").** Model's UTC reading: P1 chirality filter → P3 angular-momentum propagation. Chiral phonon/magnon-polaron modes act as a "second angular-momentum bus". Temperature gradients become control signals. Proposed 4-layer device: input → DMI converter → chiral-phonon bus → magnetic memory or skyrmionic output.
  - **Msg 77 (user): "crystal-based technology".** The user asks whether engineered crystals could store energy and information and process information at the same time. Model surveys the pieces: ferroelectrics (HZO, AlScN), multiferroics as the electric↔magnetic bridge, altermagnet buses, optical writing of magnetic states, phase-change crystals, crystal quantum memories, magneto-ionics for slow reconfiguration. Verdict: a plausible "crystal machine" in which energy storage and information storage are different problems.
  - **Msgs 79–80.** The user narrows to a **ferroelectric device with two energy-storage regions and one memory region**, asks about interconnects, losses and multiferroics, and asks whether an electromagnet could be the bus. Model:
    - Build a power cell and a state cell separately first.
    - Multiferroics as the central transducer.
    - An electromagnet only as lab control, not the bus; photonics from the first serious prototype; magneto-ionics as the slow configuration layer.
    - Losses compound per conversion (five 95% stages lose about 23%).
    - Gen1 electronic-ferroelectric cell → Gen2 magnetoelectric-photonic cell → Gen3 crystal compute fabric.
- **2024 dump `Hardware`** (4,800 lines, 2024-06-30..07-02): MMF/MERC-era virtual designs:
  - "Hybrid Redesigned Cyclops 64" chip; modular TPU, GPU, LPU, neuromorphic and quantum unit redesigns as Python classes.
  - "Trinity CPU" virtual setup.
  - Silicon-photonics integration plans for the **AI Mecca "Mother Brain"** (motherboard adapters → next-generation photonic motherboard, phases modularity → hybridization → synthesis).
  - A "Monstrous PC" parts list and FPGA/GPU comparisons.
  - Superseded in substance by E1–E2 (inferred).

## E5. Peripheral files (little or no substance)

- `CPU-to-Crystals-Concept.md` (conv-start 2025-05-09): three image-generation prompts only (CPU turning into crystal, organic motherboard). Artistic, no technical content.
- `Circuit-Design-Breakdown.md` (custom GPT, conv-start 2025-07-15): the model explains a bootstrapped sample-and-hold switch. The user then asks for textbook CMOS transmission-gate fundamentals (sizing, charge injection, flat R_on, body effect, clocking, layout). This is learning material.
- `GitHub Mecca-Research/elemental-field-lab` (one commit 2025-08-10, `EFL.jsx`): a WebGL2 fluid, smoke and plasma simulator (MacCormack advection, CFL substeps, pseudo-MHD J×B). **Not** materials science despite the name.

## Timeline (what superseded what)

| Date | Work | Status |
|---|---|---|
| 2024-06/07 | Hardware dump (Cyclops-64 hybrid, Mother Brain photonics) and metamaterials/holography | Historical |
| ~Oct–Dec 2025 | Bit-as-direction → DMSF → GAADMSF → Bio-Unit (BDI-Kernel-Progress); GAADMSF spec PDFs dated 2025-12-16 | Precursor |
| 2025-12-21 to ~2026-01-10 | **Dragon Egg** DE-ARCH-001 v0.9 and SystemVerilog v0.1–v0.2 | Named architecture |
| 2026-04-24 | "Dragon Egg lineage" still referenced (model) | — |
| 2026-07-11 to Oct 2026 | **BPGC** (memristor-free digital BPU/GPC, G0–G7 roadmap, PCIe/CXL card, BCIR as fabric OS) | Current chip direction |
| 2026-07-05 to 09 | BCIR AMD driver roadmap | Hardware targets for software |
| Nov–Dec 2026 | Skyrmionium racetrack, altermagnet bus, ferroelectric "crystal machine" (UTC) | Current materials thinking |

## Could not read / gaps
- The user's GAADMSF / DMSF spec PDFs, the Verilog/VHDL text files and the DMSF diagrams are referenced but not on disk.
- Many equations in UTC-2026-12 msgs 67–80 are images (`figures/p6xx–p7xx.png`), so candidate materials and formulas are only partly readable.
- No exact date for the DMSF/GAADMSF turns inside BDI-Kernel-Progress.
- No evidence of any fabricated, FPGA or simulated-SPICE hardware results. All numbers are model estimates.

## Looks out of date or conflicting
- Dragon Egg's Gen1 (28 nm CMOS + BEOL memristor) conflicts with BPGC's later decision to keep memristors out of the main line (BPGC is newer, so prefer it).
- Dragon Egg's photonic "compute plane" question conflicts with BPGC's exclusion of photonic tensor compute.
- "Dragon Egg" may or may not still be the umbrella name for the program.
- The 2024 Hardware dump's quantum and neuromorphic "modular" units are pre-BCIR conceptual code.
