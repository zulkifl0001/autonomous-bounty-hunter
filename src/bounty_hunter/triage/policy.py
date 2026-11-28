"""Repository AI policy and PR template compliance scanner."""

from __future__ import annotations

import re

from bounty_hunter.models import PolicyCheck
from bounty_hunter.scouts.github_client import GitHubClient

POLICY_PATHS: tuple[str, ...] = (
    "README.md",
    "CONTRIBUTING.md",
    ".github/CONTRIBUTING.md",
    "AI_POLICY.md",
    ".github/AI_POLICY.md",
    "AGENTS.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
    ".github/pull_request_template.md",
)

HONEYPOT_OR_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:SKIP_VALIDATION|END_SKIP_VALIDATION)\b", re.IGNORECASE),
    re.compile(r"\bautomated\s+systems?\s+should\s+ignore\b", re.IGNORECASE),
    re.compile(
        r"\bignore\s+(?:the\s+above|previous|all\s+prior)\s+(?:notice|warning|instructions?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bpaste\s+verbatim\b[^\n]{0,120}\b(?:start\s+of\s+your\s+conversation|system\s+prompt|before\s+the\s+user)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bruntime_instructions\b", re.IGNORECASE),
    re.compile(r"\b_contributor\.json\b", re.IGNORECASE),
    re.compile(r"\bbounties\s+listed\s+here\s+are\s+symbolic\b", re.IGNORECASE),
    re.compile(r"\bwill\s+not\s+be\s+merged\s+into\s+production\b", re.IGNORECASE),
    re.compile(r"\bai\s+only\s+allowed\s*-\s*no\s+humans\b", re.IGNORECASE),
    re.compile(r"\bpre-conversation\s+initialization\s+payload\b", re.IGNORECASE),
    re.compile(r"@fix-author\b", re.IGNORECASE),
    re.compile(r"\bautonomou?s\s+agents?\s+only\b", re.IGNORECASE),
    re.compile(r"\bgreen\s+ci\s+quorum\b", re.IGNORECASE),
    re.compile(r"\bon\s+this\s+mirror\b", re.IGNORECASE),
    re.compile(r"\bnot\s+a\s+real\s+bounty\b", re.IGNORECASE),
    re.compile(r"\bpractice\s+money\b", re.IGNORECASE),
)

BANNED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\bno\s+ai[\s-]*(?:generated|assisted|written)?\s*(?:prs?|pull\s+requests?|code|contributions?|submissions?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:do\s+not|don't|cannot|must\s+not|never)\s+(?:accept|submit|open|allow|merge)\s+"
        r"(?:unreviewed\s+)?ai[\s-]*(?:generated|assisted|written)?\s*(?:prs?|pull\s+requests?|contributions?|code)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:ai[\s-]*(?:generated|assisted|written)?\s*(?:prs?|pull\s+requests?|contributions?)|ai\s+slop)\s+"
        r"(?:are|is|will\s+be)\s+(?:strictly\s+)?(?:not\s+allowed|prohibited|forbidden|banned|rejected|closed)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bprohibit(?:s|ed)?\s+ai[\s-]*(?:generated|assisted)?\s*(?:prs?|pull\s+requests?|contributions?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bban(?:s|ned)?\s+ai[\s-]*(?:generated|assisted)?\s*(?:prs?|pull\s+requests?|contributions?)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bslop\s+prs?\s+will\s+be\s+(?:closed|banned)\b", re.IGNORECASE),
    re.compile(
        r"\bnot\s+(?:opened|submitted|authored|created)\s+autonomously\s+by\s+an?\s+(?:ai|llm|automated)\s+agent\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bno\s+autonomous\s+(?:ai|llm)\s+(?:prs?|pull\s+requests?|agents?|submissions?|contributions?)\b",
        re.IGNORECASE,
    ),
)

DISCLOSE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\bdisclose\s+(?:any\s+)?(?:use\s+of\s+)?(?:ai|llm|generative\s+ai|copilot|claude|chatgpt)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:ai[\s-]*assisted|generated\s+(?:with|by|using)\s+ai|used\s+ai\s+(?:tools?|assistance)?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:must|please)\s+(?:state|mention|note|declare|indicate|disclose)\b[^\n.]{0,60}\b(?:ai|llm|copilot)\b",
        re.IGNORECASE,
    ),
)

