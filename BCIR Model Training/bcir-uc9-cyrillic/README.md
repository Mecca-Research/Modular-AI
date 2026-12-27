# UC-9 Cyrillic transfer and passage evidence

This directory contains a CPU replay of the [BCIR Cyrillic experiment](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/366a68c39986f2de1bda4265389127f05b8be475/training/tools/slm/UC9_CYRILLIC.md).
It extends the [Greek study](../bcir-uc9-greek-transfer/README.md) with
two more question panels and Russian and Ukrainian prose. All profiles
use the same [offline reader](../bcir-offline-rag-slm67/reader.json).
No parameters were trained.

## What changed

| Measure | Latin | Latin + Greek | Latin + Greek + Cyrillic |
|---|---:|---:|---:|
| Character records | 2,285 | 2,802 | 3,308 |
| Scalar vocabulary IDs | 2,444 | 2,971 | 3,485 |
| DER bytes | 287,673 | 361,031 | 428,074 |
| Fully covered Latin queries | 16 | 16 | 16 |
| Fully covered Greek queries | 0 | 16 | 16 |
| Fully covered Cyrillic queries | 0 | 0 | 16 |
| Fully covered mixed-script queries | 0 | 0 | 16 |

The six new blocks contribute 504 primary Cyrillic characters and two
inherited combining marks. Four other primary Cyrillic characters are
in blocks outside this profile. The new catalog can support record
features for all four panels. The frozen reader already had access to
UTF-8 text, so its rankings, scores, decisions and cited spans stayed
fixed across generations.

| Retrieval method | Latin | Greek | Cyrillic | Mixed |
|---|---:|---:|---:|---:|
| Lexical | 16/16 | 14/16 | 14/16 | 15/16 |
| Character bigrams | 16/16 | 16/16 | 16/16 | 16/16 |
| Structured | 16/16 | 16/16 | 16/16 | 16/16 |
| Structured plus bigrams | 16/16 | 16/16 | 16/16 | 16/16 |

Each entry counts questions answered correctly on both versions, with
different values. The raw and verified counts agree across all profiles.
A correct switch can still rely on reranking. On Cyrillic questions the
structured and hybrid searches ranked the evidence first 32/32 times.
Bigrams placed it second on every read. These small constructed examples
do not establish a general retrieval advantage.

Each of the three passage methods cited all 16 supported Russian and
Ukrainian notice answers, flagged all four ambiguities and abstained on
all ten unsupported cases per profile. All four changed facts switched.
The original 223 technical passages remained a harder control. Hybrid
retrieved the target in the first three candidates for 12/12 questions
and released nine correct citations, with three abstentions.

## Reading the evidence

[The summary](results/summary.json) links the measured catalogs, model
digest, segmentation, SLM-7 tables, SLM-5 projection and transfer results.
Each profile has 2,320 outcomes, including 490 denials. All 1,470 denials
across the three generations withheld the answer and citation. The
three profiles repeat the same probes.

- [Latin](results/latin-v5), [Greek](results/latin-greek-v1) and
  [Cyrillic](results/latin-greek-cyrillic-v1) each contain the following.
  - `transfer/` holds 24 raw captures, per-case scores, evidence ranks,
    byte citations, DER envelope digests, 1,536 decisions across 12 arms
    and 320 denials. It includes the tokenizer and derived feature tensors.
  - `passages/` contains the earlier technical and bilingual controls
    with 204 queries and 95 denials. The three technical source digests
    are in its summary.
  - `cyrillic/` contains two revisions of file, download and saved-link
    notices with 90 queries and 75 denials. These are offline fixtures.
- [The environment](environment.json) records the VM and dependency
  versions. [The native receipt](native-receipt.json) and
  [native output](native-check.txt) cover the C/C++ build and parity checks.
- [CPU replay](cpu-replay.json) lists the changed score elements
  between default MKL dispatch and compatibility mode on the first
  profile. The default run differed in 32 of the historical Greek
  shuffled controls and none of the Latin controls. In the new panels
  it differed from compatibility mode in 42 Cyrillic and 64 mixed cases.
  No decision, rank or citation changed. Compatibility mode reproduced
  the prior AMD reader scores exactly on this Intel guest. There is no
  tolerance in the comparison.

## Verification and replay

From here, run `python3 verify.py` using the standard library. The
[manifest](manifest.json) covers every archived file except itself.
When the earlier study directories are present, the verifier also
checks their pinned manifests and compares the historical controls.
Supply `--bcir` for source-byte verification of the three technical
documents.

For full reproduction, check out BCIR at `366a68c39986f2de1bda4265389127f05b8be475`. Keep the two
earlier studies beside this directory and use the CPU packages in
[environment.json](environment.json). Start here with BCIR checked out
beside Modular-AI. Choose an unused output path.

```sh
HERE="$PWD"
BCIR="$(cd ../../../Binary-Correspondence-Intermediate-Representation && pwd)"
OUT="$BCIR/build/cyrillic-repeat"
cd "$BCIR"
MKL_CBWR=COMPATIBLE OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  PYTHONPATH=.:training/tools python3 training/tools/slm/cyrillic_transfer.py \
  "$HERE/.." "$OUT"
python3 "$HERE/verify.py" --bcir "$BCIR" --replay "$OUT"
```

Replay compares the entire file set. It excludes elapsed times and
peak RSS from JSON comparisons and checks all non-JSON bytes exactly.
Report timings as indicative on this guest. Preserve these controls for
UC-9 Armenian.
