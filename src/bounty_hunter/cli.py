"""Click CLI for the Autonomous Open-Source Bounty Hunter."""

from __future__ import annotations

import json
from pathlib import Path
import sys

import click
from tabulate import tabulate

from bounty_hunter.config import load_settings
from bounty_hunter.ledger import Ledger
from bounty_hunter.models import BountyCandidate
from bounty_hunter.sandbox.runner import DockerSandbox
from bounty_hunter.scouts.github_client import GitHubClient
from bounty_hunter.scouts.orchestrator import run_scout
from bounty_hunter.triage.scorer import triage_candidates


def _build_context() -> tuple:
    settings = load_settings()
    ledger = Ledger(settings.db_path, settings=settings)
    return settings, ledger


@click.group()
def cli() -> None:
    """Autonomous Open-Source Bounty Hunter CLI."""


@cli.command()
@click.option("--dry-run", is_flag=True, help="Explicitly run in read-only GitHub mode (saves locally).")
@click.option("--per-query", default=12, show_default=True, type=int, help="Results per search query.")
def scout(dry_run: bool, per_query: int) -> None:
    """Run Phase 1 scouts and store candidates in data/ledger.db."""
    settings, ledger = _build_context()
    if dry_run:
        click.echo("[READ-ONLY DRY RUN] Scouting live public bounties (no GitHub writes)...")
    with GitHubClient(token=settings.github_token) as gh:
        result = run_scout(ledger, gh, settings, per_query=per_query, dry_run=dry_run)

    click.echo(
        f"Scout complete: {result['fetched_total']} candidate(s) fetched "
        f"({result['verified_priced']} verified priced) -> "
        f"{result['inserted']} inserted, {result['updated']} updated in {settings.db_path}"
    )
    if result["by_platform"]:
        breakdown = ", ".join(f"{k}={v}" for k, v in sorted(result["by_platform"].items()))
        click.echo(f"Platforms: {breakdown}")
    for warn in result["warnings"]:
        click.echo(f"Warning: {warn}", err=True)


@cli.command()
@click.option("--enrich-top", default=12, show_default=True, type=int, help="Top candidates to inspect via raw/REST.")
@click.option("--verify-limit", default=50, show_default=True, type=int, help="Max priced candidates to verify on GitHub for 404/closed/PR count.")
def triage(enrich_top: int, verify_limit: int) -> None:
    """Inspect repo AI policy, stack, competition, score EV, and update DASHBOARD.md."""
    settings, ledger = _build_context()
    with GitHubClient(token=settings.github_token) as gh:
        result = triage_candidates(
            ledger, gh, settings, enrich_top=enrich_top, verify_limit=verify_limit
        )

    click.echo(
        f"Triage complete: {result['total_processed']} scored, "
        f"{result['verified_checked']} verified on GitHub "
        f"({result['closed_or_missing']} 404/closed, {result['crowded_disqualified']} crowded 3+ PRs), "
        f"{result['enriched']} deep-enriched, "
        f"{result['banned_disqualified']} disqualified by AI policy."
    )
    if result["top_ev"]:
        rows = [
            [
                item["id"],
                item["platform"],
                f"${item['payout_usd']:,.0f}" if item["payout_usd"] else "unpriced",
                item.get("competing_prs", 0),
                item["stack_profile"],
                item["policy_status"],
                f"{item['ev_score']:.2f}",
            ]
            for item in result["top_ev"]
        ]
        click.echo(
            tabulate(
                rows,
                headers=["Bounty", "Platform", "Payout", "PRs", "Stack", "AI Policy", "EV ($/hr)"],
                tablefmt="github",
            )
        )
    click.echo(f"Dashboard written to {settings.dashboard_path}")
    for warn in result["warnings"]:
        click.echo(f"Warning: {warn}", err=True)


