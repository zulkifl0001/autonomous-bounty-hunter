---
name: bounty-cycle
description: >-
  Run the hourly autonomous open-source bounty hunting coordinator cycle:
  scout Phase 1 boards, triage by expected value, monitor open PRs for reviews,
  dispatch up to 2 worker agents, and refresh DASHBOARD.md.
---

# Bounty Cycle (Coordinator Runbook)

Use this skill on each hourly `/schedule` cycle or manual bounty hunt run.

## 1. Check System Health & Circuit Breaker
1. Run `python cli.py status` and `python cli.py sandbox-check`.
2. If the circuit breaker is **TRIPPED**, STOP immediately and report the reason to the user. Do not dispatch workers or touch GitHub.
3. If Docker daemon is offline, you may still run read-only `scout` and `triage`, then pause before dispatching build workers and ask the user to start Docker Desktop.

## 2. Scout & Triage Phase 1 Feeds
1. Run `python cli.py scout --per-query 12`.
2. Run `python cli.py triage --enrich-top 8`.
3. Inspect `DASHBOARD.md` (updated automatically) for top Expected-Value opportunities (`policy_status != banned`, `competing_prs == 0`).

## 3. Monitor Open PRs & Reviews
1. Check any `open` PRs listed in `python cli.py status` / `DASHBOARD.md` via the GitHub MCP server.
2. Update outcomes with `python cli.py record-outcome <pr_id> merged --payout-usd <amount>` or `closed_without_merge` (pass `--complaint` if a maintainer raised an AI/quality complaint).
3. If an open PR has technical review feedback (lint, failing check, edge-case test), dispatch `bounty-builder` + `bounty-reviewer` to address it before taking new bounties.

## 4. Dispatch Workers (Max 2 Active)
1. Respect `max_concurrent_bounties = 2` and `max_prs_per_24h = 3`.
2. Lock selected candidate(s) with `python cli.py mark-active <repo> <issue_number>`.
3. Dispatch a `bounty-builder` worker for each locked bounty (isolated `sandbox_runs/` workdir) followed by `bounty-reviewer`.
4. Before any GitHub comment or PR creation, always execute `python cli.py gate-check <repo> <issue_number>`.
   - During graduated autonomy (first 3 PRs), present the ready-to-submit diff, test proof, and drafted PR description to the user and wait for approval.
