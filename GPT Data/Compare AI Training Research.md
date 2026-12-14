# Compare AI Training Research

2 messages · 39 printed pages · [Source links](archive-2026-12/training-comparison/sources.md)

**High-contrast PDF by original page number**  
[1–39](archive-2026-12/training-comparison/pages-001-039.pdf)

The transcript follows the printed conversation. Message numbers indicate display order. Line breaks and table layout were normalized. Check the PDF for column alignment, code indentation and attribution. Content clipped by the original print may be incomplete. The archive records the discussion without independently verifying its claims.

## Conversation index

- [Message 1](#message-1-user) · p. 1 · All right, the agent is conducting the root of unity tests from our floating point…

<!-- Page 1 -->

## Message 1 — User

All right, the agent is conducting the root of unity tests from our floating point precision limits conversation. Review all the AI model training progress we've made. Well, even before that, break down the AI training system we have and its full features and modules and capabilities. Then review all the models we've trained including the current open PR and our modular AI repo the BCIR model training folder which contains detailed information. Break down the approach we're using to train these models. And go on the internet and search for other open source model labs. The way we're detailing all the information including the model's steps, training steps, detailed output. Yeah, it's large amounts of data. But has it been done before or are we kind of unique in that regard? We know we're the proprietary models are, Anthropic, OpenAI, Google, xAI. Not much is known about their detailed architecture and training steps. But Meta has released substantial information on their previous generation Llama models. In fact, BCIR's original model was a small Llama-based. We didn't build it from the scratch ground up. We used an existing technology. How detailed is the information that Kimi K Moonshot AI has been released? And Alibaba with their Qwen model and DeepSeek plus are there other labs that have released detailed information on their model training? What's newest research done? Who's released Hermes? At first I think they were just fine-tuning existing models. I thought they were doing interesting modifications, but now they just become mostly a harness. I believe they still have their own models, not as powerful. Are there any other labs that are releasing interesting model technologies or open sourcing their entire architectures and model training processes that haven't gained recognition at the moment? And then how do all those compare to the way we're approaching? Because everything we're doing is just laid out there. Nothing is being kept including the model training raw outputs

<!-- Page 2 -->

## Message 2 — Assistant

### BCIR AI research: training architecture, model evolution and open-science comparison

December 10, 2026 | Mecca Research

There is an important distinction emerging from our research. BCIR is no longer simply a project that implements neural networks or trains increasingly large language models. It is developing an integrated environment for investigating how intelligence can be represented, trained, compressed, executed, modified and verified at multiple levels of computation.

I've now accessed both repositories, including the current open pull requests and the Modular-AI model training archive. The archive has grown from the original six research collections to 16 study directories on the default branch, with additional research in open pull requests.

Largest experimental model · Archived research collections

### 1.008B 16

Parameter-scale training demonstrated in the · Modular-AI default branch

initial study; subsequent audit qualifications apply.

Latest large-model corpus · Primary execution strategy

### 28.58M Native CPU

C11, C++23, AVX2, BCIR kernels and hierarchical · Tokens extracted from 639 documents

memory

The comparison with the wider AI industry is particularly interesting. There are precedents for publishing training logs, intermediate checkpoints, datasets and complete training frameworks. Allen Institute for AI, EleutherAI, LLM360 and Marin are among the strongest examples.

<!-- Page 3 -->

What is considerably less common is combining this level of experimental transparency with research into an independently developed compiler, numerical-contract system, model architecture, native execution runtime and memory-management infrastructure.

That combination is where I believe BCIR's strongest scientific identity is developing.

Primary repositories: BCIR · · Modular-AI · · BCIR Model Training archive · .

### Part I. The BCIR AI training ecosystem

### 1. System architecture

There are now three distinct systems that should not be confused with one another:

BCIR production infrastructure: the compiler, execution runtime, tensor library, model interfaces, numerical policies and verification infrastructure. Modular-AI experimental laboratory: the individual model architectures, training campaigns, raw results, checkpoints, experimental kernels and research reports. BCIR structured knowledge system: the training corpus, hybrid database, retrieval machinery and future Unicode-native language model.

This separation is important. A successful experimental C implementation does not automatically become a qualified production BCIR operator.

<!-- Page 4 -->

### BCIR AI systems architecture

![Figure 1 on page 4](archive-2026-12/training-comparison/figure-004-1.png)

<!-- Page 5 -->

Conceptual system map. Includes experimental and planned components, not solely production-qualified functionality.

### 2. Modules and capabilities

A. Native machine-learning infrastructure

| Module | Capability |
| --- | --- |
|  | Tensor computation, gradients, matrix operations and optimizer primitives |

```text
bcir_tensor.c
```

Native decoder training, forward and backward execution, loss and gradient

```text
bcir_decoder_train.c
```

accumulation

Optimized numerical and AI execution kernels

```text
bcir_ai_kernels.c
```

New architecture primitives, sequence mixing, memory, quantization and expert

```text
bcir_arch_ops.c
```

operations

Native training interface

```text
bcir_train.c
```

Llama-compatible execution

```text
bcir_llama.c
```

Decoder execution through BCIR's GEM machinery

```text
bcir_decoder_gem.c
```

Quantized model representation and execution

```text
bcir_q8_model.c
```

Model-serving infrastructure

```text
bcir_serve.c
```

Native random-number generation

```text
bcir_rng.c
```

Byte-pair and SentencePiece tokenization

```text
bcir_bpe.c  /
bcir_spm.c
```

This is one of the fundamental differences between BCIR and a typical independent AI-model project.

Many projects implement new architectures using PyTorch or JAX. BCIR is developing its own computational substrate on which those architectures can be expressed and evaluated.

<!-- Page 6 -->

Native runtime source directory

B. Neural-network architecture library

The architecture research has expanded significantly beyond the original Llama-style decoder.

| Architecture or primitive | Purpose |
| --- | --- |
| GQA | Grouped-query attention baseline |
| SWA | Local sliding-window attention |
| Grassmann/Plücker wedge | Geometric sequence representation |
| Query-aware wedge | Query-conditioned geometric readout |
| DeltaNet / Gated DeltaNet | Recurrent associative memory |
| KDA / GDN-2 | More advanced recurrent sequence mixing |
| MLA | Compressed latent attention and KV state |
| MoE / AoE | Conditional and sparse expert computation |
| LinOSS-IM / IMEX | Structured state-space dynamics |
| mHC | Constrained hyper-connections |
| Canon-AC | Local activation processing |
| LAuReL | Learned residual transformations |
| MTA | Attention-score and head mixing |
| SSMax | Alternative attention normalization |
| LM2 | Persistent learned memory |
| MTP-4 | Multi-token prediction and verified decoding |
| BLT | Proposed byte-latent patch architecture |

<!-- Page 7 -->

STAR   ·   Multi-objective evolutionary architecture synthesis

Some of these techniques originate from other research organizations, while others represent BCIR-specific combinations, implementations and execution policies.

The originality is not that BCIR invented every individual neural-network operator. It is the way the operators are assembled, subjected to numerical contracts, compared under hardware constraints and integrated into a common computational system.

C. Precision and arithmetic subsystem

BCIR is increasingly treating precision as an architectural variable rather than a global model setting.

The experimental numerical system includes:

Representation · Accumulation

FP64, FP32, BF16, FP16, FP8, MXFP8, MXFP4, fixed-   ·   Kahan compensation, wide accumulators, Kulisch  
point intervals, BCIRQ8, packed sub-1-bit   ·   accumulation, Quires and error-feedback state.  
representations.

Rounding · Adaptive precision

Round-to-nearest-even, stochastic rounding,   ·   MPAT, AEDACI, graph sensitivity, exact rational  
Philox-driven rounding and anti-windup feedback.   ·   bounds, mixed-format selection and fallback  
computation.

The emerging objective can be expressed as a constrained optimization problem:

![Expression 1 on page 7](archive-2026-12/training-comparison/math-007-1.png)

subject to

![Expression 2 on page 7](archive-2026-12/training-comparison/math-007-2.png)

<!-- Page 8 -->

Here, the precision policy  chooses representations, accumulation methods and rounding

![Expression 1 on page 8](archive-2026-12/training-comparison/math-008-1.png)

behavior throughout a computational graph. Time, memory and energy are optimized only within an acceptable error and verification boundary.

This is my mathematical abstraction of the direction the BCIR precision system is taking, rather than a verbatim specification from the repository.

D. Optimization and memory infrastructure

BCIR's model research now investigates the entire lifetime of a tensor, from allocation to execution, optimizer update, storage and restoration.

| Area | Strategies under development or evaluation |
| --- | --- |
| Optimizers | AdamW, Adafactor, Q8-Muon, AdaBF16 |
| Optimizer compression | Quantized moments and compressed gradients |
| Sparse updates | Active-expert updates with lazy AdamW catch-up |
| Activation memory | Static arenas, aliasing, recomputation and lifetime analysis |
| Attention memory | Online softmax, tiled attention and latent KV compression |
| CPU optimization | AVX2, FMA, F16C, AVX-512 and hardware-specific dispatch |
| HAM | Hierarchical Access Memory |
| BSHM | Sharded model-memory representation |
| Out-of-core computation | Layer streaming and bounded resident memory |
| Encoding | ASN.1, ECN, UPER, COER and StreamPack |
| Qualification | TMSAO certificates and hardware-dependent admission |

<!-- Page 9 -->

The 600M experiments are particularly relevant here. They investigate not just whether a model fits in memory, but which portions of the model must remain resident, which may be evicted and what performance penalty is incurred when retrieving them.

Three-tier BCIR-HAM model

![Figure 1 on page 9](archive-2026-12/training-comparison/figure-009-1.png)

Large model capacity is separated from the amount of memory that must be immediately available for computation.

E. Structured language and knowledge infrastructure

The existing BCIR corpus already distinguishes three knowledge representations:

Tier   ·   Knowledge representation

<!-- Page 10 -->

| Tier 1 | Human-readable technical chapters and exercises |
| --- | --- |
| Tier 2 | Deterministic retrieval chunks, attributed vectors, indexed concepts and retrieval judgments |
| Tier 3 | Gate-verified distillation examples and verifier-selected preference pairs |

The corpus also enforces provenance, split-leakage checks, deterministic construction and attribution.

However, the BCIR training README · makes an important distinction: the Unicode 17 database

and database-consulting SLM remain roadmap programs. They should not yet be counted as completed capabilities of the trained models.

This is where the eventual transition from ordinary language-model training to a registry-first, hybrid neural and structured knowledge system will occur.

### Part II. The evolution of BCIR's trained models

### 3. From Llama to independently composed hybrid models

The November 21 architecture roadmap provides an important historical checkpoint. Across just the original six archives, BCIR had already accumulated:

### 180+ 140k+ 211+

Training runs · Native C updates · Verified checkpoints

These are historical minimums, not the totals after the subsequent December experiments.

November 21 BCIR architecture roadmap

Model parameter scaling

BCIR experimental scaling ladder

Approximate parameter counts, logarithmic scale

<!-- Page 11 -->

![Figure 1 on page 11](archive-2026-12/training-comparison/figure-011-1.png)

*The initial 800M and 1B accuracy claims were subsequently retracted pending corrected training. Parameter scale does not establish model intelligence or convergence.

Phase 1: Geometric architecture investigations

| Research archive | Principal investigation |
| --- | --- |
|  | Grassmann/Plücker sequence geometry, antisymmetric and symmetric bilinear |

```text
gp-global
```

alternatives

<!-- Page 12 -->

Geometric memory, computational cost, precision, low-rank compression and hybrid

```text
wedge-next
```

mixers

Unified training recipe, variable-length curriculum, recomputation and memory-budget

```text
wedge-integrated
```

admission

Query-aware contraction, associative binding and counterfactual testing

```text
wedge-query-
qware
```

Native runtime regression, FP32/BF16 comparison and execution-policy verification

```text
wedge-pr818
```

Width/depth scaling, native training and weight-space programming

```text
BCIR-50M-Study
```

These early investigations produced several valuable negative results.

The global wedge architecture was relatively effective at ordered recall but unable to reliably bind arbitrary keys and values. Its performance on some associative tasks approached chance. Applying rotary position encoding to a globally accumulated geometric state also introduced destructive phase interference.

These findings motivated the separation of recurrent or compressed memory from local and exact attention.

In other words, the hybrid architecture emerged from the failure modes of the geometric architecture, rather than simply copying a contemporary transformer design.

Phase 2: Precision, compression and sequence-mixer development

| Archive | Contribution |
| --- | --- |
|  | LittleBit and LittleBit-2 factorization, packed kernels, sub-1-bit deployment |

```text
littlebit-sub1bit-study
```

Numerical policy, heterogeneous precision and architecture comparisons up to

```text
precision-arch-study
```

50M

Pluggable mixers, Q8-Muon, recurrent/attention hybrids and ABI verification

```text
mixer-ext-abi6-study
```

<!-- Page 13 -->

Reference 10M architecture and progressive language training

```text
arch7d-10m-training-
study
```

Weight-space, live state-space and self-improvement memory

```text
wsp-sim-hybrid-study
```

Seven architectural and training upgrades, including revisable recurrent state

```text
arch7d-upgrades-study
```

This phase established the BCIR-Arch7d family.

<!-- Page 14 -->

BCIR-Arch7d reference architecture

![Figure 1 on page 14](archive-2026-12/training-comparison/figure-014-1.png)

Simplified reference 10M model: 3:1 recurrent-to-attention ratio, with QK-Norm, Canon-AC, mHC and gating components.

The 10.037M model underwent a six-stage study with 1.114M training tokens, increasing context from 128 to 512.

Metric   ·   Reported result

<!-- Page 15 -->

| Validation perplexity |  |  |  |  | 4.05 |
| --- | --- | --- | --- | --- | --- |
| Validation accuracy |  |  | 58.9% |  |  |
| Untouched test perplexity, T=512 |  |  |  |  | 4.30 |
| Persistent optimizer/model memory |  | 68.2 MiB |  |  |  |
| Memory per parameter | 7.13 bytes |  |  |  |  |
| Persistent memory savings vs FP32 baseline |  |  | 55.5% |  |  |
| Checkpoint handoff drift |  |  |  | 0 bits |  |

Modular-AI PR #230

The small reference model is particularly scientifically useful because it is sufficiently inexpensive to repeat experiments with multiple seeds, edit individual parameter groups, inspect state transitions and evaluate alternative numerical representations.

Phase 3: Larger model experiments

| Archive |  | Scale | Investigation |
| --- | --- | --- | --- |
|  | 102M–209M |  | Scaling, long-context extrapolation and retrieval horizons |

```text
arch7d-100m-200m-longctx-
study
```

405M   ·   Precision atlas, mixed-format training and deployment

```text
bcir-fp-400m-precision-study
```

600M class   ·   Native execution, encoded models, PyTorch comparisons

```text
bcir-600m-opt-asn1-pytorch-
```

and HAM

```text
study
```

600M–   ·   Architecture synthesis, distillation, new kernels and serving

```text
bcir-17papers-600m-to-1b-
```

1.008B

```text
study
```

Several substantial results emerged.

<!-- Page 16 -->

Long-context behavior: The trained 10M reference model maintained nearly unchanged perplexity through a full 65,536-token streaming evaluation. But precise key-value retrieval degraded much sooner. This distinction between language modeling stability and actual long- context memory is crucial.

400M precision experiments: Role-specific heterogeneous precision reported better early-training validation loss than uniform FP32, while the latent attention cache required approximately eight times less memory than full GQA in the studied configuration.

600M systems experiments: Sparse AdaBF16 optimizer updates, chunkwise WY GDN-2 and hierarchical expert-memory access substantially improved measured CPU throughput.

600M comparative training throughput

Modular-AI PR #235, matched study conditions

PyTorch dense

12.8 tok/s

PyTorch MoE

22.3 tok/s

BCIR optimized

33.4 tok/s

BCIR ASN.1

35.7 tok/s

PyTorch figures are approximate, inferred from the reported speedup ratios. These are workload-specific CPU results, not a general claim that BCIR outperforms PyTorch on every architecture or hardware platform.

Sources: 100M–200M study · · 400M study · · 600M study · .

### 4. An important finding: the 1B study underwent a scientific retraction

I found that BCIR PR #840 · has now been merged.

<!-- Page 17 -->

It explicitly retracts several findings originally reported in PR #839. The agent's audit identified that the initial GDN-2 and MLA backward implementations used incorrect gradient surrogates. There were also deficiencies in the original serving, long-context retrieval and storage-throughput benchmarks.

| Original issue | Correction |
| --- | --- |
| Approximate backward gradients | Exact reverse-mode automatic differentiation |
| 800M and 1B accuracy rankings | Retracted pending valid reruns |
| Two-projection serving benchmark | Full 24-layer stateful model execution |
| Synthetic 128K retrieval | Real-prefill testing through 2,048 tokens |
| Approximate perplexity changes | Directly measured held-out cross-entropy |
| Warm page-cache storage speed | Separate uncached O_DIRECT  measurements |
| Synthetic speculative decoding | Real token-by-token verification and rollback |

The corrected 600M experiments now report:

Metric   ·   BCIR-Next   ·   BCIR-AoE-LinOSS

Parameters   ·   621.60M   ·   620.08M

Mean validation CE   ·   8.4863   ·   8.5565

Training throughput   ·   3.02 tok/s   ·   2.98 tok/s

Peak RSS   ·   2,009 MiB   ·   1,971 MiB

FP16 batch-8 decoding   ·   59.82 tok/s   ·   71.33 tok/s

The accuracy difference between these models is not statistically significant across the three seeds.

The corrected implementation passed finite-difference tests for all 361 parameter groups, with zero reported thread-count or in-memory versus out-of-core bit differences.

<!-- Page 18 -->

This means the 1B architecture remains part of the experimental record, but the validated exact- gradient large-model training frontier currently documented is the 600M class.

The fact that these retractions remain visible is itself relevant to the transparency comparison. The research record includes not only the successful experiment but also why its predecessor was invalid.

Corrected empirical archive, Modular-AI PR #237

### 5. Current open PRs: graph geometry and numerical intelligence

The latest research-related open PRs I found are:

| Repository | PR | Status |
| --- | --- | --- |
| BCIR | #840 | Merged, corrected 600M study |
| BCIR | #841 | Open, numerical contracts and geometric growth |
| Modular-AI | #237 | Open, corrected exact-AD experiments |
| Modular-AI | #238 | Open, G5 and N1–N6 experiments |

The roots-of-unity experiments you mentioned are not yet visible as a separate completed research PR. I have therefore not attributed any results to them.

Graph-aware precision

Perhaps the most interesting recent finding is that the numerical sensitivity of a neural network depends substantially on its computational topology.

BF16 numerical error by graph topology

Matched computational budget, depth 8, 32 trials against exact rational references. Lower is better.

| Linear chain | 0.01108 |
| --- | --- |
| Apollonian DAG | 0.01671 |

<!-- Page 19 -->

| Coherent reconvergence | 0.02406 |
| --- | --- |
| Cancelling reconvergence | 0.09040 |
| Sensitivity-aware policy | 0.00762 |

The sensitivity-aware policy is evaluated on the cancelling-reconvergence topology.

On a real 16-node BCIR neural-network layer, the graph-aware precision policy achieved:

Output error reduction · Additional weight storage

### 23× 2.3%

Five of the six most numerically sensitive nodes were operations with few or no trainable weights, including softmax, normalization and residual operations.

This is a significant finding for BCIR's architecture: the number of parameters in an operation is not a reliable indicator of how much numerical precision that operation requires.

Geometric model growth

The Apollonian-network experiments have also moved beyond purely mathematical speculation.

<!-- Page 20 -->

![Figure 1 on page 20](archive-2026-12/training-comparison/figure-020-1.png)

### 34.8%

Apollonian two-hop recall

### 11.7%

Local-strided two-hop recall 2.97× improvement

Illustrative Apollonian topology

The important qualification is that the local-strided topology still performed better on the byte- language-modeling task.

Selective Apollonian face splitting also recovered 86.1% of the improvement associated with a larger fixed model while using 16.7% fewer FLOPs. It tied the Net2Net widening control rather than conclusively defeating it.

This opens an interesting research direction: instead of defining a neural network's entire topology before training, BCIR could investigate whether new computational pathways should be introduced in response to measured learning deficiencies.

The latest experiments also incorporate Farey separation, Ford circles, Stern-Brocot mediants, exact rational error bounds and persistent homology.

Full graph and precision experimental archive, PR #238

<!-- Page 21 -->

### Part III. How BCIR actually trains its models

### 6. The experimental learning methodology

The approach differs from conventional large-scale language-model development.

A commercial model laboratory will generally optimize toward a deployable foundation model. BCIR's experiments primarily optimize toward discovering which combinations of architecture, numerical representation, memory allocation and execution strategies work.

The model is both the product of the experiment and the instrument through which the experiment is conducted.

1 · Research ingestion

Study published architectures, algorithms, numerical methods and previous experimental failures.

2 · Hypothesis construction

Specify a new mixer, optimizer, precision policy, topology or execution strategy.

3 · Protocol freezing

Record seeds, model configurations, dataset hashes, candidate architectures and selection rules before  
evaluation.

4 · Native implementation

Implement forward, backward, loss and optimizer operations in C, with Python used primarily for  
experimental orchestration.

5 · Gate 0 verification

Independent automatic differentiation, finite differences, sanitizer tests, causality, memory bounds and  
deterministic replay.

6 · Controlled training

Parameter-matched candidates, multiple seeds, context curricula and equal-token or equal-time  
comparisons.

7 · Structural interrogation

Inspect gradients, weights, activation outliers, numerical sensitivity, recall, recurrent states and  
counterfactual behavior.

8 · Archival and qualification

<!-- Page 22 -->

Preserve measurements, checkpoints, code, reports and manifests. Promote justified capabilities into  
the production library.

9 · Evolution

Use the verified positive and negative findings to construct the next experimental generation.

This methodology increasingly resembles a scientific evolutionary system, rather than a linear model-training pipeline.

### 7. The volume and granularity of published information

I examined the structure of the earlier gp-global , wedge-pr818  and 50M archives, together with the later study descriptions.

BCIR is preserving information across several levels that many model developers summarize or discard.

| Evidence category | BCIR examples |
| --- | --- |
| Architectural | Model dimensions, parameter layouts, operators, mathematical derivations |
| Implementation | C sources, headers, generated kernels, Python harnesses |
| Training | Raw logs, per-update JSON, loss, gradient norms, clipping events |
| Optimizer | AdamW moments, optimizer checkpoints, compressed optimizer states |
| Numerical | Rounding policies, precision assignments, gradient comparisons |
| Computational | Buffer inventories, execution plans, memory budgets, throughput |
| Behavioral | Token predictions, recall measurements, counterfactual tests |
| Environmental | CPU architecture, compiler versions, thread counts and dependencies |
| Provenance | Source commits, dataset hashes, manifests and checkpoint hashes |
| Scientific | Failed experiments, limitations, corrected findings and retractions |

<!-- Page 23 -->

For example, the wedge-pr818  archive alone contains a 51-run FP32 study comprising 41,400 updates, followed by another 15-run BF16 study comprising 12,600 updates.

The 50M archive includes separate weight and optimizer-state packages, a restoration program, individual training protocols, weight-space experiments, audit scripts and array hashes.

That is considerably more information than simply releasing a trained model through Hugging Face.

It does not, however, mean that every intermediate tensor or every checkpoint from every experiment is retained. The archives explicitly document selected checkpoints, external dependencies and some deliberately omitted reproducible artifacts.

### Part IV. The international open-model research landscape

### 8. Open weights versus open scientific development

There are at least five useful degrees of transparency. I am using the following analytical classification for this comparison, rather than presenting it as an official industry standard.

Level 0 · Closed model

API access, product documentation and selected benchmarks.

Level 1 · Open weights

Downloadable parameters and inference implementation.

Level 2 · Open architecture and recipe

Technical reports, architecture specifications and training methodology.

Level 3 · Reproducible model training

Training code, configurations, data information, logs and checkpoints.

Level 4 · Open research process

<!-- Page 24 -->

Development history, failed experiments, raw measurements, revisions and verification evidence.

The Open Source Initiative's formal AI definition similarly distinguishes downloadable parameters from the code and data information necessary to modify and study the system. It does not require that every raw training sample be redistributed when legal constraints prohibit it.

[Open Source Init…]

### 9. Meta, Moonshot, Alibaba and DeepSeek

![Figure 1 on page 24](archive-2026-12/training-comparison/figure-024-1.png)

Meta AI | Llama Meta's Llama 3 technical report disclosed considerable architectural, pretraining, data- filtering and post-training information, including the 405B model. Llama 4 added native multimodality and sparse expert architectures. Meta releases substantial weights and software, but not a complete downloadable pretraining corpus, exhaustive intermediate checkpoint history or full raw pretraining record. Classification: Level 2 Llama 3 research · · Llama 4

[Research - AI… +2]

Moonshot AI | Kimi

![Figure 2 on page 24](archive-2026-12/training-comparison/figure-024-2.png)

Moonshot is especially relevant because it is actively developing architectures beyond ordinary transformers.

| Model | Important technology |
| --- | --- |
| Kimi K2 | MoE, MLA and MuonClip |
| Kimi K2.5 | Multimodal continual pretraining |
| Kimi K3 | Kimi Delta Attention, Attention Residuals and native vision |

Kimi K3, released in July 2026, contains 2.8 trillion total parameters, 104 billion activated parameters and a one-million-token context window.

<!-- Page 25 -->

Moonshot discloses considerable algorithmic and infrastructure information, including training schedules, optimization, expert parallelism and reinforcement-learning methods. It has released the K3 weights, but I did not find a comparable release of the entire training corpus, optimizer history and full intermediate-checkpoint ladder. Classification: Level 2 Kimi K3 source and architecture · · Technical report

[GitHub +2]

![Figure 1 on page 25](archive-2026-12/training-comparison/figure-025-1.png)

Alibaba Cloud | Qwen Qwen is arguably one of the most important architecture comparisons for BCIR. Qwen3 disclosed a 36-trillion-token training program, involving general pretraining, reasoning-focused training and long-context extension. Its successors, Qwen3-Next, Qwen3.5 and Qwen3.6, investigate sparse experts and hybrid sequence mixing. Qwen3.5's recurrent-to-attention structure is particularly relevant to BCIR-Arch7d. Alibaba's published reports and configurations are detailed, but they do not provide the complete original training record and corpus necessary for exact reconstruction. Classification: Level 2 Qwen3 technical report · · Qwen3.6 repository

[crfm.stanford… +2]

![Figure 2 on page 25](archive-2026-12/training-comparison/figure-025-2.png)

DeepSeek DeepSeek has contributed extensively to architectural and computational research. Its V3 and R1 generations introduced or advanced MLA, multi-token prediction, FP8 training and reinforcement-learning approaches. The V4 generation continues this direction with hybrid compressed attention, manifold-constrained hyper-connections and Muon optimization. Its technical publications are valuable enough to support independent implementations of many components, as BCIR has already demonstrated with MLA, mHC, MTP and related research. However, publishing a mathematical method is not the same as publishing the complete historical training process that produced the weights. Classification: Level 2

<!-- Page 26 -->

DeepSeek repositories

[fe-static.dee…]

[+1]

Anthropic, OpenAI, Google DeepMind and xAI generally retain considerably more of their flagship models' training internals. Some also release separate open models and research implementations, so their proprietary flagship policies should not be generalized to every project they publish.

### 10. What happened to Hermes?

Hermes is developed by Nous Research.

Your understanding of its origins is substantially correct. Hermes established itself primarily by post-training existing foundation models, rather than inventing and pretraining an entirely independent transformer architecture.

Hermes 3 and Hermes 4 used Llama 3.1 foundations. But Nous Research has not simply turned into an agent-harness company.

| Project | Research focus |
| --- | --- |
| Hermes models | Instruction following, reasoning and tool use |
| Hermes Agent | Agent execution and orchestration |
| NousCoder | Specialized coding models |
| Psyche | Decentralized model training |
| DisTrO | Communication-efficient distributed optimization |

Hermes 4.3 is especially interesting. Nous reports that it was post-trained entirely using its Psyche distributed training network, coordinated across machines connected through the internet.

The lab even compared the decentralized training process with conventional centralized post- training.

[Nous Research +2]

For BCIR, the most interesting Nous technology may ultimately be Psyche and DisTrO, particularly when investigating distributed computation, execution planning and communication costs.

<!-- Page 27 -->

Nous Research releases · · Hermes 4.3 and Psyche

### Part V. The genuinely open AI laboratories

This is where the research becomes much more interesting. Several laboratories are pursuing precisely the scientific openness we have been discussing.

### 11. Allen Institute for AI (Ai2)

![Figure 1 on page 27](archive-2026-12/training-comparison/figure-027-1.png)

### OLMo, OLMoE, Olmo Hybrid and Bolmo

Full model-development transparency

Ai2 is one of the strongest precedents for BCIR's approach. It releases model weights, training code, data, intermediate checkpoints and monitoring logs. OLMoE also includes open evaluation and training artifacts.

[Ai2 +1]

Two projects in particular should be investigated by BCIR:

Olmo Hybrid: A 7B model combining transformer attention with linear recurrent layers, trained on six trillion tokens. Bolmo: A byte-level language architecture that converts an existing OLMo foundation into a byte-native model through additional training.

Bolmo is directly relevant to BCIR's proposed byte-native and Unicode-informed architecture, although Unicode semantics and a structured knowledge database go beyond Bolmo's byte-level representation.

[Ai2 +1]

Visit Ai2's language-model research

### 12. LLM360 and the Institute of Foundation Models

### Amber, CrystalCoder, K2 and K2 Horizon

![Figure 2 on page 27](archive-2026-12/training-comparison/figure-027-2.png)

One of BCIR's closest transparency precedents

<!-- Page 28 -->

This is possibly the most important laboratory I found for answering your question.

LLM360's original K2 research provides intermediate checkpoints, exact training-data sequencing, training logs, system logs, incident histories and even browsable intermediate model outputs.

On September 3, 2026, the Institute of Foundation Models at MBZUAI released K2 Horizon. Its November 2026 technical report describes the following collection:

### 6 380

Model architectures / sizes · Intermediate checkpoints

### 58 21.6 TB

Training runs · Training data

### 17 375B

Code repositories · Largest model

Figures from the K2 Horizon release and technical-report record. This K2 family is unrelated to Moonshot's Kimi K2.

[Institute of F… +2]

Therefore, the idea of releasing enormous volumes of raw model-development information absolutely has been pursued before.

LLM360 is an outstanding reference for how we should organize the eventual BCIR model archive.

LLM360 · · K2 Horizon announcement

### 13. Marin and Stanford's open research ecosystem

Marin is perhaps the closest philosophical parallel to the way we conduct research.

<!-- Page 29 -->

Its approach is to publish research decisions, experiments, data transformations and failed attempts during the development process, rather than waiting to publish a polished final model.

Marin's current research program includes a model exceeding 500 billion total parameters, while its Delphi scaling suite investigates systematic relationships between model architecture, computation and training outcomes.

[marin.readthedo…]

Its October 29, 2026 publication, Post-Training in the Open, extends this approach beyond pretraining.

[Marin]

The difference between Marin and BCIR is not openness. It is that BCIR additionally develops the underlying compiler and execution semantics through which its experimental architectures can eventually be realized.

Marin research documentation · · Research community

### 14. EleutherAI and Pythia

EleutherAI's Pythia project was explicitly designed to investigate how language models develop their capabilities during training.

The model suite publishes 154 checkpoints per model, allowing researchers to observe weights at initialization, during early learning and throughout subsequent training.

Models were trained using the same data ordering, enabling controlled comparisons of learning dynamics across parameter scales.

[GitHub +1]

This is a particularly useful precedent for BCIR's weight-space programming and persistent- homology investigations.

Instead of observing only the final learned structure, researchers can investigate the emergence of circuits and representations over time.

EleutherAI Pythia

<!-- Page 30 -->

### 15. Other laboratories worth investigating

Swiss AI Initiative | Apertus Apertus 1.5, released in November 2026, provides detailed training recipes, ablations, curated datasets, data-transparency records and checkpoints covering multiple stages of multimodal training. Particularly relevant to multilingual and standardized language representation.

[huggingface.co]

Apertus 1.5 release

Hugging Face | SmolLM Small language models, public data mixtures, training configurations, post-training recipes and intermediate artifacts. SmolLM3 is an excellent practical reference for building capable small models without starting at enormous parameter counts.

[huggingface.… +2]

SmolLM3 training research

RWKV Foundation | RWKV-7 An independently developed recurrent architecture with constant-size recurrent state. Publishes training code and dated model checkpoints. Particularly important for comparison against BCIR's recurrent associative memory and alternative sequence mixers.

[GitHub +2]

RWKV architecture

ML Foundations | DCLM and OpenLM A reproducible laboratory for investigating data selection, transformation, tokenization and training. Its experiments explicitly register their inputs and outputs. An important reference for the future Modular-AI corpus.

[GitHub]

DataComp for Language Models

Apple Machine Learning Research | OpenELM

<!-- Page 31 -->

Surprisingly, Apple has published a model research program containing training configurations, checkpoints, logs and a full training framework using publicly available datasets.

[Apple Machine L…]

OpenELM research

BigScience | BLOOM An early large-scale precedent for collaborative open model development. BLOOM's 176B training program published detailed data documentation and extensive training logs in 2022.

[Hugging Face]

BLOOM model and training record

### 16. The closest low-level competitors to BCIR

There are also important projects outside the conventional foundation-model laboratories.

| Project | Similarity to BCIR |
| --- | --- |
| llm.c | Native C/CUDA training without PyTorch as the execution dependency |
| modded-nanogpt | Open training experiments, optimization research and source-embedded logs |
| LLVM/MLIR | Compiler infrastructure and specialized computational lowering |
| Apache TVM | Hardware-aware machine-learning compilation |
| GGML | Low-level tensor execution and quantization |
| RWKV | Independently developed sequence architecture |

Andrej Karpathy's llm.c  is particularly important because it establishes that native C language- model training is not unique to BCIR. It even maintains an independent PyTorch reference implementation.

The NanoGPT speedrun community similarly publishes logs containing the source code used to execute each training run.

[GitHub +1]

BCIR's distinction is the broader integration of these research domains, rather than being the first to implement any one of them.

<!-- Page 32 -->

### Part VI. How BCIR compares

### 17. Research transparency matrix

The following is my qualitative assessment of the specific projects investigated. It measures public research disclosure, not model performance or commercial value.

● Extensive disclosure ◐ Partial or selected disclosure ○ Not comprehensively disclosed or verified

Project   ·   Weights   ·   Train code   ·   Data   ·   Intermediate states   ·   Raw research record

Proprietary flagship models   ·   ○   ·   ○   ·   ○   ·   ○   ·   ○

Meta Llama   ·   ●   ·   ○  
◐   ·   ◐   ·   ◐

Kimi   ·   ●   ·   ○  
◐   ·   ◐   ·   ◐

Qwen   ·   ●   ·   ○  
◐   ·   ◐   ·   ◐

DeepSeek   ·   ●   ·   ○  
◐   ·   ◐   ·   ◐

Nous Hermes   ·   ●   ·   ◐   ·   ◐   ·   ◐   ·   ◐

RWKV   ·   ●   ·   ●   ·   ●  
◐   ·   ◐

SmolLM   ·   ●   ·   ●   ·   ●   ·   ●  
◐

Apertus   ·   ●   ·   ●   ·   ●   ·   ●   ·   ●

Pythia   ·   ●   ·   ●   ·   ●   ·   ●   ·   ●

OLMo   ·   ●   ·   ●   ·   ●   ·   ●   ·   ●

LLM360   ·   ●   ·   ●   ·   ●   ·   ●   ·   ●

Marin   ·   ●   ·   ●   ·   ●   ·   ●   ·   ●

BCIR   ·   ●   ·   ●   ·   ●  
◐   ·   ◐

<!-- Page 33 -->

I marked BCIR's data and intermediate states as partial because not every artifact from every experiment is published, and some training datasets require separate acquisition or licensing verification.

The transparency of the BCIR project is nevertheless substantial.

### 18. Where BCIR is developing a distinctive research identity

<!-- Page 34 -->

### Research domains being integrated by BCIR

![Figure 1 on page 34](archive-2026-12/training-comparison/figure-034-1.png)

Conceptual research scope, not a claim that each domain is fully implemented or equally mature.

Most AI laboratories concentrate on several of these disciplines. BCIR is attempting to unify all six within the same computational framework.

<!-- Page 35 -->

That has several potentially important consequences:

Architecture-aware compilation. A change in neural-network architecture could eventually be expressed as a change in the execution graph, allowing the compiler to choose a hardware- appropriate realization.

Graph-aware numerical intelligence. Different portions of the neural network may require different precision and accumulation strategies, determined by their mathematical sensitivity rather than arbitrary layer boundaries.

Revisable intelligence. Weight-space programming, state-space programming and persistent learning mechanisms could allow models to be modified without requiring conventional full retraining for every behavioral change.

Adaptive model topology. Geometric growth experiments introduce the possibility of determining where additional computational capacity should be allocated during learning.

Structured intelligence. The Unicode and hybrid database program could separate explicit semantic knowledge from statistical neural weights, allowing small models to reason over external structured representations.

These are promising research directions. They are not yet evidence that BCIR has produced a more capable general-purpose language model than the major laboratories.

### Part VII. What Mecca Research should do next

### 19. Turn the experimental archive into a formal open-model laboratory

I would borrow organizational ideas from LLM360, Marin, Pythia and Ai2, while preserving BCIR's own research identity.

The project needs a central model and experiment registry.

<!-- Page 36 -->

A research record should eventually have the following structure:

```text
BCIR Model Registry
│
├── Architectures
│   ├── Architecture specification
│   ├── Operator graph
│   ├── Parameter topology
│   └── Numerical contracts
│
├── Experiments
│   ├── Hypothesis
│   ├── Frozen protocol
│   ├── Training configuration
│   ├── Hardware and compiler identity
│   └── Dataset provenance
│
├── Training evidence
│   ├── Per-update metrics
│   ├── Gradient statistics
│   ├── Activation statistics
│   ├── Checkpoints
│   └── Optimizer states
│
├── Verification
│   ├── Independent oracle results
│   ├── Numerical error bounds
│   ├── Replay witnesses
│   └── Qualification status
│
└── Scientific conclusions
    ├── Positive findings
    ├── Negative findings
    ├── Retractions
    └── Subsequent experiments
```

<!-- Page 37 -->

Rather than continually expanding the Git repository with gigabytes of binary checkpoints, I would preserve source code and immutable manifests in GitHub, while distributing the large model artifacts through Hugging Face or content-addressed external storage.

This would retain transparency while making the research easier for outsiders to discover and reproduce.

### 20. Recommended research priorities

| Priority |  | Research program | Reason |
| --- | --- | --- | --- |
|  | 1 | Complete roots-of-unity and cyclotomic experiments | Establish whether structured numerical representations produce measurable advantages |
|  | 2 | Revalidate the 800M and 1B models | Resolve the remaining exact-gradient evidence gap |
|  | 3 | Integrate proven native training strategies | Reduce divergence between the experimental laboratory and production ML library |
|  | 4 | Establish a reproducible 10M–50M reference model suite | Create inexpensive standardized comparisons for external researchers |
|  | 5 | Conduct substantially longer training | Separate early-learning efficiency from genuine model capability |
|  | 6 | Build the Unicode and hybrid database integration | Begin investigating the distinctive structured-intelligence architecture |
|  | 7 | Publish a unified technical report and model registry | Make the overall scientific contribution discoverable |

The reference model suite is especially important. BCIR currently has a large number of scientifically interesting experiments, but it does not yet have a single standardized external benchmark and training program through which an outsider can easily understand the cumulative improvements.

<!-- Page 38 -->

### 21. The ten research projects I would prioritize studying externally

| Research project | What BCIR should investigate |
| --- | --- |
| Olmo Hybrid | Recurrent-attention architecture and data efficiency |
| Bolmo | Byte-native language representation |
| K2 Horizon | Complete research-artifact organization |
| Marin Delphi | Scaling methodology and public experimental history |
| Pythia | Learning dynamics across checkpoints |
| RWKV-7 | Alternative recurrent architectures |
| Kimi K3 | KDA and Attention Residuals |
| Qwen3.5/3.6 | Hybrid recurrent-attention architecture |
| Nous Psyche | Distributed learning and communication optimization |
| llm.c / modded-nanogpt | Native execution and training-throughput optimization |

These would give BCIR comparisons across architecture, training, transparency, distributed systems and numerical efficiency rather than merely comparing against the highest-performing chatbot.

### Final assessment

I would characterize Mecca Research's AI program as an open computational intelligence laboratory.

BCIR is not the first project to publish raw training outputs. It is not the first to publish native C training code, intermediate checkpoints, optimizer states or failed experiments. LLM360, Ai2, Marin, EleutherAI and several other projects establish substantial precedents.

What is unusual is the combination:

<!-- Page 39 -->

![Expression 1 on page 39](archive-2026-12/training-comparison/math-039-1.png)

The most significant intellectual contribution may eventually be the system that produces, analyzes, verifies and evolves the models, rather than any individual trained model.

That is also where BCIR begins approaching the broader USMI concept: a system capable of generating candidate state spaces, simulating alternatives, verifying outcomes and preserving the evidence necessary to improve its subsequent generations.

The distinction is that the model is not the entire machine. The model is one evolving component inside a larger machine for investigating intelligence.

A final qualification on this audit: I inspected the repository inventories, core module listings, architectural roadmaps, earlier archive READMEs, recent experimental PRs and published external research. I did not independently rerun the training experiments, recompute every artifact hash or enumerate every individual checkpoint across all 16 archives. The latest roots-of-unity results were not yet accessible in the PRs inspected. The transparency classifications and proposed registry structure are my analytical recommendations, not existing BCIR specifications.

Those limitations notwithstanding, the evidence already supports treating BCIR as a serious experimental research infrastructure with an increasingly distinct direction, provided we continue enforcing the verification discipline demonstrated by the recent 600M audit and retraction.
