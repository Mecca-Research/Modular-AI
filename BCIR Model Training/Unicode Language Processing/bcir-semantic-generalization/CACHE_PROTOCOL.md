# Supplemental registration on public data

The user supplied additional cache and curriculum notes while the original
trial was running. This follow-up has no effect on its weights, plan choice,
held outcomes or qualification gates. Run only after the original timed
work is finished. Use the public development inputs, all profiles and
all three anchored readers on one CPU thread.

The published SemanticReader computes number, role and evidence branches.
The verified database path gives the model at most one positive candidate
and an explicit null. With an absent candidate both equality flags are
zero. A present candidate either matches the target or does not. Each
state occurs with both polarities. This is an opportunity for finite
partial evaluation. The output remains a proposal subject to independent
verification. General two-candidate, vocabulary and role inputs are
outside this specialization.

Compare the full Torch forward, an evidence-only forward and a six-row
table compiled from each frozen checkpoint. Include a 16-byte frame holding
four local integer references for question subject, signed target,
assertion subject and value. Zero means absent. The sign encodes polarity.
Frames are temporary host-native buffers in a trusted batch. They have no
persistence or interchange contract. Construct local IDs from canonical
strings in this batch only. A zero-copy tensor view of this buffer excludes
string-to-ID conversion. Include that conversion in a second timer.
Measure both prepared and built-on-demand cases. Validate source and
class probabilities and argmax against the original full reader.
Disclose maximum floating deviation. Reject an alternative on a class
or evidence disagreement or maximum probability error over 1e-6.

Use one real eight-world development catalog per profile. Reuse freshly
admitted values only within that measurement. Measure prefixes of 1, 8,
32 and 120 requests per profile, five interleaved rounds after warm-up,
three model seeds and fixed order randomization. Report both amortized
and per-batch latency, compilation, feature preparation and payload sizes.
Exclude source search, parsing and release from these inner-loop times.
Do not combine them with the full-service speedups. The table is a
checkpoint-specific compiled function. It carries no database facts.

Read reported host topology when exposed. Record actual tensor, frame
and catalog code payload sizes. Size tiles against the reported cache
line and data capacity with a conservative working reserve. No claim of
cache pinning, realized residency, register allocation, instruction
selection, lack of spills or memory bandwidth without direct measurement.
Do not fit a new student or disclose held items in any lesson plan.
