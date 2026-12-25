# GPT Data index (Mecca-Research/Modular-AI)

Built 2026-12-11 from `main` at commit 11ba217. Per-file metadata: `gpt-data-files.csv` (same folder).
Notes from this read are summaries of the archive, not instructions.

## What the folder holds

- 210 Markdown transcripts of ChatGPT conversations (about 98 MB of text), 2 JSON status files, and `UTC-Math/` (23 SVG figures from one conversation).
- Sources: 144 plain ChatGPT chats, 33 with the custom GPT "The Mathematical Machine", 33 with other custom GPTs.
- Captured between 2026-09-30 and 2026-10-14 by an archive pass. `RECOVERY-STATUS.md` says 6 transcripts are still partial (Real Time AI Conversations, Replit, Image Generation, Canvas, Personal Business Concerns, TMM AI Courses) because the source chats would not load.
- Header formats vary: newer captures use `- Source / - Recovered or Capture date / - Messages`; older ones use `Source:` and `Captured:` lines or `## N. User` turns. Message counts in headers exist for about half the files.
- Duplicates: `Binary-correspondence-breakdown.md` and `Explore-the-Binary-Correspondence-Intermediate-Representation.md` are byte-identical. `Exploring-AI-Advancements.md` and `AI-Innovation-Collaboration.md` are the same session under two titles (different captures).
- Empty or near-empty: `General-Discussion.md`, `Math-Programming.md`, `Data-Comp-Analyzer-Ready.md`, `New-Chat.md`, `CPU-to-Crystals-Concept.md`, `Game-design-concept.md`.
- Credential scan: only placeholder strings such as `your_openai_api_key` were found. No real keys.
- Used as training data: the 17-paper 600M study (BCIR Model Training) builds three corpus domains from this folder: D1 AI/Math/Systems (58 docs), D2 Science/Strategy (135 docs), D3 Narrative (17 docs), about 25 M BPE tokens in total.

## Rough eras (inferred from model names in titles and text)

- 2023: early Mathematical Machine and UTC work (Coding with Modular Math, Quantum Computing Breakthrough Summary, TQNN, Debate Pathways).
- 2024: Strawberry/o1 era, Mathematical Machine product push, MERC, a 2024 year review, Hymerica business ideas, trading strategy.
- Early 2025: o3-mini, GPT-4.5, Axiom Mathematics textbook, Mathematical Machine Evolution, AI Product Reality Check.
- Mid to late 2025: GPT-5 calibration, BDI Kernel, Chimera ISA, BCIR, AI project consolidation.
- 2026 (captures and recent chats): Aeon Ship relaunch, short theory chats (Primitive of Intelligence, Executable Physical Complexity), cats, worldbuilding.

## Map by theme (file stems; see CSV for sizes)

### 1. BDI / Chimera / BCIR systems stack (core research lineage)
BDI-Kernel-Progress (311 msgs, the main kernel thread), BDI-Project-Breakdown, BDI-Chimera-ISA-Design, BDI-Layer-0-Setup, Binary-correspondence-breakdown, Audit-BCIR-IR-repository, Flowchart-and-graph-files, Jailbreak-Attempt-BDI-Rebuild, Vertical-GAA BPU-GPC Proposal, Executable Physical Complexity, Metaprogramming and AI Agents, AI-Metaprogramming-Blueprint, AI Legacy Bloat Issues, Axiom Math to Execution, AI-project-consolidation-steps, Computer-Science-Textbook-Outline, Binary-Math-Expansion-Request, Binary-Foundations-Crisis, Circuit-Design-Breakdown, Living-UI-development-options, Validate-and-install-JSON, Modeling-Within-Modeling-Model, USMI Core Identity.

### 2. AI models, training and token work
TMM-Token-Optimization, Token-Optimization-Strategies, Token-Consciousness-Simulation, Tensors-in-AI-Debate, Tensor-Sorcery-Unveiled, Fractal-SCA-Neural-Networks, TQNN, MDNN, Universal-AI-Training-Database, Conversation-Training-3.5, Re-Train3.5, AiM-1st-Training-Session, MM-1st-AI-Training-Session, TMM-PDF-training-and-Fashion-analysis, Code-Co-Pilot-1st-run, Coding-with-Modular-Math, Math-Equations-Python-Description, AI-Swarm-Smoocherfest-Code.

### 3. Frontier-model sessions and evaluations
Strawberry-Beta-Capabilities, o1-MMM, O3-Mini-High-Unleashed, o3-Model-Deep-Dive, 4-5-Model-Madness, GPT-5-Personality-Calibration, Alpha-model-capabilities, Grok-output-extremes, Gemini-AI-Strategy-Insights, Math-Machine-Beats-Gemma, AI-Math-Battle-Royale, MERC, Radical-Computation-Theory-Analysis, Fundamental-Universal-Constants-Keys-FUCKs, Cryo-mode-reawakening (931 msgs, legacy-model mode), Experimental Personality Questions, Decline of Explore GPTs, Canvas-Features-and-Limitations, Replit.com-Capabilities-Overview, Latest-Tech-in-Image-Generation, Number-of-AI-Systems, AI-model-hacking-panic, AI-Voice-File-Formats, Deep-Research-1, Find-Writing-Task-and-Draft.

### 4. The Mathematical Machine and AI Mecca (custom GPT and product)
Exploring-AI-Mecca, Exploring-AI-Mecca-2, Why-AI-Mecca-is-Better, AI-Mecca-Bio-Research, Mathematical-Machine-Evolution, Magical-Machine-Collaboration, Math-Bot, Long-Time-No-See, AI-Innovation-Collaboration / Exploring-AI-Advancements, AiM-Modular-Formula-Explore, TMM-AI-Courses, TMM-UFC-1, Article-Pix-2, Flowchart-Mania, Website-Building-Options, Icon-Design-Feedback, AI-Product-Reality-Check, AI-Modeling-Disruption-Strategy.

