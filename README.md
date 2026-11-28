# Autonomous Open-Source Bounty Hunter (Phase 1)

An Antigravity-native, **\$0 external LLM cost** toolkit and swarm framework that scouts open-source bounties across **Algora, Polar.sh, Opire, OnlyDust, and GitHub bounty issues**, scores them by Expected Value (`payout × win_probability ÷ effort_hours`), enforces repository AI-policy and safety circuit breakers in SQLite, and builds/tests third-party repositories inside isolated ephemeral Docker sandboxes.

---

## Architecture

- `src/bounty_hunter/scouts/` — Rate-limit-aware Phase 1 issue scouts (`github_search.py`, `opire_feed.py`, `parser.py`, `orchestrator.py`).
- `src/bounty_hunter/triage/` — Zero-quota `raw.githubusercontent.com` AI policy scanner (`policy.py`), stack/test detector (`stack.py`), and Expected-Value scorer (`scorer.py`).
- `src/bounty_hunter/sandbox/` — Ephemeral non-root Docker runner (`runner.py`) with `--cap-drop=ALL`, `--network=none` test execution, zero host secret leakage, and Dockerfiles for `node`, `python`, `go`, `rust`, and `web3`.
- `src/bounty_hunter/ledger.py` — SQLite state store (`data/ledger.db`), hard safety gates (`gate-check`), graduated autonomy tracking, circuit breaker, audit log, and `DASHBOARD.md` generator.
- `.agents/skills/` & `AGENTS.md` — Always-on workspace rules and coordinator/builder/reviewer swarm playbooks.

---

## Day 0 Operator Setup Checklist

Before switching from dry-run scouting to live PR submissions, complete these one-time external steps:

1. **Create a Scoped GitHub PAT (`public_repo` ONLY)**
   - Open [New Classic Token (`public_repo` pre-selected)](https://github.com/settings/tokens/new?scopes=public_repo&description=antigrav-bounty-hunter-public-only) and verify **only `public_repo` is checked**.
   - Leave `repo` (private), `admin:*`, `delete_repo`, and `workflow` unchecked.
2. **Wire GitHub MCP into Antigravity (`ghcr.io/github/github-mcp-server`)**
   - Copy the official Docker stdio config in [config/mcp_github.example.json](config/mcp_github.example.json) (using GitHub's maintained `ghcr.io/github/github-mcp-server` image) into `C:\Users\zulkifl\.gemini\config\mcp_config.json` and paste your `public_repo` PAT.
   - *(Optional)* Copy `.env.example` to `.env` and add the same `public_repo` PAT if you want `scout`/`triage` CLI runs to use 5,000 req/hr instead of the 60 req/hr unauthenticated limit.
3. **Link Payout Rails to That GitHub Account**
   - [Algora](https://algora.io) — connect GitHub + Stripe Connect
   - [Polar.sh](https://polar.sh) — connect GitHub + Stripe Connect
   - [Opire](https://opire.dev) — connect GitHub + Stripe Connect
   - [OnlyDust](https://app.onlydust.com) — connect GitHub + payout wallet / KYC
4. **Start Docker Desktop**
   - Ensure Docker Desktop is running on Windows before building or testing third-party repos (`python cli.py sandbox-check`).

---

## Key CLI Commands

```powershell
# Verify Docker daemon & language Dockerfiles
python cli.py sandbox-check

# Read-only live bounty scout (saves to data/ledger.db)
python cli.py scout --dry-run --per-query 10

# Enrich top candidates (AI policy, stack, competition), score EV, and update DASHBOARD.md
python cli.py triage --enrich-top 8

# View top ranked opportunities & system guardrails
python cli.py dashboard
python cli.py status

# Enforce all submission guardrails before any external GitHub action
python cli.py gate-check owner/repo 123

# Record PRs & outcomes (graduated autonomy requires human approval for PRs 1-3)
python cli.py record-pr owner/repo 123 https://github.com/owner/repo/pull/456 --human-approved
python cli.py record-outcome 1 merged --payout-usd 150

# Reset circuit breaker after reviewing 3 consecutive rejections or a complaint
python cli.py circuit-reset --reason "Reviewed root causes and tightened reviewer checks"
```

---

## Starting the Hourly Autonomous Loop

Once Docker Desktop and your GitHub MCP server are ready, ask Antigravity to start an hourly `/schedule` running the `bounty-cycle` skill. The first **3 PRs** pause at `gate-check` (`NEEDS_HUMAN_APPROVAL`) for your quick sign-off, then automatically unlock full autonomy. After your first merged payout (`total_earned_usd > 0`), Phase 2 (`superteam`, `dework`) unlocks.
