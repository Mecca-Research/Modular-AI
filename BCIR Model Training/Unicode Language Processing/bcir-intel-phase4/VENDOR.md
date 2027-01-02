# Phase 4 vendor controls

## What each comparison measures

All three native vendor arms link the same four historical objects. The
build first relinks those objects without wrappers and verifies the frozen
binary digest. GNU linker wrappers replace the six GQA blocks' seven dense
projections each and the vocabulary projection. Every training step executes
43 forward, 43 activation-gradient and 43 weight-gradient matrix products.
The gate and up projections run separately before the common SwiGLU code.

The runtime still supplies embeddings, RMSNorm, rotation, flash attention,
SwiGLU, cross entropy, clipping and AdamW. Vendor results therefore describe
the entire model with substituted matrices. They do not establish a ranking
of independently optimized training frameworks. A readback over each
vendor dW preserves the Phase 3 FP64 tile order for its contribution to
the clipping norm. Training includes this pass and packing. FP32 reduction
order inside the vendor products can differ. Evaluate the resulting
checkpoints independently before comparing learned quality.

| Arm | Changing weights | Fixed weights |
| --- | --- | --- |
| onednn | Persist strict FP32 CPU matmul primitives keyed by dimensions, transpositions and accumulation. Bind the current buffers on every call. | Allow the primitive to select weight layout, reorder once where required and retain those buffers in the session. |
| onemkl | Pack the weight for each forward and dX call, reusing allocation by shape and orientation. Use regular SGEMM for dW because both operands change. | Pack each weight once for that shape and reuse it with SGEMM compute. |
| rawmkl | Call ordinary SGEMM in all three directions. | Call ordinary SGEMM. Internal library packing is opaque. |
| OpenVINO | No optimizer or backward pass in the inference runtime. | Compile the whole six-block FP32 graph, sharing input and output buffers when possible. |

Each session has one caller. A fixed-weight session must load its checkpoint
before the first forward and retain it unchanged. End the session to change
the model or shape. Run each backend in its own process under the same CPU
mask, with the Phase 3 Intel environment, oneDNN's TBB parallelism limited to
two and oneMKL set to two threads. BCIR and vendor pools run consecutive
stages. The thread limit describes parallel workers, not the total number of
resident OS threads. Keep cold initialization and the first call separate
from warmed inference. Never compare the cost of a fresh training pack with
only a warm inference compute in isolation.

## Counters

The forward, dx and dw counters count completed matrix operations.
For oneDNN, plans and hits count primitive creation and reuse. For packed
oneMKL they count storage allocation and reuse. An allocation hit in training
still requires new contents. Only reuses counts reuse of packed contents.
For raw SGEMM all adapter cache counters are zero.

The live_bytes field sums the requested packed capacities held by the
adapter. The pack_bytes field adds that capacity each time a pack or reorder
occurs. These counts exclude private library workspaces and measure neither
RSS nor memory traffic. For example the one-sequence smoke test requested
375,101,056 bytes of oneMKL packed capacity across 43 slots, versus
21,790,720 bytes for the chosen oneDNN layouts. Virtual reservation and
physical usage can differ. Neither figure proves cache residency.

## OpenVINO operation counters

Use a separate graph with profiling enabled. The graph keeps the Phase 3
formulas and gives source nodes unique names. The snapshot records the
plugin's status, implementation, operation type, original node names, CPU
time and real time in microseconds. Calls counts completed inferences on
the request, not an invocation count for each primitive. Profile a single
request after compilation to avoid ambiguity about plugin averaging.
The ordinary timed graph runs with profiling disabled.

Group names use exact matches against the named source nodes and the
runtime graph's originalLayersNames. Unknown operations remain in runtime.
A group such as attention+layout is one measured primitive. Charge its time
once, without assigning a fraction to softmax or a transpose. Residual
labels identify the two explicit skip additions in each block. A missing
or unexecuted standalone node can be folded into a larger operation.
Original-name metadata may be incomplete. Plugin counters may overlap
across workers, round to zero or omit host overhead. Use measured wall
time for end-to-end comparisons.

## Repeating the untimed checks

Run from the pinned BCIR root with the same Python paths and Intel
environment as the main study. Set P4 to this directory, L1 to the
reproduced historical work directory and OUT to a separate scratch path.

```sh
python "$P4/vendor4.py" "$L1" "$OUT" build
for arm in onednn onemkl rawmkl; do
    python "$P4/vendor4.py" "$L1" "$OUT" "$arm"
done
```

The checks compare a frozen seed-101 window's loss, clipping norm and
gradient vector to the original trainer. They verify that an optimizer
update is visible immediately, reload the updated state in a new session,
compare the logits against the original trainer and verify cache hits
and operation counts across two forwards. These probes use one sequence
of length 256 to catch adapter errors before the full runs.
