#!/usr/bin/env python3
"""Shorter stage 2 (user's pick, 2026-12-27): MGWG against B0 on language rung L2 (13.3M, 60M tokens),
seeds 101, 202, 303, both at lr 2e-3 (B0's 4.4M best and in both arms' stage 2 sweep lists).
Runs alternate arms so a partial result is still a paired comparison. Resumable via stage2.lm."""
import sys; sys.path.insert(0, "/home/claude/ladder/scripts")
import stage2 as s
s.log("short2 start")
for seed in (101, 202, 303):
    for arm in ("MGWG", "B0"):
        s.lm(arm, seed, 0.002)
s.log("short2 done")
