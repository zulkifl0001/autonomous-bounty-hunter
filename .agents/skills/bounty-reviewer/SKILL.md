---
name: bounty-reviewer
description: >-
  Adversarially audit a candidate bounty PR diff, test proof, AI policy
  compliance, and submission safety gates before any GitHub write occurs.
---

# Bounty Reviewer (Adversarial QA Runbook)

Use this skill after `bounty-builder` completes a candidate fix and before touching GitHub.

## Audit Checklist
1. **Correctness & Scope:** Verify every changed line is strictly necessary for the issue. Reject broad refactors, speculative edits, or missing edge-case coverage.
2. **Test Proof:** Confirm the builder actually ran tests in the offline Docker sandbox (`--network=none`) *after* the final edit and observed all tests passing with no skipped/relaxed assertions.
3. **Zero AI Slop:** Check that comments, docstrings, variable names, and PR descriptions match the repo's natural tone. No filler prose or fabricated claims.
4. **AI Policy & Template Check:**
   - Re-verify `policy_status != banned`.
   - If `pr_template_has_ai_question` or `policy_status == disclose`, ensure every template checkbox and AI disclosure field is answered accurately and truthfully.
   - If `policy_status == neutral`, keep the PR description concise and focused on root cause + verification.
5. **Hard Gate Verification:** Run `python cli.py gate-check <owner/repo> <issue_number>`.
   - Exit `0`: Cleared for autonomous submission via `python cli.py submit-pr` (or GitHub MCP + `record-pr` afterward).
   - Exit `2` (`NEEDS_HUMAN_APPROVAL`): Present diff + test log + drafted PR body to the user for 30-second sign-off, then record with `python cli.py record-pr ... --human-approved`.
   - Exit `2` (`BLOCKED`): Abort submission immediately and explain the blocker.
6. Clean up `sandbox_runs/` via `DockerSandbox.cleanup_workdir(...)` once the branch is pushed/submitted.
