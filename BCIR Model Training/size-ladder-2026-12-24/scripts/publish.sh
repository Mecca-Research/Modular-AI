#!/bin/bash
# Refresh both draft PRs with the runs that have landed (BCIR page tables; Modular-AI records).
set -e
# PR 861 is edited in the merge worktree; the main clone stays frozen at fac26cbd for the running drivers
B=/home/claude/wt861
python3 /home/claude/ladder/scripts/bcir_doc.py "$B/docs/research/BCIR_SIZE_LADDER_2026-12-24.md"
cd "$B"; python3 tools/docs/gen_status.py > docs/STATUS.md  # keep the Docs governance check current
if ! git diff --quiet; then git add docs/research/BCIR_SIZE_LADDER_2026-12-24.md docs/STATUS.md
  git -c user.name=Claude -c user.email=noreply@anthropic.com commit -q -m "docs: size ladder, results as of $(date -u +%H:%M) UTC

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"; git push -q origin HEAD:claude/size-ladder-results-2; echo bcir pushed; fi
bash /home/claude/ladder/scripts/mai_sync.sh
cd /home/claude/mai2; git checkout -q -B claude/size-ladder-results-2; git add "BCIR Model Training/size-ladder-2026-12-24"
if ! git diff --cached --quiet; then git -c user.name=Claude -c user.email=noreply@anthropic.com commit -q -m "Size ladder: runs as of $(date -u +%H:%M) UTC

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"; git push -q -u origin claude/size-ladder-results-2; echo mai pushed; fi