@cli.command()
def dashboard() -> None:
    """Regenerate DASHBOARD.md and print top 10 ranked opportunities."""
    settings, ledger = _build_context()
    path = ledger.generate_dashboard()
    top = ledger.list_bounties(statuses=["triaged", "scouted", "active"], order_by_ev=True, limit=10)
    if not top:
        click.echo("No opportunities in ledger yet. Run 'python cli.py scout' first.")
        return

    rows = [
        [
            idx,
            item.platform,
            item.id,
            f"${item.payout_usd:,.0f}" if item.payout_usd else "unpriced",
            item.stack_profile,
            item.policy_status,
            item.competing_prs,
            f"{item.win_probability:.0%}",
            f"{item.effort_hours:.1f}h",
            f"{item.ev_score:.2f}",
        ]
        for idx, item in enumerate(top, start=1)
    ]
    click.echo(
        tabulate(
            rows,
            headers=["#", "Platform", "Issue", "Payout", "Stack", "Policy", "PRs", "Win%", "Est", "EV"],
            tablefmt="github",
        )
    )
    click.echo(f"\nUpdated {path}")


@cli.command()
def status() -> None:
    """Display autonomy mode, circuit breaker state, caps, and earnings."""
    _, ledger = _build_context()
    summary = ledger.get_status_summary()
    cb = summary["circuit_breaker"]
    cb_text = f"TRIPPED ({cb['trip_reason']})" if cb["tripped"] else "OK"

    prs_24h_display = (
        f"{summary['prs_last_24h']} (unlimited)"
        if summary["max_prs_per_24h"] <= 0
        else f"{summary['prs_last_24h']} / {summary['max_prs_per_24h']}"
    )
    rows = [
        ["Phase", summary["phase"]],
        ["Autonomy Mode", summary["autonomy_mode"]],
        ["Circuit Breaker", f"{cb_text} (rejections: {cb['consecutive_rejections']})"],
        ["Active Bounties", f"{summary['active_bounties']} / {summary['max_concurrent_bounties']}"],
        ["PRs Last 24h", prs_24h_display],
        ["Total Scouted", summary["total_bounties"]],
        ["AI-Banned Disqualified", summary["disqualified_count"]],
        ["Total Earned (USD)", f"${summary['total_earned_usd']:.2f}"],
        ["Last Scout", summary["last_scout_at"] or "never"],
        ["Last Triage", summary["last_triage_at"] or "never"],
    ]
    click.echo(tabulate(rows, headers=["Metric", "Value"], tablefmt="github"))


@cli.command("sandbox-check")
def sandbox_check() -> None:
    """Verify Docker CLI, daemon health, and presence of all 5 language Dockerfiles."""
    settings = load_settings()
    sandbox = DockerSandbox(settings=settings)
    info = sandbox.check_docker()

    click.echo(f"Docker CLI installed : {info['installed']} ({info['version'] or 'n/a'})")
    click.echo(f"Docker daemon running: {info['daemon_running']} ({info['server_version'] or 'offline'})")
    if info["error"]:
        click.echo(f"Daemon note          : {info['error']}")
    click.echo(f"Hint                 : {info['hint']}")

    rows = [
        [profile, "OK" if present else "MISSING", str(sandbox.dockerfile_path(profile))]
        for profile, present in info["dockerfiles"].items()
    ]
    click.echo("")
    click.echo(tabulate(rows, headers=["Profile", "Dockerfile", "Path"], tablefmt="github"))

    missing = [p for p, ok in info["dockerfiles"].items() if not ok]
    if missing:
        click.echo(f"Missing Dockerfiles: {', '.join(missing)}", err=True)
        sys.exit(1)


@cli.command("mark-active")
@click.argument("repo")
@click.argument("issue_number", type=int)
def mark_active(repo: str, issue_number: int) -> None:
    """Lock a triaged bounty as active (enforces max 2 concurrent bounties)."""
    _, ledger = _build_context()
    try:
        ledger.mark_active(repo, issue_number)
    except ValueError as exc:
        click.echo(f"Blocked: {exc}", err=True)
        sys.exit(2)
    ledger.generate_dashboard()
    click.echo(f"Marked {repo}#{issue_number} as active.")


