# What disappears when a gradient becomes zero?

Freezing this diagnostic before gradient-treatment results. Seed 101,
the common FP32 evaluator and one copy of each target. Use the 245,760
training targets actually sampled, including repetitions, to count
exposures per vocabulary ID. Bucket the 4,096 IDs by 0, 1–8, 9–128
and 129+ target occurrences. The bands are descriptive. They neither
measure semantic rarity nor guarantee that the embedding row was never
read as an input. A byte fragment is not necessarily a word.

For each trained checkpoint choose a single softmax temperature from
0.50, 0.75, 1.00, 1.25, 1.50 and 2.00 by minimum development
cross-entropy, breaking ties toward 1.00. Compare against unadjusted
temperature 1.00 on 49,152 held-out text targets and 3,038 scored
script targets. Exclude padding. Report top-1 accuracy, mean negative
log likelihood, mean largest probability and expected calibration error
with 15 fixed equal-width confidence bins. Preserve counts, correct
choices and probability sums to make the weighting reproducible.

For a positive temperature T the model returns softmax(logits/T).
Scaling by a common positive number preserves the ranking. Calibration
can improve without correcting a single wrong argmax. This is an
inference test. These runs did not train a learned temperature parameter.
A loss with an explicit temperature would rescale derivatives at the
logits and can change their magnitudes. Neither operation restores a
gradient already discarded before an optimizer update.

A deterministic zeroing rule has a dead zone. It can suppress a noisy
component or erase repeated evidence. A quantizer can also move two
nearby gradients to opposite sides of a threshold. To judge its value,
measure the trained state and held-out behavior under otherwise identical
conditions. Fewer nonzeros alone do not imply fewer instructions in a
dense kernel. Use checkpoint equality for tested replay, never a blanket
determinism claim.
