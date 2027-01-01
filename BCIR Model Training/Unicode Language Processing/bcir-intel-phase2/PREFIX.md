# Exploratory duplicate-prefix contrast

The three registered gNorm trajectories had four pre-clip norms above 500.
Examining their historical window IDs after the fact found four batches
in which a sample started with two identical tokens. These sets coincided.
For seed 101 the layer-zero wedge signal also attained zero away from the
first position on steps 183 and 217. This association motivated the following
additional diagnostic. This is a follow-up, with no change to registered scores.

At the earliest event, step 17, recover all six training states immediately
before the gradient computation. For each, run the original batch, toggle
the duplicate and repeat the original. Do not update during the contrast.
In seed 101 replace the first token of the sole repeated prefix by the
first different token from the same sample. In the other seeds replace
the first sequence's first token with its second. Preserve every target
and every other token. Require complete reproduction of the source loss,
gradient norm, weight identity and raw gradient digest across the two
original calls. Report both arms even if the direction reverses.
Inspect the wedge signal and the share of total squared gradient carried by
the layer-zero wedge projection. Keep the result specific to these batches
and include negative controls. This contrast cannot attribute an effect
to a particular backward instruction or establish long-horizon improvement.
