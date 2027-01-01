# Reproduce the coding and Unicode jobs

The [workflow](../.github/workflows/ci.yml) pins the exact BCIR toolkit.
Use a **disposable** BCIR checkout at that revision. Keep this sparse data
checkout at `../data` relative to it. All commands below run from BCIR.
Python 3.12 and 3.15, a C/C++ compiler and CMake cover most gates. The
workflow specifies the additional pinned Torch, LLVM and MLIR dependencies.

```sh
python3 ../data/warehouse/check.py
python3 database/warehouse.py install build/all --local ../data/warehouse/v1 --mode pretrained
python3 database/warehouse.py verify build/all
python3.15 database/python_ucd.py --sources build/all/sources --profile hangul-storage-v1 --output build/py
diff -r build/py build/all/catalog
python3 database/assemble.py ../data/coding --stage
python3 training/tools/verify_langref.py
python3 training/tools/verify_database.py --require-native
python3 training/tools/unicode/verify_unicode.py
python3 training/tools/unicode/verify_native.py
python3 training/tools/verify_ml_components.py --require-torch
BCIR_TRAIN_RECIPE=../data/ci/corpus.json bash tools/models/train_rail.sh build/coding 200
python3 ../data/ci/coverage.py build/coding/corpus.json
git diff --exit-code
```

Assembly refuses an existing training directory and overlapping files.
It copies the engine and data into the original relative layout. The
`--stage` option adds these files to the **temporary** Git index so
checks using tracked file inventories work correctly. Discard this
checkout after testing. Never commit the assembled tree to BCIR.

The portable gates cover Linux, Windows and native ARM. The separate
LLVM jobs test the compiler corpus on 18 and 23, and MLIR grading runs
on 22 and 23. The [fault tables](faults/) specify additional targeted
checks for changes to a gate. Run the relevant cases when editing that gate.
For a coordinated update, publish the data first, update BCIR's release
pin, then point the single `toolkit` checkout in the workflow at the
tested BCIR commit. Updating the model alone need not change the catalog.

The migration audit compares each original BCIR blob to the imported coding
tree before later verifier changes. In shallow checkouts, fetch the import
commit first. From the warehouse root run the following commands.

```sh
git fetch --no-tags --depth=1 --filter=blob:none origin 294bdc305271679f75a09bd97d31edf1c0bceb35
python3 warehouse/check.py --migration
```
