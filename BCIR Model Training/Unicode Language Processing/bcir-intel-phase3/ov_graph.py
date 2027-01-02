"""Full six-block B0 graph using the frozen float checkpoint, without retraining."""

import numpy as np


def graph(w, b, t):
    import openvino as ov
    from openvino import opset13 as op

    arg = op.parameter([b, t], np.int32, name="tokens")

    def i(value):
        return op.constant(np.asarray(value, dtype=np.int64))

    def f(value):
        return op.constant(np.asarray(value, dtype=np.float32))

    def swap(x):
        return op.transpose(x, i([0, 2, 1, 3]))

    def norm(x, name):
        square = op.multiply(x, x)
        inv = op.sqrt(op.add(op.reduce_mean(square, i([-1]), True), f(1e-5)))
        return op.multiply(op.divide(x, inv), f(w[name]))

    def mm(x, name):
        return op.matmul(x, f(w[name]), False, True)

    phase = (np.arange(t)[:, None] * (10000.0 ** (-np.arange(32) / 32)))[None, :, None, :]
    cos, sin = f(np.cos(phase)), f(np.sin(phase))

    def heads(x, h):
        return op.reshape(x, i([b, t, h, 64]), False)

    def rotate(x):
        halves = op.split(x, i(3), 2)
        a, c = halves.output(0), halves.output(1)
        return op.concat(
            [
                op.subtract(op.multiply(a, cos), op.multiply(c, sin)),
                op.add(op.multiply(c, cos), op.multiply(a, sin)),
            ],
            3,
        )

    def repeat(x):
        return op.gather(swap(x), i([0, 0, 1, 1]), i(1))

    bias = f(np.triu(np.full((t, t), -1e9), 1))
    x = op.gather(f(w["embed"]), arg, i(0))
    for layer in range(6):
        prefix = f"L{layer}."
        z = norm(x, prefix + "norm1")
        q = swap(rotate(heads(mm(z, prefix + "wq"), 4)))
        k = repeat(rotate(heads(mm(z, prefix + "wk"), 2)))
        v = repeat(heads(mm(z, prefix + "wv"), 2))
        scores = op.add(op.multiply(op.matmul(q, k, False, True), f(0.125)), bias)
        ctx = op.matmul(op.softmax(scores, 3), v, False, False)
        x = op.add(x, mm(op.reshape(swap(ctx), i([b, t, 256]), False), prefix + "wo"))
        z = norm(x, prefix + "norm2")
        gate = mm(z, prefix + "wgate")
        feat = op.multiply(op.multiply(gate, op.sigmoid(gate)), mm(z, prefix + "wup"))
        x = op.add(x, mm(feat, prefix + "wdown"))
    logits = mm(norm(x, "final_norm"), "lm_head")
    model = ov.Model([logits], [arg], "B0")
    compiled = ov.Core().compile_model(
        model,
        "CPU",
        {
            "INFERENCE_PRECISION_HINT": ov.Type.f32,
            "INFERENCE_NUM_THREADS": 2,
            "NUM_STREAMS": 1,
            "ENABLE_CPU_PINNING": False,
        },
    )
    req = compiled.create_infer_request()

    def run(tokens):
        return req.infer({0: tokens}, share_inputs=True, share_outputs=True)[0]

    return run, dict(
        version=ov.__version__,
        precision=str(compiled.get_property("INFERENCE_PRECISION_HINT")),
        threads=int(compiled.get_property("INFERENCE_NUM_THREADS")),
    )
