# Intel CPU driver study, Phase 4

**Keep the Phase 3 default.** Phase 4 reduced vocabulary weight-gradient time
on the measured guest, with no material change in whole-model training.
The corrected WG11 derivative remained stable through step 360. OpenVINO
had the lowest batch-eight median for the shared checkpoint. Restoring small
gradient contributions helped some losses but imposed measurable costs.

Start with the [technical report](TECHNICAL_REPORT.md) or download an
interactive HTML file and open it locally. The viewers embed their data
and work offline.

| Question | Explore | Measurements |
|---|---|---|
| How did each training and inference arm perform? | [Run explorer](viewer.html) | [Training](training.csv), [stages](stages.csv), [profiles](profiles.csv), [inference](inference.csv), [startup](startup.csv) |
| Which storage, execution and graph choices changed results? | [Graph comparison](graph.html) | [Graphs](graph.csv), [precision crossover](crossover.csv), [contracts](contracts.csv) |
| Is a late correction worth an extra buffer? | [Weak signals](weak.html) | [Branches](signals/scores.csv), [cost](signals/decisions.csv), [calibration](temperature.csv) |
| What happened during AdamW and floating-point reductions? | [Gradient audit](rounding/README.md) and [recovery](rounding/RECOVERY.md) | [Arithmetic](arithmetic/README.md), [optimizer replay](adam/matched.json) |
| Do the earlier measurements hold? | [Haswell v4](HASWELL_V4.md) and [runtime replay](haswell/replay.py) | [Longer WG11](longer.csv), [placement](stream/AFFINITY.md), [program reuse](stream/README.md) |
| Is the reader actually using evidence? | [Language](language/README.md) | [Review worksheet](language/REVIEW.md), [items](language/human-review.tsv) |

See the [protocol](PROTOCOL.md), [reproduction commands](REPRODUCE.md),
[checkpoint inventory](weights.json) and [manifest](manifest.json).
Primary snapshots are stored once per distinct state in the warehouse,
including reuse of matching earlier releases. They contain model weights.
Recreate the optimizer from initialization to extend a trajectory.

The [toolkit change](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/907)
is stacked on [BCIR Phase 3](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/906).
This warehouse uses the [prior study](../bcir-intel-phase3/README.md) and
its pinned toolchain. A host with no suitable ISA or counters must record
the limitation. The supplied data do not certify a dedicated physical
Haswell-EP or native-speaker review across all 24 profiles.