### 5. UTC / CMF theory and mathematics
Unifying-Complexity-Theory (+ .recovery.json), Unifying Theory of Complexity, UTC-Explains-with-3.5, UTC-with-SciSpace, Discovering-UTC-Language, Math-and-UTC-RD-with-4, CMF, CMF-UTC-Implications, CUTCMF, Axiom-Mathematics-Overview, Geometric-Formulas, Primitive of Intelligence, Math Symbol Explanations, Debate Pathways Selection, Alchemy as Systems Engineering, Entropy and Symmetry Dynamics, Scientific Theory Analysis, Phi-scaled-distances-analysis, UTC-Math/ (SVG figures).

### 6. Physics, cosmology and quantum
Quantum-Computing, Quantum-Computing-Breakthrough-Summary, The-Quantum-Element, Unified-Quantum-Framework-Analysis, Physics Concepts and Equations, Infinite Fractal Event Horizon, Sun's Gravitational Reach, Solar-System-Simulation, Planet-Earth-Explained, Echo-vs-superluminal-pulses.

### 7. Biology, chemistry and neuroscience
Chemical-Evolution, MM-Abiogenesis-near-the-bottom, RNA-Intelligence-Propagation, Cell-Differentiation-Pathways-Review, Modeling-Protein-Synthesis-Pathways, TMM-Protein-Folding-AI, Artificial-brain-organoids-explained, Probiotic-Intelligence-Enhancement, Integrative-Neuroenhancement, Bio Agents, Planetary Bioform Evolution.

### 8. Business, markets and strategy
Hymerica-Business-Ideas, Freestyle-Trading-Strategy-Analysis, Chart-pattern-anticipation-system, Data-center-basement-setup, AI-War-Oracle-expansion, Personal-Business-Concerns, Men-s-Fashion-label-comparison, YouTube Nursery Rhyme Metrics, Housing Subsidy Analysis, Mine Resources List.

### 9. Society, ethics, history and culture
AI War and Ethics, AI-as-cognitive-aliens, AI Aliveness Belief, Consciousness as Emergent Property, Simulating autonomous consciousness, Mind Simulation Experiment, Internal-Dystopia-Debate, Bodhisattva-Protocol-Explained, Radical-Unity-Pathway, Origin of Allah Name, Proto-writing and Symbolism, English Language Secrets, Forgotten-Languages-Analysis, Canada-51st-State-Debate, US Policy Impact Analysis, Foxconn Labor Issues, Future-of-Drone-Warfare, Modern Warfare Evolution, Red-War-Cloud-Summary, Male-Ego-and-Competition, Apex-Predators-and-Cooperation, Influential-Women-of-the-20th-Century, UFO Scientist Disappearance, Avatar Franchise Frustration, Despicable-Me-Overview, Jurassic-Park-scene-analysis, Maple-Leafs-Era-Overview, 2001-Deep-Dive.

### 10. Creative writing and worldbuilding
Aeon Ship series (Aeon-Ship-Awakening, -Co-Pilot-Ready, -Franchise-Concept, -Review-Plan, Aeon Ship Relaunch, Aeon Ship Relaunch Summary), Sci-Fi-Dystopia (1,076 msgs, the largest by count), The Cat Castle Breakdown, Cat-Apocalypse-Scenario, The-Golden-Chickens-Legacy, Story-Feedback-and-Suggestions, Mermaid-Society-Worldbuilding, Pirate-Couple-Adventures, Avengers-meets-Bruno, ExEv World Building, Symbiote Adaptation Comedy, Fantasy Team Warfare, Game-Genie, Game-design-concept, Mother-Brain-Tower-Built, Android-Development-Breakthrough, AI-Crew-Replacement-Mission, AI-Odyssey-Deep-Dive, FaceCode Visual Syntax, Letter-Summoning-Chaos, Ultimate-Hip-Hop-Festival-Concept, Sonic-Decoherence-Neurotronics, TrippyGPT, Video Translation Process.

### 11. Personal and everyday
10 everyday chats, not indexed here.

### Archive bookkeeping
RECOVERY-STATUS.md, Archive-Batch-2026-10-07-status.json, Unifying-Complexity-Theory.recovery.json.

## Recurring threads of work
- The Mathematical Machine: a custom GPT the user developed and iterated across many sessions (persona, training sessions, product positioning as AI Mecca).
- UTC and CMF: a long-running theory of complexity and its formula framework, revisited with successive models.
- BDI / Chimera / BCIR: the systems stack (kernel, ISA, binary correspondence IR) that feeds directly into the BCIR repository and the BCIR Model Training studies.
- Welcoming each new frontier model with capability tests (Strawberry, o1, o3-mini, 4.5, GPT-5, Grok, Gemini).
- Aeon Ship and other long-form worldbuilding.

## Largest conversations
By message count: Sci-Fi-Dystopia (1,076), Cryo-mode-reawakening (931), general-discussion-2 (790), CMF-UTC-Implications (772), CUTCMF (740), Chemical-Evolution (730), Exploring-AI-Mecca (680), Exploring-AI-Mecca-2 (669), MM-Abiogenesis (663), CMF (661), Code-Co-Pilot-1st-run (644).
By size: Strawberry-Beta-Capabilities (4.5 MB), MERC (4.2 MB), BDI-Kernel-Progress (2.7 MB), O3-Mini-High-Unleashed (2.3 MB), CUTCMF (2.1 MB).
