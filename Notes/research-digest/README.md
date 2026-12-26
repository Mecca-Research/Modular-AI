# Research digest: index

> Published 2026-12-25 as written on 2026-12-16. It was written for the repository owner, so "you" means them. Statuses (open PRs, branches, figures) are as of BCIR 1d579eb5 (2026-12-14) and Modular-AI 6c5218f (2026-12-15) and have moved since. `gpt-data-index.md` and `gpt-data-files.csv` are in `Notes/gpt-data-index/`; the "earlier notes in project files under modular-ai/" are now published under `BCIR Model Training/` (the Xeon AMX sizing folder, the bake-off results, plans and reviews).

Built 2026-12-16 from your GPT Data archive, your repos and your older claude.ai project, scoped and weighted by your message of 2026-12-16. Later sessions should start here, then open the realm file they need.

**How to read it.** Every line is a summary of a source, with the source named. "User" means your own words in a transcript; "model" means text a ChatGPT, Codex or Claude model proposed. Anything marked *(inferred)* is the digest's own reading, not a source statement. Dates marked "ID-date" or "conv-start" are decoded from the ChatGPT conversation ID (the first 8 hex digits are a Unix timestamp), so they are a conversation's start date. Capture dates in gpt-data-files.csv are archive dates (Sept to Dec 2026), not when a chat happened. Repo facts are as of BCIR HEAD 1d579eb5 (2026-12-14) and Modular-AI 6c5218f (2026-12-15). Treat any status (open PR, branch, measured figure) as true on those dates and check it again before acting.

## Files

| File | Realm | Weight |
|---|---|---|
| [1-computer-science-ai.md](1-computer-science-ai.md) | BCIR now, K_BCIR, the AI architecture and training studies | Core |
| [1b-bcir-precursors.md](1b-bcir-precursors.md) | Binary Mathematics (part of BCIR), BDI and Chimera (precursors), earlier AI lineage, dated timeline | Core (reference) |
| [2-biology.md](2-biology.md) | StemCellSimulator, indole scaffolds, bioactive nutrients, integrative neural enhancement | Core |
| [3-physics-utc.md](3-physics-utc.md) | UTC state-space primitives and feedback loops (current), Axiom Mathematics, CMF, CUTCMF (superseded) | Core |
| [4-secondary-chips-materials.md](4-secondary-chips-materials.md) | Dragon Egg chip line and its successor, materials for next-generation hardware | Secondary |
| [5-side-work.md](5-side-work.md) | Geopolitics and war trends, infrastructure proposals, history, fiction | Side |

Left out on purpose: personal and everyday chats (section 11 of gpt-data-index.md and similar), and any personal or health material inside research chats.

## The three core realms at a glance

### 1. Computer Science / AI: BCIR
- **BCIR now:** a legality-first compiler and runtime, package 0.2.0. Plans are first filtered by the laws R1–R25, then the K_BCIR optimiser picks the cheapest legal plan over a 12-axis cost vector with measured cost tables. It runs on four rails (Python oracle, MLIR law rail, C23 runtime, C++ seam). Serialization (ASN.1/ECN, JSON) and the C23 subset compiler are mature; drivers, kernel, the AI-system plan, the Unicode/SLM databases and the Language & Systems roadmap (12-11) are still roadmap. The docs name their own top risk: "intelligence ahead of substrate".
- **K_BCIR lineage:** K_BDI(G) = min(E_gate × T_cycle) (user, about 2026-04-24) → your Σ T_i ⊗ f_i form (about 05-24) → renamed K_BCIR at the "BCIR Stack pivot" (2026-06-07) → today's constrained series-parallel makespan form with a temperature (Gibbs free energy over plans), MDL retuning and the "Axiom of Memory Modules" fixpoint. K_BCIR^UDSI (12-11) and a virtual-memory variant are proposals only. Your "13-dimension cost vector" question was settled as "keep 12".
- **Architecture line:** October Grassmann wedge head (ordered-recall gains, key/value recall at chance) → Arch-7d (11-27) → the 12-14 bake-off, where H1 Arch-7d (3:1 Gated DeltaNet / MLA hybrid) won language modelling at 4.8M and 11.5M params and the wedge head was retired. Hand AMX assembly runs at 0.87–0.92× of C, so C stays the path on AMX. The 400M–1B results come from models trained only a few steps, so they are profiling results, not quality results.
- **Binary Mathematics** (the book *Binary Mathematics and Intelligent Systems*, 2025): Machine Epistemology, mathematics as a hierarchy of DSLs over a binary substrate, truth as a verifiable executable outcome. It carries into BCIR as the Binary Correspondence (meaning → binary → hardware) and the Kolmogorov cost theme behind K_BDI / K_BCIR.
- **Precursors:** BDI conceived 2025-04-02 and Chimera named in the same chat; the book renamed from Axiom Mathematics on 2025-04-22; BDI repo C23 work to 2025-10-30; Binary Correspondence write-up 2025-09-20; your own statement (2026-05-12) that the BDI and graph runtime "evolved into" Binary Correspondence v2, GEM, registry-oriented programming, macro-assembly and BCIR. Chimera is dormant by name in 2026.

