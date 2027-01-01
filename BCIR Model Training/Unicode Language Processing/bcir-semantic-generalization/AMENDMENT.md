# Question authoring correction after observation

The original inputs and uncorrected results remain in inputs.json and
test/. After the first transfer run we checked why the extraction log
contained 1,248 misses instead of the planned 960. A special-case
wording marker, 99, coincided with normal sequence numbers. In four
worlds per profile, twelve questions used a home question in place of a
scheduled variant. Some contradicted their own relation or polarity.

[The repair](repair.py) restores the scheduled fourth wording only at
those positions and uses the existing annotations. Affected records are
96–99 (zero based) in each script. The planned unfamiliar construction
remains intact in 40 worlds per profile. Neither weights nor adapters,
questions outside those positions, labels, sources, indexes, scoring
rules or thresholds change. Both input commitments and the original
trace digest are in amendment.json.

Revalidate the entire revised input against the scalar encoder. Re-execute
one complete eight-world catalog per profile (2,880 questions). Require
exact agreement on all 2,592 unchanged neighbors and the supplied controls
on every affected item. Reuse the original 69,120 observations in untouched
catalogs. The memory and regression datasets are independent. The timed
workload used the first two worlds per profile, which were unaffected.
Preserve the corrected result separately. This is post-observation
re-evaluation, without a new independent holdout.
