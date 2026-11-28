---
name: pr-shepherd
description: >-
  Audit open bounty PRs for CI failures, merge conflicts, and maintainer review
  feedback, sync outcomes to the ledger, and address routine technical fixes
  inside the isolated Docker sandbox.
---

# PR Shepherd (Post-PR CI & Review Loop)

Use this skill whenever `DASHBOARD.md` or `python cli.py status` shows `open` PRs in `pr_submissions` or before taking on new bounties.

## 1. Audit Every Open PR
1. Inspect each `open` PR via the GitHub MCP server (or read-only `GitHubClient` REST API calls when Docker/MCP is offline):
   - PR `state`, `merged`, `mergeable_state` (`clean`, `behind`, `dirty`, `unstable`)
   - Check runs / GitHub Actions conclusions
   - Issue comments and formal review comments
2. Never trust PR status in `data/ledger.db` without checking live GitHub state first.

## 2. Sync Closed or Merged Outcomes
1. If merged: run `python cli.py record-outcome <pr_id> merged --payout-usd <amount>`.
2. If closed without merge: run `python cli.py record-outcome <pr_id> closed_without_merge` (add `--complaint` if a maintainer raised an AI or code-quality complaint, which trips the circuit breaker).

## 3. Address Routine Technical Feedback & Conflicts
1. If a PR has failing CI checks, lint/formatting issues, missing edge-case tests, or `behind`/`dirty` merge state:
   - Verify Docker Desktop is running (`python cli.py sandbox-check`).
   - Reproduce and fix the issue inside `DockerSandbox` (`--network=none` for tests).
   - Re-run `bounty-reviewer` and `python cli.py gate-check <owner/repo> <issue_number>` before pushing any branch update.
2. **Escalate to the user** for any personal, architectural, or ambiguous maintainer questions, or if a repo has `policy_status = banned` or `NEEDS_HUMAN_APPROVAL`.
