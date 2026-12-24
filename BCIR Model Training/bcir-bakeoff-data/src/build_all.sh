#!/usr/bin/env bash
# Build the BCIR architecture bake-off data from scratch, identically on any x86-64 or ARM Linux
# host with gcc (C11), Python 3.10+, numpy, pyarrow, git and curl.
#
#   bash build_all.sh DATA_DIR [STAGE...]
#
# Stages, in order (default: all): tools recall curated wiki tokenizer shards mix probes recallbpe manifest
# Only the wiki stage needs the network beyond GitHub (it downloads from huggingface.co).
#
# Environment:
#   BCIR_DIR, MAI_DIR   checkouts of Mecca-Research/Binary-Correspondence-Intermediate-Representation
#                       and Mecca-Research/Modular-AI; cloned at the pinned commits if unset
#   MIX_TOKENS          training stream length (default 500000000, enough for R3)
#   WIKI_RATE           share of Wikipedia articles sampled for training (default 0.09)
#   WIKI_REVISION       wikimedia/wikipedia commit to rebuild exactly (default: the newest, recorded)
#   THREADS             encoder threads (default 4)
set -euo pipefail

DATA=$(realpath -m "${1:?usage: build_all.sh DATA_DIR [STAGE...]}"); shift || true
STAGES=${*:-"tools recall curated wiki tokenizer shards mix probes recallbpe manifest"}
SRC=$(cd "$(dirname "$0")" && pwd)
BCIR_COMMIT=1d579eb52679bd564de58e2d1069f213ae4e3906
MAI_COMMIT=6c5218f19ad7989eeffaa4f4cfc5dcaab7c6e842
EVAL_SEED=20261215
R0_SEEDS="101 202 303"
MIX_TOKENS=${MIX_TOKENS:-500000000}
WIKI_RATE=${WIKI_RATE:-0.09}
THREADS=${THREADS:-4}
WORK="$DATA/.work"
mkdir -p "$DATA" "$WORK/bin"
PY="python3 -I"

has() { [[ " $STAGES " == *" $1 "* ]]; }
say() { printf '\n== %s ==\n' "$*"; }