@cli.command("gate-check")
@click.argument("repo")
@click.argument("issue_number", type=int)
@click.option("--json-output", "as_json", is_flag=True, help="Output decision as JSON.")
def gate_check(repo: str, issue_number: int, as_json: bool) -> None:
    """Verify all safety gates before any external GitHub action."""
    _, ledger = _build_context()
    decision = ledger.check_submission_gate(repo, issue_number)

    if as_json:
        click.echo(json.dumps(decision.model_dump(), indent=2))
    else:
        verdict = (
            "BLOCKED"
            if not decision.allowed
            else ("NEEDS_HUMAN_APPROVAL" if decision.requires_human_approval else "ALLOWED")
        )
        click.echo(f"Gate Verdict  : {verdict}")
        click.echo(f"Autonomy Mode : {decision.autonomy_mode}")
        if decision.reasons:
            for reason in decision.reasons:
                click.echo(f"- {reason}")

    if not decision.allowed or decision.requires_human_approval:
        sys.exit(2)


def _extract_pr_body(raw_text: str) -> str:
    """Return the PR Body section from a staged PR_DRAFT.md, or raw text as-is."""
    normalized = raw_text.replace("\r\n", "\n")
    marker = "\n## PR Body\n"
    if marker in normalized:
        return normalized.split(marker, 1)[1].strip()
    return normalized.strip()


@cli.command("create-issue")
@click.argument("repo")
@click.option("--title", required=True, help="Issue title.")
@click.option(
    "--body-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Markdown file containing the issue body.",
)
@click.option("--body", default=None, help="Inline issue body text.")
@click.option("--platform", default="github_bounty", show_default=True, help="Bounty platform.")
@click.option("--payout-usd", default=0.0, show_default=True, type=float, help="Estimated payout USD.")
@click.option("--register", is_flag=True, help="Register the created issue in data/ledger.db.")
def create_issue_cmd(
    repo: str,
    title: str,
    body_file: Path | None,
    body: str | None,
    platform: str,
    payout_usd: float,
    register: bool,
) -> None:
    """Open an issue on a verified public GitHub repo and optionally register it."""
    settings, ledger = _build_context()
    cb = ledger.get_circuit_breaker_state()
    if cb.tripped:
        click.echo(f"Blocked: circuit breaker tripped ({cb.reason}).", err=True)
        sys.exit(2)

    with ledger._connect() as conn:
        banned_row = conn.execute(
            "SELECT 1 FROM bounties WHERE repo = ? AND policy_status = 'banned' LIMIT 1",
            (repo,),
        ).fetchone()
    if banned_row is not None:
        click.echo(f"Blocked: repository {repo} is banned.", err=True)
        sys.exit(2)

    issue_body = body_file.read_text(encoding="utf-8").strip() if body_file else (body or "").strip()
    if not issue_body:
        click.echo("Blocked: issue body is empty.", err=True)
        sys.exit(2)

    if not settings.github_token:
        click.echo("Blocked: GITHUB_TOKEN is required to create an issue.", err=True)
        sys.exit(2)

    with GitHubClient(token=settings.github_token) as gh:
        try:
            created = gh.create_issue(repo=repo, title=title, body=issue_body)
        except (PermissionError, RuntimeError) as exc:
            click.echo(f"Blocked: {exc}", err=True)
            sys.exit(2)

    issue_number = created.get("number")
    html_url = str(created.get("html_url") or "")
    if register and issue_number is not None:
        ledger.upsert_bounties(
            [
                BountyCandidate(
                    platform=platform,
                    repo=repo,
                    issue_number=int(issue_number),
                    title=title,
                    url=html_url or f"https://github.com/{repo}/issues/{issue_number}",
                    payout_usd=payout_usd,
                    payout_verified=payout_usd > 0,
                    policy_status="neutral",
                    status="triaged",
                )
            ]
        )
        ledger.generate_dashboard()

    click.echo(json.dumps({"issue_number": issue_number, "html_url": html_url}, indent=2))


