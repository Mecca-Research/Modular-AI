#!/bin/bash
# Copy the size-ladder study (plans, scripts, probes, runs without weights) into the Modular-AI clone.
set -e
D="/home/claude/modular-ai/BCIR Model Training/size-ladder-2026-12-24"
mkdir -p "$D/scripts" "$D/probes" "$D/runs"
cp /home/claude/ladder/pub/size-ladder-plan-2026-12-24.md /home/claude/ladder/pub/kv-test-plan-2026-12-24.md "$D/"
for v in stage1_verdict k1_verdict stage2_verdict a6_verdict lookup_verdict triad_poisson_r0; do [ -f /home/claude/ladder/pub/$v.md ] && cp /home/claude/ladder/pub/$v.md "$D/"; done; true
cp /home/claude/ladder/scripts/*.py /home/claude/ladder/scripts/*.sh /home/claude/ladder/fdscan.c "$D/scripts/"
cp /home/claude/ladder/probe1.jsonl /home/claude/ladder/probe2.jsonl /home/claude/ladder/probe4.jsonl /home/claude/ladder/probe3.txt \
   /home/claude/ladder/kv_probe.jsonl /home/claude/ladder/budget_core.json /mnt/project-files/modular-ai/size-ladder-2026-12-24/host.txt "$D/probes/"
for sub in stage1 k1 stage2 a6 lookup; do
  [ -d /home/claude/ladder/$sub ] || continue
  (cd /home/claude/ladder/$sub && find . -type f \( -name '*.json' -o -name '*.log' \) ! -name '*.weights' -print0 | \
     while IFS= read -r -d '' f; do mkdir -p "$D/runs/$sub/$(dirname "$f")"; cp "$f" "$D/runs/$sub/$f"; done)
done
python3 /home/claude/ladder/scripts/aggregate.py /home/claude/ladder/stage1 > "$D/stage1_results.md"
[ -d /home/claude/ladder/k1 ] && ls /home/claude/ladder/k1/R* >/dev/null 2>&1 && python3 /home/claude/ladder/scripts/aggregate.py /home/claude/ladder/k1 > "$D/k1_results.md" || true
[ -d /home/claude/ladder/stage2 ] && python3 /home/claude/ladder/scripts/aggregate.py /home/claude/ladder/stage2 > "$D/stage2_results.md" || true
[ -d /home/claude/ladder/a6 ] && python3 /home/claude/ladder/scripts/aggregate.py /home/claude/ladder/a6 > "$D/a6_results.md" || true
[ -d /home/claude/ladder/lookup ] && python3 /home/claude/ladder/scripts/aggregate.py /home/claude/ladder/lookup > "$D/lookup_results.md" || true
cp /home/claude/ladder/decode_bench.c "$D/scripts/" 2>/dev/null || true
cp /home/claude/ladder/decode_bench_results.json /home/claude/ladder/decode_bench_triad_poisson.json "$D/probes/" 2>/dev/null || true