### 2. Biology
- **StemCellSimulator** (public repo; latest merge 2026-12-05): a tested browser simulator built from your 2024 paper *Modeling Multi-Order Chemical Reactions and Integrated Cellular Pathways*, with four orders of complexity and calibration on real microscopy. Its reactions already carry order 1–4 tags, and the network registry is the place where multi-order reaction modelling plugs in. The UTC AI Biology Blueprint (merged 12-05) is "proposed architecture, not yet implemented".
- **Indole ring research:** the late-2026 DMT chemistry chat pivots from the molecule to the indole scaffold and the tryptophan network, aiming to separate plasticity from hallucinogenic effects, with a planned "UTC-Indole Virtual Laboratory" (evidence ladder 0–5, animal-welfare gate, retrodiction first). Summarised at the level of structure–activity concepts only.
- **Bioactive nutrients and integrative neural enhancement:** the 2024 AI Mecca coenzyme-form work is superseded by a 2026 evidence-tiered nutrient registry and the INE-BR model (seven-subsystem state vector, work packages INE-01 to INE-08). Note that the newest source for both sits inside "Drone and 6th Generation Warfare Analysis.md".

### 3. Physics through UTC
- **Current:** UTC as a recursive closure engine: primitives P0–P5 (possibility boundary, constraint/budget, distinction, transition/phase, persistence/attractor, recursive composition), operators, and feedback closures F0–F7 with the Collapse–Stabilization–Composition loop. The newest layer is your Energy Transfer Channel thesis (stable structures as "channel traps"). Messages 65–84 (Oct to 13 Dec 2026) map ten recent papers onto it and end with an eight-experiment programme on the Presto microwave platform.
- **Lineage:** 2024 twelve-stage UTC and CUTCMF (a tensor sum over 26+ stage components) → Axiom Mathematics (early 2025, the evolution of CMF: nine module axioms, MOPC, UDA, MERC, liked/unliked pairs) → P0–P12 manuscript era (Mar to Jun 2026) → P0–P5 rework (from Msg 36 of "Unifying Theory of Complexity.md", Jul to Oct 2026).
- **Link to BCIR:** K_BDI / K_BCIR has exactly the CMF form Σ T_i ⊗ f_i, and the UTC manuscript chat makes K_BDI the implementation-cost part of the UTC complexity profile. Treat UTC's physics claims as your hypotheses; the models in these chats said the same.

## What superseded what

| Earlier | Superseded by | When | Who said so |
|---|---|---|---|
| CUTCMF (2024 tensor sum over UTC stages) | State-space primitives and feedback-loop mechanisms | De facto Mar–Jun 2026; declared by you Dec 16, 2026 | You |
| CMF (Complexity Modular Formula, M = Σ T_i ⊗ f_i) | Axiom Mathematics (its evolution); the formula lives on in K_BCIR | Early 2025 | You |
| Axiom Mathematics as the book's frame | *Binary Mathematics and Intelligent Systems* | 2025-04-22 | You ("doesn't fit anymore") |
| UTC primitives P0–P12 | P0–P5 + operators + F0–F7 | Msg 36 of the Jul–Oct 2026 UTC chat | Model proposed; used by both after *(acceptance inferred)* |
| BDI, graph runtime, Chimera | Binary Correspondence v2, GEM, ROP, macro-assembly, BCIR | 2025-09 to 2026-05 | You (2026-05-12) |
| Curry–Howard as the bridge | Binary Correspondence | 2025 | You |
| K_BDI | K_BCIR | 2026-06-07 | Repo history |
| Wedge / geometric attention head | Arch-7d hybrid (H1) | 2026-12-14 bake-off | Model verdict in the report; your acceptance not recorded |
| Hand AMX assembly | C AMX kernels (prepacking, blocking) | 2026-12-14 | Measured |
| Dragon Egg memristor core (Dec 2025) | Digital BPGC-28 inference chip, memristors as optional storage | Jul 2026 | You ("cutting out the exotic memristors"); successor link *(inferred)* |
| 2024 nutrient list and INE definition | 2026 evidence-tiered registry and INE-BR | 2026 | Sources |