@cli.command("push-branch")
@click.argument("repo")
@click.argument("branch")
@click.option("--message", required=True, help="Commit message.")
@click.option(
    "--file",
    "file_specs",
    multiple=True,
    required=True,
    help="Mapping repo/path=local/path (repeatable).",
)
def push_branch_cmd(
    repo: str,
    branch: str,
    message: str,
    file_specs: tuple[str, ...],
) -> None:
    """Commit LF-normalized local files to a public fork branch via Git Data API."""
    settings, ledger = _build_context()
    cb = ledger.get_circuit_breaker_state()
    if cb.tripped:
        click.echo(f"Blocked: circuit breaker tripped ({cb.reason}).", err=True)
        sys.exit(2)
    if not settings.github_token:
        click.echo("Blocked: GITHUB_TOKEN is required to push files.", err=True)
        sys.exit(2)

    file_map: dict[str, bytes] = {}
    for spec in file_specs:
        if "=" not in spec:
            click.echo(f"Invalid --file spec (expected repo/path=local/path): {spec}", err=True)
            sys.exit(2)
        repo_path, local_str = spec.split("=", 1)
        local_path = Path(local_str)
        if not local_path.is_file():
            click.echo(f"Local file not found: {local_path}", err=True)
            sys.exit(2)
        raw = local_path.read_bytes().replace(b"\r\n", b"\n")
        if b"<<<<<<<" in raw or b">>>>>>>" in raw:
            click.echo(f"Blocked: conflict markers found in {local_path}", err=True)
            sys.exit(2)
        file_map[repo_path.strip()] = raw

    with GitHubClient(token=settings.github_token) as gh:
        try:
            res = gh.commit_files_to_branch(
                repo=repo,
                branch=branch,
                files=file_map,
                message=message,
            )
        except (PermissionError, RuntimeError, ValueError) as exc:
            click.echo(f"Blocked: {exc}", err=True)
            sys.exit(2)
    click.echo(json.dumps(res, indent=2))


@cli.command("submit-pr")
@click.argument("repo")
@click.argument("issue_number", type=int)
@click.option("--title", required=True, help="Pull request title.")
@click.option("--head", required=True, help="Head branch (e.g. user:branch).")
@click.option("--base", default="main", show_default=True, help="Target base branch.")
@click.option(
    "--body-file",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Markdown file (or staged PR_DRAFT.md) containing the PR body.",
)
@click.option("--draft", is_flag=True, help="Open as a draft pull request.")
@click.option("--human-approved", is_flag=True, help="Confirm human approval for graduated PRs 1-3.")
@click.option("--ai-disclosed", is_flag=True, help="Mark whether AI disclosure was included.")
@click.option("--dry-run", is_flag=True, help="Validate gate, repo visibility, and payload without posting.")
def submit_pr(
    repo: str,
    issue_number: int,
    title: str,
    head: str,
    base: str,
    body_file: Path,
    draft: bool,
    human_approved: bool,
    ai_disclosed: bool,
    dry_run: bool,
) -> None:
    """Run hard safety gates, open a PR on a public GitHub repo, and record it."""
    settings, ledger = _build_context()
    gate = ledger.check_submission_gate(repo, issue_number)
    if not gate.allowed:
        click.echo(f"Blocked: {'; '.join(gate.reasons)}", err=True)
        sys.exit(2)
    if gate.requires_human_approval and not human_approved:
        click.echo(
            f"Needs human approval ({gate.autonomy_mode}): pass --human-approved after sign-off.",
            err=True,
        )
        sys.exit(2)

    body = _extract_pr_body(body_file.read_text(encoding="utf-8"))
    if not body:
        click.echo("Blocked: PR body file is empty.", err=True)
        sys.exit(2)

    if not settings.github_token:
        click.echo("Blocked: GITHUB_TOKEN is required to submit a pull request.", err=True)
        sys.exit(2)

    with GitHubClient(token=settings.github_token) as gh:
        if dry_run:
            meta = gh.get_repo_meta(repo)
            if not meta or meta.get("private") is True:
                click.echo(
                    f"Blocked: repository {repo} is non-public or inaccessible.",
                    err=True,
                )
                sys.exit(2)
            click.echo(
                json.dumps(
                    {
                        "dry_run": True,
                        "repo": repo,
                        "issue_number": issue_number,
                        "title": title,
                        "head": head,
                        "base": base,
                        "draft": draft,
                        "body_chars": len(body),
                        "autonomy_mode": gate.autonomy_mode,
                    },
                    indent=2,
                )
            )
            return

        try:
            pr = gh.create_pull_request(
                repo=repo,
                title=title,
                head=head,
                base=base,
                body=body,
                draft=draft,
            )
        except (PermissionError, RuntimeError) as exc:
            click.echo(f"Blocked: {exc}", err=True)
            sys.exit(2)

    pr_url = str(pr.get("html_url") or "")
    pr_number = pr.get("number")
    rec = ledger.record_pr(
        repo=repo,
        issue_number=issue_number,
        pr_url=pr_url,
        pr_number=int(pr_number) if pr_number is not None else None,
        human_approved=human_approved,
        ai_disclosed=ai_disclosed,
    )
    ledger.generate_dashboard()
    click.echo(json.dumps({"pr_url": pr_url, "pr_number": pr_number, **rec}, indent=2))


