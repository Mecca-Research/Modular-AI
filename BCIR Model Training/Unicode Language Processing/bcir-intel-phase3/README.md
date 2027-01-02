# Intel CPU driver Phase 3

This folder contains the model study for [BCIR #906](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/906).
The [technical report](TECHNICAL_REPORT.md) explains the training,
hardware layout, language and database comparisons. Download
[viewer.html](viewer.html) to explore the three experiments offline.

| Comparison | Main result on the Xeon Platinum 8573C guest |
|---|---|
| Normalized WG11 | Tied reduction removed the large shared-input gradient spikes on the original and fresh windows. Across the fresh seeds the peak fell from 246,870 to 7.14. |
| Exact B0 training | 4,302 → 5,731 tokens/s across three 120-step runs per arm, with identical losses, gradient norms and checkpoints. |
| Model inference | GCC with K_BCIR led on short prompts. OpenVINO led on 8 × 256 batches. All six paths had the same count of correct targets. |
| Evidence service | 1.593× frozen and 1.680× transfer throughput. No regression in held answers, abstention, proof validation or retention. |
| Comprehension | 264/288 after explicit lessons. All 24 unseen English idioms failed. The separate public lexical probe scored 817/2,520. |
| HAM and StreamPack | Reuse helped compact workloads. The tested wide case regressed. Keep it opt-in. |

## Data and replay

* [Original protocol](PROTOCOL.md), [fresh-window protocol](FRESH.md),
  [reproduction guide](REPRODUCE.md), [file commitments](manifest.json)
  and [checkpoint index](weights.json).
* [WG11 results](training.csv), [original trajectories](matched),
  [fresh trajectories and position measurements](fresh), [directional derivatives](derivative.json).
* [B0 training, calibration and layout](native), [Intel implementation pins](oneapi.lock.json),
  [inference summary](inference.csv), [all script and backend pairs](scripts.csv),
  [raw observations](platforms) and [companion checks](companions.json).
* [Service timings and correctness by profile](profiles.csv),
  [evidence and retention](service/README.md), [new comprehension tests](comprehension/README.md)
  and [HAM and StreamPack results](stream/RESULTS.md).

From the paired BCIR checkout, run `python -B -S /absolute/path/to/bcir-intel-phase3/check.py`.
The audit uses the standard library and Git. The independent CPU replay
uses [second.py](second.py) with NumPy and GCC. The Intel SDK is optional.
Training data and checkpoints stay in this repository. The BCIR toolkit
contains only the execution mechanisms and tests.
