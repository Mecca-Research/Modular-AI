# Unicode 17 portable baseline across 24 profiles

The portable path delivered **2.48× warm retrieval throughput in both trials** and
**2.87–2.88× median paired byte-to-ID speedup** on one Linux x86-64 host. These are
separate workloads. Both traversals reproduced the same decisions, citations,
denials, token IDs and projection rankings. No training, threshold, precision,
kernel or dispatch changes entered this comparison.

- [Protocol and acceptance criteria](PROTOCOL.md)
- [Per-profile results](profiles.csv) and [aggregate results by mode](summary.json)
- [Forward traces](forward) and [reverse traces](reverse)
- [Initial allocation study](initial) and [BCIR implementation](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/commit/3951ab4cae47da0e248b4518721399ebbd2ee0f2)

## Accuracy before speed

Each traversal contains 47 profile and language combinations, each with 16
questions, two content revisions and four retrieval modes. The common Korean
panel and the profile's own panel overlap on 128 Hangul decisions. Counting
those once gives 6,016 decisions. The reverse traversal repeats the same cases.

| Panel | Decisions | Correct proposals | Correct releases | Abstentions | Wrong releases |
| --- | ---: | ---: | ---: | ---: | ---: |
| Own language | 3,072 | 2,958 | 3,022 | 50 | 0 |
| Common Korean | 3,072 | 2,928 | 2,928 | 144 | 0 |
| Combined, overlap removed | 6,016 | 5,764 | 5,828 | 188 | 0 |

Verified coverage was **96.875%** in both implementations. The lexical path
abstained on 188 of 1,504 decisions. Dense, structured and hybrid each released
1,504 correct answers. A separate depth-four diagnostic recovered 150 tied
cases across Malayalam, Sinhala and Hangul. Keep top three for the baseline.
In the district challenge the reader accepted 16 of 32 incorrect relations.
Verification blocked all 32 and admitted all 32 positive controls. These
controlled tasks measure retrieval and verification. They cannot measure
reading age or open-domain comprehension.

- Compared 94 batches of 64 requests and 6,016 repeated hits with solo receipts.
  Checked price, plan and proof fields, revised answers and zero stale epoch
  hits. All 3,760 denial cases held on both paths.
- Rebound all 24 scalar vocabularies and signed Q8 projections. Compared exact
  Q15 top tens, ties and the frozen FP32 reader. The rounded district scores
  use the tolerance in the protocol.
- Matched 2,160 admitted captures (1,309,116 bytes and 700,484 IDs) and 1,728
  expected out-of-inventory refusals. Rechecked invalid UTF-8, source spans,
  boundary cuts and 11,172 modern Hangul syllables in three forms.

## Paired service times

Latency columns show p50 / p95 / p99 in milliseconds, using nearest rank.
Rates use total measured time for each path. The first call uses a fresh
endpoint against a resident publication and weights. OS caches were uncontrolled.
The warm series includes the initial use of each resident endpoint. Text
timings include strict decoding, normalization, admission and ID validation.
Only admitted captures contribute to the text rate.

| Trial | Workload | Pairs | Reference ms | Portable ms | Reference rate | Portable rate | Gain |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| forward | Warm | 6,016 | 24.708 / 30.692 / 34.499 | 9.495 / 12.032 / 13.918 | 41.43/s | 102.60/s | 2.48× |
| forward | First call | 376 | 25.277 / 31.467 / 38.891 | 10.562 / 13.499 / 17.465 | 40.80/s | 92.02/s | 2.26× |
| forward | Own language | 3,072 | 25.410 / 30.860 / 34.580 | 9.652 / 12.187 / 14.272 | 41.08/s | 100.70/s | 2.45× |
| forward | Common Korean | 3,072 | 24.365 / 30.548 / 34.425 | 9.307 / 11.825 / 13.918 | 41.74/s | 104.52/s | 2.50× |
| forward | Text | 2,160 | 0.444 / 1.109 / 2.876 | 0.142 / 0.366 / 0.575 | 1.048 MB/s | 3.023 MB/s | 2.88× |
| reverse | Warm | 6,016 | 25.305 / 31.103 / 37.922 | 9.512 / 12.174 / 16.053 | 41.08/s | 101.89/s | 2.48× |
| reverse | First call | 376 | 25.751 / 30.724 / 35.351 | 10.513 / 13.169 / 16.488 | 40.78/s | 92.85/s | 2.28× |
| reverse | Own language | 3,072 | 25.611 / 31.134 / 39.361 | 9.623 / 12.321 / 15.519 | 40.83/s | 100.55/s | 2.46× |
| reverse | Common Korean | 3,072 | 24.931 / 31.051 / 37.537 | 9.340 / 11.978 / 16.327 | 41.37/s | 103.42/s | 2.50× |
| reverse | Text | 2,160 | 0.440 / 1.003 / 1.300 | 0.139 / 0.348 / 0.444 | 0.960 MB/s | 3.296 MB/s | 3.43× |

