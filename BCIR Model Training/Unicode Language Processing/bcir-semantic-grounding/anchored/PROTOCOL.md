# Secondary registration before any test inference

The first development run exposed a polarity reversal. The difference
between the positive question's two attention logits moved from −5.220
after number to +0.701 after reading for balanced seed 202. Correct
development number responses went from 144/144 to 0/144. Rehearsal alone
did not fix this. The local comparison and the final polarity choice can
both be inverted and still agree with early supervision.

Retain all six original fits. Register exactly one additional matched
experiment. Use the existing number judgments as auxiliary supervision
on the local numeral and request dot product before polarity mixing.
All number questions are positive in this course. Add binary cross-entropy
on these logits summed over number items and divided by full batch size.
Use zero auxiliary weight for other tasks. Keep identical initial states,
orders, labels, exposure, architecture, update counts, evidence policies
and gates. No external labels, changes to inference or seed selection.

Report both experiments separately, including failures. New results are
development-motivated. Compare with the same frozen D, blocked control
and all input interventions. Assess the same memory and per-panel gates.
An improvement on existing templates requires independent confirmation.
