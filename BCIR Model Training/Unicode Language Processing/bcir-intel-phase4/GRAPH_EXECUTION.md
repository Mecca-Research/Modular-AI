# What OpenVINO can teach GEM+ and StreamPack

## From source graph to executed graph

This experiment uses the OpenVINO CPU plugin, version
`2026.5.1-23908-ab249a03430`. The following references point to the
[matching release commit](https://github.com/openvinotoolkit/openvino/commit/ab249a03430353404a8946c3dca889f7a469d78f)
rather than a moving development branch.

1. Build a typed model. For B0, [ov4.py](ov4.py) names the projections,
   RoPE, grouped KV repetition, causal attention, output projection,
   residual, RMSNorm and SwiGLU operations in each of six blocks.
   Expanded attention expresses dot product, scale, mask, softmax and value
   multiply. The other graph requests explicit scaled dot-product attention.
2. Compile for the selected device and configuration. The CPU plugin's
   [graph setup](https://github.com/openvinotoolkit/openvino/blob/ab249a03430353404a8946c3dca889f7a469d78f/src/plugins/intel_cpu/src/graph.cpp#L390-L452)
   sorts operations, initializes nodes, runs common graph optimizations,
   enumerates primitive descriptors, resolves in-place directions and
   selects compatible implementation descriptors. It resolves edge
   conflicts, shares reorders and applies implementation-specific passes.
   This is a sequence of graph passes and choices. It gives no general
   guarantee that the final schedule is globally optimal.
3. Some operations disappear as separate calls. For example the
   [CPU graph optimizer](https://github.com/openvinotoolkit/openvino/blob/ab249a03430353404a8946c3dca889f7a469d78f/src/plugins/intel_cpu/src/graph_optimizer.cpp)
   includes bias fusion and matmul post-operations. A layout conflict can
   also introduce a conversion. Count bytes crossing boundaries, live
   buffers, and time on the critical path. Node count alone has little
   predictive power.
4. Allocate storage, create primitives and execute constant work. Reuse the
   compiled model and request. A trained weight tensor is versioned data.
   Caching its address without a generation check would reuse stale values
   after an in-place optimizer update. Reuse primitive descriptors across
   updates when compatible. Rebuild mutable packed values.
5. Inspect [the executable model](https://docs.openvino.ai/2025/api/ie_python_api/_autosummary/openvino.CompiledModel.html)
   with `get_runtime_model()` and gather [per-request counters](https://docs.openvino.ai/2025/api/ie_python_api/_autosummary/openvino.ProfilingInfo.html)
   on a separate instrumented graph. The archived snapshots preserve
   input node names, original layer names, primitive type, layout,
   execution order and reported runtime precision where the plugin
   supplies them. A fused node can represent several operations. Charge
   its time once. A zero-time or NOT_RUN row does not establish that the
   original work was free. Compile caching is also distinct from reusing
   one live request and its buffers.

## How to extend BCIR

The existing [G6 regions](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/b1cc69ca582e8e876e8fe7c89a2765a3644970ef/bcir/kbcir/regions.py)
recognize affine access patterns and conservatively retain opaque claims.
The [e-graph](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/b1cc69ca582e8e876e8fe7c89a2765a3644970ef/bcir/kbcir/egraph.py)
supports equality saturation and cost-based extraction for integer
expressions. The [GEM+ roadmap](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/b1cc69ca582e8e876e8fe7c89a2765a3644970ef/docs/research/BCIR_GEMPLUS_ROADMAP.md)
already connects claims, layout, launch and execution. A useful next
prototype would add a verified projection region before generalizing
to an entire decoder.

| Boundary | What to keep or add | Refusal or fallback |
|---|---|---|
| Source claims | Stable source IDs, alias sets, shape ranges, layouts, precision and lifetime | Unknown effects remain opaque |
| Typed regions | Projection plus residual first, then gate/up fan-out and causal attention with a reduction boundary | Reject incompatible dimensions, unproven effects, wrong mask, or externally read intermediates |
| E-classes | Only transformations exact under the stated semantics. Track rounding points, NaNs, signed zero, subnormal behavior and accumulation order | Keep approximate candidates in a separate error-constrained search |
| Extraction | Retain alternatives by boundary layout, precision, input availability and the live buffer set. Charge shared transforms once | Fall back to a feasible incumbent when a state or time budget is exhausted |
| StreamPack | Ship the portable checked program. Bind a compatible CPU image, placement, arena and versioned constant cache separately | Invalidate on ABI, implementation, host, shape, stride, alias, generation or precision mismatch |
| Execution witness | Map claims to actual launches, buffer offsets, conversions, cold setup, per-use time and measured error | Require scalar and trajectory replay before promotion |

The simplest revealing example is a normalized activation feeding Q, K and
V. Three isolated optimizers can each choose a good local projection and
charge for a private conversion. A joint extractor can instead pay once
for a common packed layout if all three consumers accept it and its longer
lifetime fits the arena. For N uses compare total measured costs

```
setup + immutable packing + N × (launch + compute + conversions + mutable packing)
```

for each legal path. Include the capacity and alignment of the shared
buffer. When overlap exists, schedule the dependence graph and measure its
makespan instead of summing overlapping counters. A reverse-mode tape
may require a value that inference can overwrite. Separate those plans.

The numerical counterpart is a dot product feeding softmax. A rewrite of
an integer expression such as factoring a common term is not an IEEE
floating-point proof. Moving an FMA across a residual addition can change
rounding, and shifting a mask can change semantics. Keep the residual,
norm, maximum, exponential sum and gradient reduction as explicit
contracts. Use one candidate class for exact alternatives and a Pareto
frontier for bounded representations. Compare empirical alternatives on
held-out inputs and keep that evidence distinct from certified bounds.

## Implemented scope

[Graph protocol](GRAPH_PROTOCOL.md), [executable probe](graph4.py) and
[results](graph.csv) cover the two OpenVINO graph constructions and two
precision hints, a separate FP64 implementation, and BCIR NC-3 selection
at 19 local boundaries in one B0 checkpoint. The five budgets give 95
boundary selections. The driver supplies the algebra for local weight
error. The study verifies finite decoded weights, records the maximum
difference at each tensor, and reconstructs the encoded images into FP32.
All comparisons are against the higher precision forward implementation.
For each scored token the observed FP64 top-two margin greater than twice
the largest discrepancy is a sufficient stability check on that token.
This is a posteriori. It is not a prediction-time acceptance guarantee.

GEM+ whole-graph extraction, a new typed attention region, native mixed
precision kernels and new wire records remain future work. No OpenVINO
internal graph is treated as a portable StreamPack artifact.