| Trial | Panel | Higher throughput | Lower p99 | Min gain | Max gain |
| --- | --- | ---: | ---: | ---: | ---: |
| forward | common | 24/24 | 24/24 | 2.43× (Odia) | 2.55× |
| forward | own | 24/24 | 24/24 | 2.37× (Sinhala) | 2.55× |
| forward | text | 24/24 | 24/24 | 2.23× (Latin) | 3.13× |
| reverse | common | 24/24 | 24/24 | 2.34× (Greek) | 2.55× |
| reverse | own | 24/24 | 24/24 | 2.37× (Sinhala) | 2.53× |
| reverse | text | 24/24 | 23/24 | 2.60× (Latin) | 12.09× |

Two slow reference calls in the reverse run deserve attention. The same
Arabic source took 118.64 ms on Devanagari and 104.16 ms on Bengali.
They raise the aggregate text gain to 3.43×. Both are kept in the traces.
Use the paired text medians above when planning. Hangul was the one text
p99 regression in the reverse run, from 1.173 ms to 1.349 ms across 162
captures. Check that tail across more repetitions before selecting a kernel.

The table below counts slower individual observations even when a profile
improves overall. Stage medians are independent and need not add to the total.
Catalog open and combined profile binding, including projection checks, are
one-time setup measurements outside the request timer.

| Trial | Portable lookup p50 ms | Reader p50 ms | Release p50 ms | Slower requests | Slower texts | Catalog ms | Bind all ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| forward | 3.361 | 0.400 | 5.653 | 1/6,016 | 28/2,160 | 13612.1 | 4770.3 |
| reverse | 3.372 | 0.401 | 5.655 | 2/6,016 | 9/2,160 | 13493.0 | 5610.6 |

## Memory and controls

The [initial implementation](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/commit/761321222d683d18109b95946a43634224672de5)
replayed the journal for the reference path and reused one verified derivation
for the portable path. Both requested the full journal limit on each read.
The final pair sizes each read from the opened file on **both** paths and
checks length and digest. Authorization, revocation and final row validation
run on each request. The scalar shortcut only applies to complete prefix-only
vocabularies. Learned merges keep the ranked encoder.

The following pairs show reference / portable median traced bytes for 94
fresh hybrid requests measured separately from timing. Retained bytes are
live Python allocations immediately after the call. The registry trades some
retained space for less replay. Each scalar dictionary also occupies
51,968 to 415,152 bytes shallow, excluding keys and values.
The whole-process high-water mark includes Torch, all evidence buffers and
both paths. A reduction in temporary allocation does not imply the same
reduction in resident memory.

| Stage | Trial | Peak bytes | Retained bytes | Process peak MiB | Warm gain |
| --- | --- | ---: | ---: | ---: | ---: |
| Initial | forward | 16,822,917 / 16,847,479 | 13,699 / 39,109.5 | 408.4 | 2.49× |
| Initial | reverse | 16,822,782.5 / 16,846,939 | 13,555 / 38,941 | 407.8 | 2.48× |
| Sized read | forward | 111,770 / 125,879 | 13,661 / 39,107 | 407.4 | 2.48× |
| Sized read | reverse | 110,927 / 125,419 | 13,814 / 38,862 | 410.6 | 2.48× |

## Reproduce

Use a disposable BCIR checkout at `3951ab4cae47da0e248b4518721399ebbd2ee0f2`.
Set DATA to the absolute path of this Modular AI checkout. A sparse checkout
needs `warehouse`, `coding` and the three study directories
`bcir-portable-unicode`, `bcir-uc9-hangul` and `bcir-offline-rag-slm67`
under `BCIR Model Training/Unicode Language Processing`.
From the BCIR root, audit the artifacts and run scalar parity without Torch.

```sh
DATA=/absolute/path/to/Modular-AI
STUDIES="$DATA/BCIR Model Training/Unicode Language Processing"
ST="$STUDIES/bcir-portable-unicode"
python3 database/warehouse.py install build/full --mode pretrained --local "$DATA/warehouse/v1"
python3 database/warehouse.py verify build/full
python3 "$ST/verify.py" "$ST/initial"
python3 "$ST/verify.py" --baseline "$ST/initial/summary.json"
python3 "$ST/check_profiles.py" build/full/catalog
```

For a fresh timed run use CPython 3.12.14 and CPU Torch 2.8.0 with NumPy.
The archived host is an Intel Xeon Platinum 8573C. Torch reported AVX512
capability. The trial uses one thread and no BCIR native kernels. See each
`run.json` for compiler, CPU flags, affinity, input identities and hashes.
Run the following in the same shell with an unused output directory.

```sh
python3 database/assemble.py "$DATA/coding" --stage
export MKL_CBWR=COMPATIBLE OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
export PYTHONPATH=.:training/tools:training/tools/slm:training/tools/unicode
python3 "$ST/run.py" "$STUDIES" build/full/catalog build/replay/forward
python3 "$ST/run.py" "$STUDIES" build/full/catalog build/replay/reverse --reverse
python3 "$ST/verify.py" build/replay --write --baseline "$ST/summary.json"
```

CI audits trace completeness, hashes, arithmetic, repeated outcomes and all
24 rebuilt scalar vocabularies. It does not gate on shared-runner timings.
Future kernel comparisons should keep these inputs, check signatures first
and collect their own host-specific performance distributions.