checkout() { # dir repo commit [sparse patterns...]
  local dir=$1 repo=$2 commit=$3; shift 3
  if [ ! -d "$dir/.git" ]; then
    git init -q "$dir"
    git -C "$dir" remote add origin "https://github.com/$repo.git"
    if [ $# -gt 0 ]; then
      git -C "$dir" config core.sparseCheckout true
      printf '%s\n' "$@" > "$dir/.git/info/sparse-checkout"
    fi
    git -C "$dir" fetch -q --depth 1 --filter=blob:none origin "$commit"
    git -C "$dir" checkout -q FETCH_HEAD
  fi
  [ "$(git -C "$dir" rev-parse HEAD)" = "$commit" ] || echo "note: $dir is at $(git -C "$dir" rev-parse HEAD), pinned $commit" >&2
}

BCIR_DIR=${BCIR_DIR:-$WORK/bcir}
MAI_DIR=${MAI_DIR:-$WORK/modular-ai}
need_repos() {
  checkout "$BCIR_DIR" Mecca-Research/Binary-Correspondence-Intermediate-Representation "$BCIR_COMMIT" \
    "/runtime/c/" "/docs/" "/training/"
  checkout "$MAI_DIR" Mecca-Research/Modular-AI "$MAI_COMMIT" "/GPT Data/*.md"
}

if has tools; then
  say tools
  need_repos
  R="$BCIR_DIR/runtime/c"
  CF="-std=c11 -O2 -Wall -Wextra -Werror"
  gcc $CF -o "$WORK/bin/recall_gen" "$SRC/recall_gen.c"
  gcc $CF -o "$WORK/bin/bpe_train" "$SRC/bpe_train.c"
  gcc $CF -pthread -I"$R" -o "$WORK/bin/encode_shards" "$SRC/encode_shards.c" "$SRC/crc32_shim.c" \
      "$R/bcir_bpe.c" "$R/bcir_jer.c" "$R/bcir_sha256.c"
fi
B="$WORK/bin"

if has recall; then
  say "recall tests (synthetic vocab 512)"
  mkdir -p "$DATA/recall/eval" "$DATA/recall/r0_train"
  "$B/recall_gen" suite "$DATA/recall/eval" "$EVAL_SEED" 1000
  for s in $R0_SEEDS; do "$B/recall_gen" train 256 5000000 "$s" "$DATA/recall/r0_train/r0_train_T256_s$s.rcl"; done
  $PY "$SRC/rcl.py" check "$DATA"/recall/eval/*.rcl "$DATA"/recall/r0_train/*.rcl > "$DATA/recall/check.txt"
  $PY "$SRC/rcl.py" overlap "$DATA"/recall/r0_train/*.rcl -- "$DATA"/recall/eval/*.rcl >> "$DATA/recall/check.txt"
  tail -3 "$DATA/recall/check.txt"
fi

if has curated; then
  say "curated corpus"
  need_repos
  $PY "$SRC/build_curated.py" --bcir "$BCIR_DIR" --mai "$MAI_DIR" --out "$DATA/curated" > /dev/null
  cat "$DATA/curated/curated_summary.json"
fi

if has wiki; then
  say "Wikipedia sample and WikiText-103 test (huggingface.co)"
  $PY "$SRC/build_wiki.py" --out "$DATA/wiki" --rate "$WIKI_RATE" ${WIKI_REVISION:+--revision "$WIKI_REVISION"}
  rm -rf "$DATA/wiki/raw"
fi

if has tokenizer; then
  say "tokenizer (BPE 8192 on an 80/20 sample)"
  mkdir -p "$DATA/tokenizer"
  $PY "$SRC/make_sample.py" --wiki "$DATA/wiki/wiki_train.txt" --curated "$DATA/curated/curated_train.txt" \
      --out "$WORK/tok_sample.txt" --mb 200 > "$DATA/tokenizer/sample.json"
  "$B/bpe_train" "$WORK/tok_sample.txt" 8192 "$DATA/tokenizer/tokenizer.json" > "$DATA/tokenizer/train_stats.json"
  $PY -c 'import json,sys; d={"sample":json.load(open(sys.argv[1])),"training":json.load(open(sys.argv[2]))}; open(sys.argv[3],"w").write(json.dumps(d,indent=1)+"\n")' \
      "$DATA/tokenizer/sample.json" "$DATA/tokenizer/train_stats.json" "$DATA/tokenizer/tokenizer_stats.json"
  rm -f "$DATA/tokenizer/sample.json" "$DATA/tokenizer/train_stats.json" "$WORK/tok_sample.txt"
fi

if has shards; then
  say "encode shards"
  mkdir -p "$DATA/shards"
  T="$DATA/tokenizer/tokenizer.json"
  for x in wiki/wiki_train wiki/wiki_heldout curated/curated_train curated/curated_heldout wiki/wikitext103_test; do
    "$B/encode_shards" "$T" "$DATA/$x.txt" "$DATA/shards/$(basename "$x")" "$THREADS" | tee "$DATA/shards/$(basename "$x").json"
  done
fi

if has mix; then
  say "80/20 training stream and seed orders"
  $PY "$SRC/build_mix.py" --wiki "$DATA/shards/wiki_train" --curated "$DATA/shards/curated_train" \
      --out "$DATA/mix" --tokens "$MIX_TOKENS" > /dev/null
  cat "$DATA/mix/mix_summary.json"
fi

if has probes; then
  say "fact probe"
  $PY "$SRC/build_fact_probe.py" --train "$DATA/wiki/wiki_train.txt" --heldout "$DATA/wiki/wiki_heldout.txt" --out "$DATA/probes"
fi

if has recallbpe; then
  say "recall tests in BPE ids"
  $PY "$SRC/rcl_to_bpe.py" "$DATA/tokenizer/tokenizer.json" "$DATA/recall/bpe" "$DATA"/recall/eval/*.rcl
fi

if has manifest; then
  say manifest
  mkdir -p "$DATA/src"
  cp "$SRC"/*.c "$SRC"/*.py "$SRC"/*.sh "$DATA/src/" 2>/dev/null || true
  [ -f "$SRC/README.md" ] && cp "$SRC/README.md" "$DATA/README.md"
  $PY "$SRC/manifest.py" "$DATA"
fi
