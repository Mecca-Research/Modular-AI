# Modular AI

This repository stores datasets, training sessions, evaluation records and
deployable data for [BCIR](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation).
Use a selective download when you only need a model, a script or one study.

| Area | Contents |
| --- | --- |
| [Warehouse releases](warehouse/) | Size guide, pinned Unicode source bundles, catalogs and trained fits |
| [Unicode Language Processing](BCIR%20Model%20Training/Unicode%20Language%20Processing/) | Unicode studies, UC-9 sessions, related lookup experiments and checkpoints |
| [Other BCIR studies](BCIR%20Model%20Training/) | Architecture, hardware, performance and other model experiments |
| [Coding](coding/) | Compiler lessons, training data, Unicode source files, validation and grading |
| [GPT Data / 3.5 Data](GPT%20Data/3.5%20Data/) | Original text files formerly at the repository root |
| [CI and reproduction](ci/) | How to assemble the laboratory and run its checks |

From a BCIR checkout, install the current pinned catalog and aligned fit with
`python3 database/warehouse.py install build/local`. Add `--latest` to
select compatible model updates from main. For a single study, use
`python3 database/warehouse.py folder ../study "BCIR Model Training/Unicode Language Processing/bcir-uc9-hangul"`.
See [the toolkit guide](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/tree/main/database)
for local media, direct Unicode.org rebuilds, offline verification and custom training.

## Working with the archives

Paths inside historical evidence describe the checkout used for that experiment.
The [relocation ledger](warehouse/relocation.json) maps the original names to
their new locations. It records Git object IDs for entire study trees and the
20 legacy texts. The original root PDF and Notes folder remain where they were.
The [BCIR import ledger](warehouse/import.json) identifies the original source
revision and each file's new owner. The corpus retains the BCIR
[license](coding/LICENSE-BCIR) and upstream Unicode notices. Check the
applicable terms for each collection before redistributing data.

For the coding corpus, read paths beginning with `training/` relative to
the [assembled laboratory](ci/). Its verifier scripts and historical paths are
preserved so old experiments can be replayed. New runtime and database
mechanisms belong in BCIR. Add new source snapshots, experimental outputs,
provenance and associated data checks here.
