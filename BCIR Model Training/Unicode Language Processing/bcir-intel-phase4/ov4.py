"""Full frozen B0 graph, with an optional *separate* OpenVINO profiling run."""

from collections import Counter
from datetime import timedelta

import numpy as np

_MICROSECOND = timedelta(microseconds=1)


def snapshot(compiled, request, roles, calls):
    """Keep the plugin's counters intact, including fusions and non-executed nodes."""
    originals = {}
    for node in compiled.get_runtime_model().get_ordered_ops():
        rt = node.get_rt_info()
        if "originalLayersNames" in rt:
            original = rt["originalLayersNames"].value
            originals[node.get_friendly_name()] = [
                name.strip() for name in original.split(",") if name.strip()
            ]

    rows = []
    for record in request.profiling_info:
        name = record.node_name
        labels = originals.get(name, [])
        # Compiler-generated reorders frequently embed multiple names in
        # one long identifier. Avoid guessing the source by substring.
        groups = sorted({roles[x] for x in [name, *labels] if x in roles})
        rows.append(
            dict(
                name=name,
                status=record.status.name,
                op=record.node_type,
                impl=record.exec_type,
                originals=labels,
                group="+".join(groups) or "runtime",
                real_us=record.real_time // _MICROSECOND,
                cpu_us=record.cpu_time // _MICROSECOND,
            )
        )
    return dict(unit="us", calls=calls, counts=dict(Counter(r["status"] for r in rows)), rows=rows)


