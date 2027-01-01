# Which algorithms follow from evaluation freedom?

The reference is Wolfgang Gatterbauer, [How declarative is your query
language?](https://arxiv.org/abs/2612.50641v1), arXiv 2612.50641v1.
The experimental implementations and timings here are ours. Section 2.2
asks which choices remain available to an evaluator. The counting semantics
in sections 3.4–3.6 give a way to decide when a particular choice is legal.
There is no hardware cost model or universal numerical score for
declarativity in the paper.

## Start with the observation the caller can make

For a finite bag, write h(n) = 1 if n is positive, else 0. Equation 7
multiplies counts for conjunction. Negation returns 1 for zero and 0
otherwise. Disjunction gives h(m+n). Implication gives 1 when m is zero or
n is positive. In contrast, equation 11 sums **every occurrence** of a
bound variable. Replacing that sum by logical OR loses multiplicity.

For equality of two authorized posting keys, grouping witnesses by key k
therefore gives

    count = sum_k len(left[k]) * len(right[k])
    present = h(count)

At three copies and two copies of one key the outputs are **6** and **1**.
An occurrence loop can count without allocating six pairs. K_BCIR's existing
equijoin plan already computes the factorized count. The new projection
makes the result contract explicit. It keeps the existing algorithm for
counts. If only presence is requested, Theorem 4 permits either a loop
stopping on the first equal pair, a hash semijoin or the full count followed
by h. A different generation or incompatible key type is refused before
execution. Losing multiplicity is illegal for an aggregate over counts.
The implementation covers finite equality joins and logical connectives.
It does not model SQL three-valued logic, arbitrary aggregates or all ARC.

## What can change in a protected query?

For candidate v and exact lookup key k, the permitted support predicate is

    any_admitted(k,v) AND NOT any_admitted(k,other_than_v)

One compatible row cannot settle the second term. Scan the entire admitted
set once, retaining one value per key or an absorbing conflict marker.
This is equivalent to the Boolean tests even with duplicates and an
unranked contradictory row. Keep the ordered top three, original byte
span, revision, normalized exact subject and relation, policy and clock
checks separately. A case-folded key is sufficient for candidate retrieval.
It is insufficient to release a claim. Absence of support yields null,
including for negative questions.

The [BCIR engine](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation)
uses the following alternatives. All begin with one protected hybrid
lookup per exact normalized pair. A single batch can share the result
between positive and negative questions.

| Plan | Verification after inference | Conflict decision |
| --- | --- | --- |
| scalar | Reissue lookup per supported question | Scan admitted facts per lookup |
| grouped | Reissue per parsed, supported key | Same scan |
| replay | Re-execute the original DER envelope per parsed, supported key | Same scan |
| indexed | Same fresh DER replay | Grouped support and conflict test |

Replaying a DER envelope recomputes authorization, the plan and scores.
The retained envelope saves one recording step. No authorization, answer,
admission or head state is saved for the next batch. Revocation during
inference stops delivery. The scalar to grouped comparison measures
verification reuse. Grouped to replay measures avoiding a second recording.
Replay to indexed isolates the grouped conflict test. Only this final
difference is evidence about the incremental effect of the support rewrite
on the full service. The three effects can interact.

## K_BCIR and a potential hardware experiment

Admissibility precedes price. The portable policy estimates loop work as
mn, hash work as m+n with min(m,n) temporary keys, and posting-product
work as 2(m+n) with min(m,n) temporary keys. Here m and n are distinct
key counts. The two active K_BCIR cost dimensions count operations and
slots. Unit weights are a reproducible prior. The measured size-only table
is an exploratory estimate of how much dispatch could help when match
position is unknown.

For a later native experiment, keep the scalar route as oracle. Compare
short linear scans against sorted intersection and compact posting probes
under controlled hit positions. Try vector equality plus mask reduction
only for Boolean outputs. For counts, prove a bound before using fixed-width
multiply and sum, otherwise widen or revert to the exact reference. A
separate conflict mask must range over the full authorized domain. Never
collapse rank, source pin or byte offsets. Measure loading and dispatch
as well as the inner loop on each host class. A Python crossover gives
no instruction-set threshold.