## Sources read

- **GPT Data** in Mecca-Research/Modular-AI at 6c5218f: now 227 transcripts. Since the Dec 11 index, 12 new chats arrived on 2026-12-13 (AI Consciousness and BCIR Architecture Blueprint, AI Infrastructure Race, AI Infrastructure Failures, Analyze BCIR Repository, COVID immunity analysis, Climate Food Security Report, Compare AI Training Research, DMT Chemistry Research Analysis, Drone and 6th Generation Warfare Analysis, Floating Point Precision Limits, Iran War Analysis, Sports Fandom Theory), plus UTC messages 65–84 (folder UTC-2026-12) and source lists in archive-2026-12/. gpt-data-index.md does not list these yet.
- **2024 topic files** at the top of Modular-AI (UTC + CUTCMF, Modular Formulas, Bio-Chemistry, Hardware, Materials Science, AILOS 1.0 and others), committed 2024-06-30 to 07-02.
- **BCIR repo** docs (README, STATUS, roadmaps, research reports, DEVELOPMENT_HISTORY) and git history; Modular-AI "BCIR Model Training" study folders; earlier notes in project files under modular-ai/.
- **Other public repos:** StemCellSimulator, The-Binary-Decomposition-Interface, Elemental-Field-Lab (a fluid simulator, not materials science).
- **claude.ai project "Binary Mathematics and BDI":** chapters 1–9 of the book (PDFs uploaded 2025-06-25).

## Could not read

- The claude.ai projects "BCIR" and "The Mathematical Machine" show no files, chats or sessions from here, and "Binary Mathematics and BDI" shows no chats; only its uploaded files could be read. Its codebase PDFs (Chimera, BDIOS, HAM, Semantic Swap, BDI mnemonics) were listed but not read, and chapter 10 of the book was not among the files. Chapters 8 and 9 hold only reference lists.
- The BCIR checkout was docs only: code, the training/ roadmaps and GitHub PR pages were not read, so open-PR states (#833, #838, #844) come from branches and transcripts up to Dec 12–16.
- Not in any repo: the 187-page UTC manuscript PDF, the 67-entry closure registry workbook, the GAADMSF chip spec PDFs and RTL, and the attached research papers. UTC equations from Dec 13 are images, so prose and the labelled editorial readings were used.
- The largest transcripts (BDI-Kernel-Progress, CUTCMF, Unifying Theory of Complexity, Sci-Fi-Dystopia) were sampled, not read in full.

## Looks out of date or conflicting

- **Primitive Calculus skill:** it still uses the P0–P12 numbering and F0a/F0b labels from the May 2026 manuscript era. Its core idea (primitive update index n, emergent time) still holds, but its P5–P12 and F labels predate the P0–P5 rework.
- **"Dragon's Egg":** no source uses that spelling. The chip is "Dragon Egg" / "DragonEgg", and its only full source is a transcript misleadingly titled "Account data access issues.md" (Dec 2025 to Jan 2026).
- **BCIR README** still names a Llama-style "BCIR-TinyStories-32M" as the next model, while the newer studies favour Arch-7d.
- **MIXER-EXT ABI 6** runtime, cited by several studies as "production", exists only on branch claude/mixer-ext-amx-bf16 and in unmerged PR #833, not on main.
- **K_BDI vs K_BCIR:** 2026 transcripts before June say K_BDI; the repo and you now say K_BCIR. Same object.
- **HAM** has three expansions across sources (Hierarchical Access Memory, Hierarchical Adaptive Memory, Hardware Abstraction Model).
- **UTC origin date:** the GPT Data index says 2023; that material is a fiction seed, and you said in Jan 2025 that you came up with UTC about nine months earlier (about Apr 2024).
- **BDI repo date:** the shallow clone's tip is 2025-10-30; the GitHub listing shows an update on 2026-02-13.
- **Misfiled topics:** "Red-War-Cloud-Summary.md" is fiction; "Canada-51st-State-Debate.md" is mostly Axiom Mathematics; the newest nutrient and INE-BR material sits in the drone warfare chat.
- **gpt-data-index.md** (Dec 11) predates the 12 new chats and still says 210 transcripts.
