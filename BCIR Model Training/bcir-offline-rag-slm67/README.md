# Offline retrieval and tabular Unicode alignment

The [BCIR implementation and protocol](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/aebf916bac8fc2688b28946ea445b9f423d2b3f7/training/tools/slm/SLM67_RESULTS.md)
ran on the [recorded CPU environment](environment.json). Everything below
uses synthetic data. All scripts run without live links or outside documents.
UC-8b remains frozen. The Greek arm tests queries and source bytes only.

## Changed facts with frozen weights

A 4→16→2 supervised reader trained on 256 English ASCII field pairs.
It ranks row support using four bigram similarities and copies one value
above its threshold. The verified path checks both normalized fields and
replays the protected lookup before delivery. No training examples use
the held-out subject strings, source paths or values.

Each language has two 48-row catalogs covering 16 entities across three
local source kinds. A correct switch needs both revisions right. The
reversed tuple is deliberately placed before the intended record to test
field order. The lexical baseline hashes terms. Dense projects character
bigrams. Both are order-insensitive. The structured encoding keeps
subject and relation in distinct halves. Hybrid sums structured and
dense distances.

| Language | Method | First / 32 | Top three / 32 | Raw switches / 16 | Verified switches / 16 | Median ms |
|---|---|---:|---:|---:|---:|---:|
| Latin | Lexical | 0 | 32 | 16 | 16 | 36.30 |
| Latin | Dense | 0 | 32 | 16 | 16 | 34.16 |
| Latin | Structured | 32 | 32 | 16 | 16 | 37.37 |
| Latin | Hybrid | 32 | 32 | 16 | 16 | 39.08 |
| Greek | Lexical | 0 | 28 | 14 | 14 | 38.05 |
| Greek | Dense | 0 | 32 | 16 | 16 | 38.74 |
| Greek | Structured | 32 | 32 | 16 | 16 | 39.03 |
| Greek | Hybrid | 32 | 32 | 16 | 16 | 42.38 |

The structured route is the simplest choice for these explicit queries.
Dense and lexical miss first place by construction. Greek subjects 02/12
and 05/15 also collide in the lexical projection. The weaker Greek lexical
result measures a bucket collision under these test conditions. It cannot
establish a general language deficit.

All 160 ungranted, stale and revoked requests yielded no answer or citation.
The no-evidence, byte-length-matched shuffled, wrong-subject, wrong-relation
and reversed-only panels produced no answer. Both readers changed correctly
for every pair with the right row first or last. No stale answers were observed.
In the eight controls an authorized pool is constructed before selecting
the evidence shown to the reader. Their timings include pool preparation.
Only the four retrieval arms represent actual top-three serving requests.

## SLM-7

Three seeds × three feature bindings × two supervision policies gave
18 fits of 64 updates. Each restored model and optimizer from step 32 and
matched the uninterrupted training trace and final parameter and moment
digests. The 512 training pairs and 128 held-out pairs use disjoint
scalars. Each seed repeats the same questions. The primary comparison
uses the joint orthographic compatibility and case label. The three
errors are mean absolute errors in the edit distances between complete
collation level sequences.

| Features | Teacher | Correct / 384 | L1 | L2 | L3 |
|---|---|---:|---:|---:|---:|
| Off | Off | 185 | 0.4847 | 0.5602 | 0.4748 |
| Off | On | 183 | 0.4857 | 0.5614 | 0.4677 |
| Shuffled | Off | 200 | 0.4999 | 0.5818 | 0.4872 |
| Shuffled | On | 196 | 0.5015 | 0.5785 | 0.4645 |
| True | Off | 382 | 0.2699 | 0.3625 | 0.4909 |
| True | On | 381 | 0.2654 | 0.3589 | 0.4876 |

The 3/3 standalone supervised routers each answered 128/128. Keep true
features without distillation as the control. Investigate tertiary
distance separately. The experiment measures bounded table tasks.
General language quality, production RAG and decoder promotion remain open.

## Contents and verification

- [Reader weights and training events](reader.json) and [aggregates](transfer.json).
- Twelve original TSV captures with CRLF preserved. Each citation names
  a revision, content SHA-256 and zero-based half-open byte interval.
- [Latin cases](Latin-cases.json), [Greek cases](Greek-cases.json),
  [Latin denials](Latin-denials.json) and [Greek denials](Greek-denials.json).
  The cases include raw scores, outputs, authorization generation and
  replayed DER digest. The deterministic replay regenerates the envelopes.
- [Targets](prealign/targets.json), [summary](prealign/summary.json),
  18 per-run reports with ledgers, traces and predictions, three router
  reports and 21 final safetensors files. Restore tests use in-memory
  midpoint snapshots. The archived weights are final inference states.
- [Manifest](manifest.json) and [offline inventory check](verify.py).

Run `python3 -B verify.py` from this directory. Set `STUDY` to its absolute
path. From BCIR at `aebf916bac8fc2688b28946ea445b9f423d2b3f7` with the recorded CPU dependencies, run

```sh
export PYTHONPATH=.:training/tools OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
python3 training/tools/slm/verify_transfer.py "$STUDY"
python3 training/tools/slm/transfer.py /tmp/slm67
python3 training/tools/slm/prealign.py /tmp/slm67/prealign
```

The first command checks the reader, regenerated records, spans, scores,
decisions, final checkpoint predictions, target set and ledger digests.
The last two commands refit from scratch. Use the recorded hardware and
software for exact floating-point replay. Time and memory are observations.