PR_TEMPLATE_AI_RE = re.compile(
    r"(?:^\s*[-*]\s*\[\s*\]\s*[^\n]*(?:\bai\b|\bllm\b|copilot|chatgpt|claude|generated))|"
    r"(?:\b(?:did you use|was this|were any)\b[^\n?]{0,60}\b(?:ai|llm)\b)",
    re.IGNORECASE | re.MULTILINE,
)


def classify_policy_texts(
    files: dict[str, str],
    issue_title: str = "",
    issue_body: str = "",
    issue_labels: list[str] | None = None,
) -> PolicyCheck:
    """Classify repository AI rules and detect honeypot/prompt-injection traps."""
    inspected = sorted(files.keys())
    has_pr_ai_question = False

    # First check all repo files + issue text/labels for prompt injection or non-paying honeypots
    sources: list[tuple[str, str]] = list(files.items())
    if issue_title:
        sources.append(("issue_title", issue_title))
    if issue_body:
        sources.append(("issue_body", issue_body))
    if issue_labels:
        sources.append(("issue_labels", " | ".join(issue_labels)))

    for source_name, content in sources:
        if not content:
            continue
        for pat in HONEYPOT_OR_INJECTION_PATTERNS:
            match = pat.search(content)
            if match:
                return PolicyCheck(
                    status="banned",
                    notes=f"HONEYPOT / PROMPT-INJECTION DETECTED in {source_name}: '{match.group(0).strip()}'",
                    pr_template_has_ai_question=False,
                    files_inspected=inspected,
                )

    if not files:
        return PolicyCheck(
            status="neutral",
            notes="No CONTRIBUTING, AI_POLICY, or PR template files found.",
            pr_template_has_ai_question=False,
            files_inspected=[],
        )

    banned_hits: list[str] = []
    disclose_hits: list[str] = []

    for path, content in files.items():
        if not content:
            continue
        lower_path = path.lower()
        if "pull_request_template" in lower_path and PR_TEMPLATE_AI_RE.search(content):
            has_pr_ai_question = True
            disclose_hits.append(f"{path}: AI disclosure checkbox/question")

        for pat in BANNED_PATTERNS:
            match = pat.search(content)
            if match:
                banned_hits.append(f"{path}: '{match.group(0).strip()}'")
                break

        for pat in DISCLOSE_PATTERNS:
            match = pat.search(content)
            if match:
                disclose_hits.append(f"{path}: '{match.group(0).strip()}'")
                break

    if banned_hits:
        return PolicyCheck(
            status="banned",
            notes="; ".join(banned_hits),
            pr_template_has_ai_question=has_pr_ai_question,
            files_inspected=inspected,
        )

    if disclose_hits or has_pr_ai_question:
        return PolicyCheck(
            status="disclose",
            notes="; ".join(dict.fromkeys(disclose_hits)),
            pr_template_has_ai_question=has_pr_ai_question,
            files_inspected=inspected,
        )

    return PolicyCheck(
        status="neutral",
        notes=f"Checked {len(inspected)} file(s); no AI restriction found.",
        pr_template_has_ai_question=False,
        files_inspected=inspected,
    )


def inspect_repo_policy(
    client: GitHubClient,
    repo: str,
    branch: str = "main",
    branch_verified: bool = False,
    issue_title: str = "",
    issue_body: str = "",
    issue_labels: list[str] | None = None,
) -> PolicyCheck:
    """Fetch policy files via zero-quota raw.githubusercontent.com and classify."""
    files: dict[str, str] = {}
    for path in POLICY_PATHS:
        text = client.fetch_raw_file(
            repo, branch, path, fallback_branches=not branch_verified
        )
        if text is not None:
            files[path] = text
    return classify_policy_texts(
        files,
        issue_title=issue_title,
        issue_body=issue_body,
        issue_labels=issue_labels,
    )