@cli.command("record-pr")
@click.argument("repo")
@click.argument("issue_number", type=int)
@click.argument("pr_url")
@click.option("--human-approved", is_flag=True, help="Confirm human approval for graduated PRs 1-3.")
@click.option("--ai-disclosed", is_flag=True, help="Mark whether AI disclosure was included.")
def record_pr(
    repo: str,
    issue_number: int,
    pr_url: str,
    human_approved: bool,
    ai_disclosed: bool,
) -> None:
    """Record a submitted or pending-approval pull request in the ledger."""
    _, ledger = _build_context()
    try:
        res = ledger.record_pr(
            repo=repo,
            issue_number=issue_number,
            pr_url=pr_url,
            human_approved=human_approved,
            ai_disclosed=ai_disclosed,
        )
    except ValueError as exc:
        click.echo(f"Blocked: {exc}", err=True)
        sys.exit(2)
    ledger.generate_dashboard()
    click.echo(json.dumps(res, indent=2))


@cli.command("record-outcome")
@click.argument("pr_id", type=int)
@click.argument("outcome", type=click.Choice(["merged", "closed_without_merge"]))
@click.option("--payout-usd", default=0.0, show_default=True, type=float)
@click.option("--complaint", is_flag=True, help="Set if maintainer raised an AI/quality complaint.")
def record_outcome(
    pr_id: int,
    outcome: str,
    payout_usd: float,
    complaint: bool,
) -> None:
    """Record final outcome of a PR, update earnings, and check circuit breakers."""
    _, ledger = _build_context()
    try:
        res = ledger.record_pr_outcome(
            pr_id=pr_id,
            outcome=outcome,
            payout_usd=payout_usd,
            complaint=complaint,
        )
    except ValueError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)
    ledger.generate_dashboard()
    click.echo(json.dumps(res, indent=2))


@cli.command("circuit-reset")
@click.option("--reason", required=True, help="Explanation for resetting the circuit breaker.")
def circuit_reset(reason: str) -> None:
    """Manually reset a tripped circuit breaker after human review."""
    _, ledger = _build_context()
    cb = ledger.reset_circuit_breaker(reason=reason)
    ledger.generate_dashboard()
    click.echo(f"Circuit breaker reset. Tripped={cb.tripped}, reason='{reason}'")


def main() -> None:
    cli()
