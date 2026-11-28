---
name: bounty-builder
description: >-
  Reproduce, implement, and verify a fix for a selected open-source bounty
  inside an isolated ephemeral Docker sandbox before claiming or opening a PR.
---

# Bounty Builder (Worker Runbook)

Use this skill when assigned a single locked bounty (`status = active`).

## Rules
- NEVER run `npm install`, `pip install`, `cargo`, `go`, or `forge` on the Windows host.
- NEVER copy `.env` or GitHub tokens into the container workspace.
- Solve-before-claiming: finish and verify the fix locally before posting `/attempt` or opening a PR (unless `claim_model == apply_first`, i.e., `onlydust`).

## Steps
1. Inspect the issue details (`repo`, `issue_number`, `url`, `stack_profile`, `test_commands`, `policy_status`) from the ledger or GitHub MCP.
2. Verify Docker readiness via `python cli.py sandbox-check`.
3. Use `DockerSandbox.ensure_image(stack_profile)` and `DockerSandbox.clone_and_install(...)` to clone the public repo into `sandbox_runs/<bounty>/repo` and install dependencies cleanly.
4. Reproduce the bug or missing behavior with a failing test inside `DockerSandbox.run_tests(...)` (`--network=none`).
5. Implement the minimal, idiomatic fix matching the repository's existing conventions and coding style.
6. Run the full relevant test suite, linter, and typechecker inside `DockerSandbox.run_tests(...)` (`--network=none`).
7. Inspect `git diff` and `git status` to ensure zero stray files, debug logs, or unrelated changes.
8. Hand off the diff, reproduction steps, and exact Docker test output to `bounty-reviewer`.