def graph(w, b, t, profile=False, *, sdpa=False, bf16=False, fp16=False):
    """Match Phase 3's FP32 formulas. The output is borrowed until the next infer."""
    import openvino as ov
    from openvino import opset13 as op

    arg = op.parameter([b, t], np.int32, name="tokens")
    roles = {}

    def mark(node, name, group):
        if name in roles:
            raise ValueError("duplicate graph label " + name)
        roles[name] = group
        node.set_friendly_name(name)
        return node

    def i(value):
        return op.constant(np.asarray(value, dtype=np.int64))

    def f(value):
        return op.constant(np.asarray(value, dtype=np.float32))

    def swap(x, name):
        return mark(op.transpose(x, i([0, 2, 1, 3])), name + ".transpose", "layout")

    def norm(x, name):
        def label(node, suffix):
            return mark(node, name + "." + suffix, "rmsnorm")

        square = label(op.multiply(x, x), "square")
        mean = label(op.reduce_mean(square, i([-1]), True), "mean")
        inv = label(op.sqrt(label(op.add(mean, f(1e-5)), "epsilon")), "sqrt")
        return label(op.multiply(label(op.divide(x, inv), "divide"), f(w[name])), "weight")

    def mm(x, name):
        return mark(op.matmul(x, f(w[name]), False, True), name, "projection")

    phase = (np.arange(t)[:, None] * (10000.0 ** (-np.arange(32) / 32)))[None, :, None, :]
    cos, sin = f(np.cos(phase)), f(np.sin(phase))

    def heads(x, h, name):
        return mark(op.reshape(x, i([b, t, h, 64]), False), name + ".heads", "layout")

    def rotate(x, name):
        def label(node, suffix):
            return mark(node, name + ".rope." + suffix, "rope")

        halves = label(op.split(x, i(3), 2), "split")
        a, c = halves.output(0), halves.output(1)
        lo = op.subtract(label(op.multiply(a, cos), "ac"), label(op.multiply(c, sin), "cs"))
        hi = op.add(label(op.multiply(c, cos), "cc"), label(op.multiply(a, sin), "as"))
        return label(op.concat([label(lo, "lo"), label(hi, "hi")], 3), "concat")

    def repeat(x, name):
        return mark(op.gather(swap(x, name), i([0, 0, 1, 1]), i(1)), name + ".repeat", "layout")

    bias = f(np.triu(np.full((t, t), -1e9), 1))
    x = mark(op.gather(f(w["embed"]), arg, i(0)), "embed", "embedding")
    for layer in range(6):
        prefix = f"L{layer}."
        z = norm(x, prefix + "norm1")
        qn, kn, vn = [prefix + key for key in "qkv"]
        q = swap(rotate(heads(mm(z, prefix + "wq"), 4, qn), qn), qn)
        k = repeat(rotate(heads(mm(z, prefix + "wk"), 2, kn), kn), kn)
        v = repeat(heads(mm(z, prefix + "wv"), 2, vn), vn)
        if sdpa:
            ctx = mark(
                op.scaled_dot_product_attention(q, k, v, causal=True),
                prefix + "context",
                "attention",
            )
        else:
            dot = mark(op.matmul(q, k, False, True), prefix + "qk", "attention")
            scaled = mark(op.multiply(dot, f(0.125)), prefix + "scale", "attention")
            scores = mark(op.add(scaled, bias), prefix + "mask", "attention")
            attn = mark(op.softmax(scores, 3), prefix + "softmax", "attention")
            ctx = mark(op.matmul(attn, v, False, False), prefix + "context", "attention")
        folded = op.reshape(swap(ctx, prefix + "context"), i([b, t, 256]), False)
        out = mm(mark(folded, prefix + "fold", "layout"), prefix + "wo")
        x = mark(op.add(x, out), prefix + "residual_attention", "residual")
        z = norm(x, prefix + "norm2")
        gate = mm(z, prefix + "wgate")
        sigmoid = mark(op.sigmoid(gate), prefix + "sigmoid", "swiglu")
        silu = mark(op.multiply(gate, sigmoid), prefix + "silu", "swiglu")
        feat = mark(op.multiply(silu, mm(z, prefix + "wup")), prefix + "up", "swiglu")
        x = mark(op.add(x, mm(feat, prefix + "wdown")), prefix + "residual_ffn", "residual")
    logits = mm(norm(x, "final_norm"), "lm_head")
    model = ov.Model([logits], [arg], "B0")
    compiled = ov.Core().compile_model(
        model,
        "CPU",
        {
            "INFERENCE_PRECISION_HINT": ov.Type.bf16
            if bf16
            else (ov.Type.f16 if fp16 else ov.Type.f32),
            "INFERENCE_NUM_THREADS": 2,
            "NUM_STREAMS": 1,
            "ENABLE_CPU_PINNING": False,
            "PERF_COUNT": profile,
        },
    )
    req = compiled.create_infer_request()
    calls = 0

    def forward(tokens):
        nonlocal calls
        result = req.infer({0: tokens}, share_inputs=True, share_outputs=True)[0]
        calls += 1
        return result

    def stats():
        if not profile:
            return None
        if not calls:
            raise ValueError("profile requires at least one completed inference")
        details = snapshot(compiled, req, roles, calls)
        nodes = compiled.get_runtime_model().get_ordered_ops()
        records = []
        for n in nodes:
            meta = n.get_rt_info()
            record = {
                k: str(meta[k].value)
                for k in (
                    "layerType",
                    "runtimePrecision",
                    "outputLayouts",
                    "primitiveType",
                    "originalLayersNames",
                    "execOrder",
                )
                if k in meta
            }
            records.append(
                dict(
                    name=n.get_friendly_name(),
                    input_ports=[i.get_source_output().get_index() for i in n.inputs()],
                    inputs=[
                        i.get_source_output().get_node().get_friendly_name() for i in n.inputs()
                    ],
                    **record,
                )
            )
        return dict(details, graph=records, source_nodes=len(model.get_ordered_ops()))

    return (
        forward,
        dict(
            version=ov.__version__,
            precision=str(compiled.get_property("INFERENCE_PRECISION_HINT")),
            threads=int(compiled.get_property("INFERENCE_NUM_THREADS")),
            streams=int(compiled.get_property("NUM_STREAMS")),
            profile=str(compiled.get_property("PERF_COUNT")).upper() in ("YES", "TRUE"),
        ),
        stats,
    )
