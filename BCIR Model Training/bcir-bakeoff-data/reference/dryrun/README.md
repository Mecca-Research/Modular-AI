# Dry run (not training data)

End-to-end test of every stage on this host, with WikiText-2 standing in for the Wikipedia
download (huggingface.co was not reachable from the build host on 2026-12-15). Tokenizer stats,
shard counts, a 3M-token mix and the manifest checks are here only to show the pipeline works:
all checks passed, every document round-tripped through BCIR's own encoder and decoder, and the
results were identical with 1 or 4 encoder threads and across two tokenizer training runs.
Rebuild the real data with `bash src/build_all.sh DATA_DIR` on a host that can reach huggingface.co.
