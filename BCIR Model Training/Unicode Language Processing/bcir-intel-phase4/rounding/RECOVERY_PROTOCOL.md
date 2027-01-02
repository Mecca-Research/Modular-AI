# Follow-up before the storage trajectories finish

Use the identical seed 101, 120-step B0 windows, optimizer, FP32 gradient
buffer, clipping threshold and sequential FP64 squared norm as the storage
experiment. Add two separate arms. Keep this protocol independent of the
observations from the five primary runs.

* **scaled_fp16**. Multiply each completed gradient by 1,024 immediately
  before binary16 conversion. Widen and divide by 1,024 before norm
  reduction and AdamW. Fail on any nonfinite input or any magnitude
  over 65,504 / 1,024. No dynamic choice or fallback scale.
* **q8_8_ef**. Start one FP32 residual per parameter at zero. Add the
  previous residual to each raw gradient in FP32, project to signed Q8.8
  with nearest-even rounding, and retain the difference in FP32. Use
  only the projected values to compute the norm and update the model.
  Carry residuals across steps, never across models. Fail on saturation.
  Do not feed back AdamW updates or clipping error.

Compare the endpoint evaluations with both standalone projections and
the matching scalar-norm FP32 control. Independently time isolated AVX2
round trips on the first full gradient vector, one thread, two warmups
per variant and 21 shuffled paired repetitions. Use the same out-of-place
source and destination for all variants. Keep stateful feedback live
across calls. Verify each timed result against a separate scalar
calculation. Include the residual bytes in the analysis. Timing excludes
test setup, validation, gradient generation, clipping and AdamW itself.
Instrumentation makes whole-run speeds unsuitable for ranking.

For a paired cost comparison report the median of the 21 elapsed-time
ratios for each intervention to its own original format on matched
blocks. For a descriptive 95% interval, resample those 21 complete pairs
2,000 times with seed 607, take the median of each draw, and use order
statistics 50 and 1,950. This measures repeated single-core conversion
on one guest and one input. It does not give end-to-end training speed.
