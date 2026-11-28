"""SQLite ledger, guardrail enforcement, audit log, and DASHBOARD.md generator."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from bounty_hunter.config import Settings, load_settings
from bounty_hunter.models import BountyCandidate, CircuitBreakerState, GateDecision


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Ledger:
    """Persistent SQLite store for scouted bounties, PRs, circuit breakers, and audit trail."""

    def __init__(self, db_path: Path | str, settings: Settings | None = None) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings = settings or load_settings(self.db_path.parent.parent)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS bounties (
                    id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    repo TEXT NOT NULL,
                    issue_number INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    body TEXT NOT NULL DEFAULT '',
                    labels_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT '',
                    author TEXT NOT NULL DEFAULT '',
                    assignees_json TEXT NOT NULL DEFAULT '[]',
                    comments_count INTEGER NOT NULL DEFAULT 0,
                    payout_usd REAL,
                    payout_currency TEXT NOT NULL DEFAULT 'USD',
                    payout_raw TEXT NOT NULL DEFAULT '',
                    payout_verified INTEGER NOT NULL DEFAULT 0,
                    claim_model TEXT NOT NULL DEFAULT 'solve_first',
                    competing_prs INTEGER NOT NULL DEFAULT 0,
                    attempt_comments INTEGER NOT NULL DEFAULT 0,
                    repo_stars INTEGER NOT NULL DEFAULT 0,
                    repo_language TEXT NOT NULL DEFAULT '',
                    default_branch TEXT NOT NULL DEFAULT 'main',
                    policy_status TEXT NOT NULL DEFAULT 'neutral',
                    policy_notes TEXT NOT NULL DEFAULT '',
                    pr_template_has_ai_question INTEGER NOT NULL DEFAULT 0,
                    stack_profile TEXT NOT NULL DEFAULT 'unknown',
                    test_commands_json TEXT NOT NULL DEFAULT '[]',
                    win_probability REAL NOT NULL DEFAULT 0.0,
                    effort_hours REAL NOT NULL DEFAULT 0.0,
                    ev_score REAL NOT NULL DEFAULT 0.0,
                    ev_breakdown_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'scouted',
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    UNIQUE(repo, issue_number)
                );

                CREATE TABLE IF NOT EXISTS pr_submissions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bounty_id TEXT NOT NULL REFERENCES bounties(id),
                    pr_url TEXT NOT NULL,
                    pr_number INTEGER,
                    status TEXT NOT NULL,
                    human_approved INTEGER NOT NULL DEFAULT 0,
                    ai_disclosed INTEGER NOT NULL DEFAULT 0,
                    payout_earned_usd REAL NOT NULL DEFAULT 0.0,
                    payout_currency TEXT NOT NULL DEFAULT 'USD',
                    created_at TEXT NOT NULL,
                    resolved_at TEXT,
                    notes TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS system_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    bounty_id TEXT,
                    details_json TEXT NOT NULL DEFAULT '{}'
                );
                """
            )

            defaults = {
                "consecutive_rejections": "0",
                "maintainer_complaint": "0",
                "trip_reason": "",
                "approved_prs_count": "0",
                "phase": "phase1",
                "last_scout_at": "",
                "last_triage_at": "",
            }
            for key, value in defaults.items():
                conn.execute(
                    """
                    INSERT OR IGNORE INTO system_state (key, value, updated_at)
                    VALUES (?, ?, ?)
                    """,
                    (key, value, now),
                )

    def _get_state(self, conn: sqlite3.Connection, key: str, default: str = "") -> str:
        row = conn.execute("SELECT value FROM system_state WHERE key = ?", (key,)).fetchone()
        return row["value"] if row is not None else default

    def _set_state(self, conn: sqlite3.Connection, key: str, value: str, now: str | None = None) -> None:
        ts = now or utc_now_iso()
        conn.execute(
            """
            INSERT INTO system_state (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, value, ts),
        )

    def _log_event(
        self,
        conn: sqlite3.Connection,
        event_type: str,
        bounty_id: str | None = None,
        details: dict[str, Any] | None = None,
        now: str | None = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO audit_log (timestamp, event_type, bounty_id, details_json)
            VALUES (?, ?, ?, ?)
            """,
            (now or utc_now_iso(), event_type, bounty_id, json.dumps(details or {})),
        )

    @staticmethod
    def _row_to_candidate(row: sqlite3.Row) -> BountyCandidate:
        return BountyCandidate(
            id=row["id"],
            platform=row["platform"],
            repo=row["repo"],
            issue_number=row["issue_number"],
            title=row["title"],
            url=row["url"],
            body=row["body"],
            labels=json.loads(row["labels_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            author=row["author"],
            assignees=json.loads(row["assignees_json"]),
            comments_count=row["comments_count"],
            payout_usd=row["payout_usd"],
            payout_currency=row["payout_currency"],
            payout_raw=row["payout_raw"],
            payout_verified=bool(row["payout_verified"]),
            claim_model=row["claim_model"],
            competing_prs=row["competing_prs"],
            attempt_comments=row["attempt_comments"],
            repo_stars=row["repo_stars"],
            repo_language=row["repo_language"],
            default_branch=row["default_branch"],
            policy_status=row["policy_status"],
            policy_notes=row["policy_notes"],
            pr_template_has_ai_question=bool(row["pr_template_has_ai_question"]),
            stack_profile=row["stack_profile"],
            test_commands=json.loads(row["test_commands_json"]),
            win_probability=row["win_probability"],
            effort_hours=row["effort_hours"],
            ev_score=row["ev_score"],
            ev_breakdown=json.loads(row["ev_breakdown_json"]),
            status=row["status"],
        )

    def upsert_bounties(self, candidates: list[BountyCandidate]) -> dict[str, int]:
        """Insert or update scouted bounties while preserving active/terminal statuses."""
        now = utc_now_iso()
        inserted = 0
        updated = 0
        protected_statuses = {"active", "submitted", "merged", "closed", "disqualified"}

        with self._connect() as conn:
            for item in candidates:
                bounty_id = item.id or f"{item.repo}#{item.issue_number}"
                existing = conn.execute(
                    "SELECT status, payout_verified, payout_usd, policy_status, stack_profile, ev_score FROM bounties WHERE repo = ? AND issue_number = ?",
                    (item.repo, item.issue_number),
                ).fetchone()

                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO bounties (
                            id, platform, repo, issue_number, title, url, body,
                            labels_json, created_at, updated_at, author, assignees_json,
                            comments_count, payout_usd, payout_currency, payout_raw, payout_verified,
                            claim_model, competing_prs, attempt_comments, repo_stars,
                            repo_language, default_branch, policy_status, policy_notes,
                            pr_template_has_ai_question, stack_profile, test_commands_json,
                            win_probability, effort_hours, ev_score, ev_breakdown_json,
                            status, first_seen_at, last_seen_at
                        ) VALUES (
                            ?, ?, ?, ?, ?, ?, ?,
                            ?, ?, ?, ?, ?,
                            ?, ?, ?, ?, ?,
                            ?, ?, ?, ?,
                            ?, ?, ?, ?,
                            ?, ?, ?,
                            ?, ?, ?, ?,
                            ?, ?, ?
                        )
                        """,
                        (
                            bounty_id,
                            item.platform,
                            item.repo,
                            item.issue_number,
                            item.title,
                            item.url,
                            item.body,
                            json.dumps(item.labels),
                            item.created_at,
                            item.updated_at,
                            item.author,
                            json.dumps(item.assignees),
                            item.comments_count,
                            item.payout_usd,
                            item.payout_currency,
                            item.payout_raw,
                            int(item.payout_verified),
                            item.claim_model,
                            item.competing_prs,
                            item.attempt_comments,
                            item.repo_stars,
                            item.repo_language,
                            item.default_branch,
                            item.policy_status,
                            item.policy_notes,
                            int(item.pr_template_has_ai_question),
                            item.stack_profile,
                            json.dumps(item.test_commands),
                            item.win_probability,
                            item.effort_hours,
                            item.ev_score,
                            json.dumps(item.ev_breakdown),
                            item.status,
                            now,
                            now,
                        ),
                    )
                    inserted += 1
                else:
                    next_status = (
                        existing["status"]
                        if existing["status"] in protected_statuses
                        else item.status
                    )
                    keep_existing_payout = bool(existing["payout_verified"]) and not item.payout_verified
                    payout_usd = existing["payout_usd"] if keep_existing_payout else item.payout_usd
                    payout_verified = (
                        existing["payout_verified"] if keep_existing_payout else int(item.payout_verified)
                    )
                    conn.execute(
                        """
                        UPDATE bounties SET
                            platform = ?,
                            title = ?,
                            url = ?,
                            body = ?,
                            labels_json = ?,
                            updated_at = ?,
                            assignees_json = ?,
                            comments_count = ?,
                            payout_usd = ?,
                            payout_currency = ?,
                            payout_raw = ?,
                            payout_verified = ?,
                            claim_model = ?,
                            status = ?,
                            last_seen_at = ?
                        WHERE repo = ? AND issue_number = ?
                        """,
                        (
                            item.platform,
                            item.title,
                            item.url,
                            item.body,
                            json.dumps(item.labels),
                            item.updated_at,
                            json.dumps(item.assignees),
                            item.comments_count,
                            payout_usd,
                            item.payout_currency if not keep_existing_payout else item.payout_currency,
                            item.payout_raw if not keep_existing_payout else item.payout_raw,
                            payout_verified,
                            item.claim_model,
                            next_status,
                            now,
                            item.repo,
                            item.issue_number,
                        ),
                    )
                    updated += 1

            self._set_state(conn, "last_scout_at", now, now)
            self._log_event(
                conn,
                "scout_run",
                details={"inserted": inserted, "updated": updated},
                now=now,
            )

        return {"inserted": inserted, "updated": updated}

    def update_triage(self, candidate: BountyCandidate) -> None:
        """Persist enriched triage results (policy, stack, competition, EV) for a bounty."""
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE bounties SET
                    payout_usd = ?,
                    payout_currency = ?,
                    payout_raw = ?,
                    payout_verified = ?,
                    competing_prs = ?,
                    attempt_comments = ?,
                    repo_stars = ?,
                    repo_language = ?,
                    default_branch = ?,
                    policy_status = ?,
                    policy_notes = ?,
                    pr_template_has_ai_question = ?,
                    stack_profile = ?,
                    test_commands_json = ?,
                    win_probability = ?,
                    effort_hours = ?,
                    ev_score = ?,
                    ev_breakdown_json = ?,
                    status = ?,
                    last_seen_at = ?
                WHERE repo = ? AND issue_number = ?
                """,
                (
                    candidate.payout_usd,
                    candidate.payout_currency,
                    candidate.payout_raw,
                    int(candidate.payout_verified),
                    candidate.competing_prs,
                    candidate.attempt_comments,
                    candidate.repo_stars,
                    candidate.repo_language,
                    candidate.default_branch,
                    candidate.policy_status,
                    candidate.policy_notes,
                    int(candidate.pr_template_has_ai_question),
                    candidate.stack_profile,
                    json.dumps(candidate.test_commands),
                    candidate.win_probability,
                    candidate.effort_hours,
                    candidate.ev_score,
                    json.dumps(candidate.ev_breakdown),
                    candidate.status,
                    now,
                    candidate.repo,
                    candidate.issue_number,
                ),
            )
            self._set_state(conn, "last_triage_at", now, now)

    def get_bounty(self, repo: str, issue_number: int) -> BountyCandidate | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM bounties WHERE repo = ? AND issue_number = ?",
                (repo, issue_number),
            ).fetchone()
            return self._row_to_candidate(row) if row is not None else None

    def list_bounties(
        self,
        statuses: list[str] | None = None,
        order_by_ev: bool = True,
        limit: int | None = None,
    ) -> list[BountyCandidate]:
        query = "SELECT * FROM bounties"
        params: list[Any] = []
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            query += f" WHERE status IN ({placeholders})"
            params.extend(statuses)
        if order_by_ev:
            query += " ORDER BY ev_score DESC, COALESCE(payout_usd, 0) DESC, updated_at DESC"
        else:
            query += " ORDER BY last_seen_at DESC"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [self._row_to_candidate(row) for row in rows]

    def set_bounty_status(self, repo: str, issue_number: int, status: str) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE bounties SET status = ?, last_seen_at = ? WHERE repo = ? AND issue_number = ?",
                (status, now, repo, issue_number),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Bounty not found: {repo}#{issue_number}")
            self._log_event(
                conn,
                "bounty_status_change",
                bounty_id=f"{repo}#{issue_number}",
                details={"status": status},
                now=now,
            )

    def mark_active(self, repo: str, issue_number: int) -> None:
        """Mark a bounty active if concurrency cap allows."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, status, policy_status FROM bounties WHERE repo = ? AND issue_number = ?",
                (repo, issue_number),
            ).fetchone()
            if row is None:
                raise ValueError(f"Bounty not found: {repo}#{issue_number}")
            if row["policy_status"] == "banned" or row["status"] == "disqualified":
                raise ValueError(f"Bounty {repo}#{issue_number} is disqualified due to AI policy.")
            if row["status"] != "active":
                active_count = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM bounties WHERE status = 'active'"
                ).fetchone()["cnt"]
                if active_count >= self.settings.limits.max_concurrent_bounties:
                    raise ValueError(
                        f"Max concurrent active bounties reached ({active_count}/{self.settings.limits.max_concurrent_bounties})."
                    )
                conn.execute(
                    "UPDATE bounties SET status = 'active', last_seen_at = ? WHERE id = ?",
                    (utc_now_iso(), row["id"]),
                )

    def get_circuit_breaker_state(self) -> CircuitBreakerState:
        with self._connect() as conn:
            return self._read_circuit_breaker(conn)

    def _read_circuit_breaker(self, conn: sqlite3.Connection) -> CircuitBreakerState:
        rejections = int(self._get_state(conn, "consecutive_rejections", "0"))
        complaint = self._get_state(conn, "maintainer_complaint", "0") == "1"
        reason = self._get_state(conn, "trip_reason", "") or None
        tripped = (
            rejections >= self.settings.circuit_breaker.max_consecutive_rejections
            or complaint
        )
        row = conn.execute(
            "SELECT updated_at FROM system_state WHERE key = 'consecutive_rejections'"
        ).fetchone()
        updated_at = row["updated_at"] if row else utc_now_iso()
        return CircuitBreakerState(
            tripped=tripped,
            consecutive_rejections=rejections,
            maintainer_complaint=complaint,
            trip_reason=reason,
            updated_at=updated_at,
        )

    def check_submission_gate(self, repo: str, issue_number: int) -> GateDecision:
        """Enforce circuit breaker, AI policy, concurrency cap, daily PR cap, and graduated autonomy."""
        reasons: list[str] = []
        allowed = True

        with self._connect() as conn:
            cb = self._read_circuit_breaker(conn)
            if cb.tripped:
                allowed = False
                reasons.append(
                    f"Circuit breaker tripped: {cb.trip_reason or 'rejection/complaint limit reached'}."
                )

            bounty = conn.execute(
                "SELECT id, status, policy_status, policy_notes FROM bounties WHERE repo = ? AND issue_number = ?",
                (repo, issue_number),
            ).fetchone()
            if bounty is None:
                allowed = False
                reasons.append(
                    f"Bounty {repo}#{issue_number} not found in ledger; run scout and triage first."
                )
            else:
                if bounty["policy_status"] == "banned" or bounty["status"] == "disqualified":
                    allowed = False
                    reasons.append(
                        f"Repository AI policy forbids AI contributions ({bounty['policy_notes']})."
                    )

                active_others = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM bounties WHERE status = 'active' AND id != ?",
                    (bounty["id"],),
                ).fetchone()["cnt"]
                if active_others >= self.settings.limits.max_concurrent_bounties:
                    allowed = False
                    reasons.append(
                        f"Concurrency limit reached: {active_others}/{self.settings.limits.max_concurrent_bounties} other bounties active."
                    )

            cutoff_24h = (datetime.now(timezone.utc) - timedelta(hours=24)).replace(
                microsecond=0
            ).isoformat()
            prs_24h = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM pr_submissions
                WHERE created_at >= ? AND status != 'draft'
                """,
                (cutoff_24h,),
            ).fetchone()["cnt"]
            if (
                self.settings.limits.max_prs_per_24h > 0
                and prs_24h >= self.settings.limits.max_prs_per_24h
            ):
                allowed = False
                reasons.append(
                    f"Daily PR cap reached: {prs_24h}/{self.settings.limits.max_prs_per_24h} PRs in the last 24 hours."
                )

            approved_count = int(self._get_state(conn, "approved_prs_count", "0"))
            required = self.settings.autonomy.graduated_human_approvals_required
            requires_human = approved_count < required
            if requires_human:
                autonomy_mode = f"graduated ({approved_count}/{required} human approvals)"
                reasons.append(
                    f"Graduated autonomy active ({approved_count}/{required} approvals): human sign-off required before external GitHub submission."
                )
            else:
                autonomy_mode = f"autonomous ({approved_count}/{required} approvals completed)"

        return GateDecision(
            allowed=allowed,
            requires_human_approval=requires_human,
            reasons=reasons,
            autonomy_mode=autonomy_mode,
        )

    def record_pr(
        self,
        repo: str,
        issue_number: int,
        pr_url: str,
        human_approved: bool = False,
        ai_disclosed: bool = False,
        pr_number: int | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        """Record a PR submission after running hard safety gates."""
        gate = self.check_submission_gate(repo, issue_number)
        if not gate.allowed:
            raise ValueError("; ".join(gate.reasons))

        if gate.requires_human_approval and not human_approved:
            pr_status = "awaiting_human_approval"
            bounty_status = "active"
        else:
            pr_status = "open"
            bounty_status = "submitted"

        now = utc_now_iso()
        bounty_id = f"{repo}#{issue_number}"
        if pr_number is None and "/pull/" in pr_url:
            tail = pr_url.rstrip("/").split("/pull/")[-1]
            if tail.isdigit():
                pr_number = int(tail)

        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO pr_submissions (
                    bounty_id, pr_url, pr_number, status, human_approved,
                    ai_disclosed, created_at, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    bounty_id,
                    pr_url,
                    pr_number,
                    pr_status,
                    int(human_approved),
                    int(ai_disclosed),
                    now,
                    notes,
                ),
            )
            pr_id = cur.lastrowid
            conn.execute(
                "UPDATE bounties SET status = ?, last_seen_at = ? WHERE id = ?",
                (bounty_status, now, bounty_id),
            )
            if gate.requires_human_approval and human_approved:
                approved_count = int(self._get_state(conn, "approved_prs_count", "0")) + 1
                self._set_state(conn, "approved_prs_count", str(approved_count), now)
            else:
                approved_count = int(self._get_state(conn, "approved_prs_count", "0"))

            self._log_event(
                conn,
                "pr_recorded",
                bounty_id=bounty_id,
                details={
                    "pr_id": pr_id,
                    "pr_url": pr_url,
                    "status": pr_status,
                    "human_approved": human_approved,
                    "approved_prs_count": approved_count,
                },
                now=now,
            )

        return {
            "pr_id": pr_id,
            "bounty_id": bounty_id,
            "status": pr_status,
            "approved_prs_count": approved_count,
            "autonomy_mode": (
                "autonomous"
                if approved_count >= self.settings.autonomy.graduated_human_approvals_required
                else f"graduated ({approved_count}/{self.settings.autonomy.graduated_human_approvals_required})"
            ),
        }

    def record_pr_outcome(
        self,
        pr_id: int,
        outcome: str,
        payout_usd: float = 0.0,
        payout_currency: str = "USD",
        complaint: bool = False,
        notes: str = "",
    ) -> dict[str, Any]:
        """Record final PR outcome, update earnings, and trip circuit breaker if needed."""
        if outcome not in ("merged", "closed_without_merge"):
            raise ValueError("Outcome must be 'merged' or 'closed_without_merge'.")

        now = utc_now_iso()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, bounty_id, notes FROM pr_submissions WHERE id = ?",
                (pr_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"PR submission id {pr_id} not found.")

            merged_notes = notes or row["notes"]
            conn.execute(
                """
                UPDATE pr_submissions SET
                    status = ?,
                    payout_earned_usd = ?,
                    payout_currency = ?,
                    resolved_at = ?,
                    notes = ?
                WHERE id = ?
                """,
                (outcome, payout_usd if outcome == "merged" else 0.0, payout_currency, now, merged_notes, pr_id),
            )
            bounty_status = "merged" if outcome == "merged" else "closed"
            conn.execute(
                "UPDATE bounties SET status = ?, last_seen_at = ? WHERE id = ?",
                (bounty_status, now, row["bounty_id"]),
            )

            if outcome == "merged":
                rejections = 0
            else:
                rejections = int(self._get_state(conn, "consecutive_rejections", "0")) + 1
            self._set_state(conn, "consecutive_rejections", str(rejections), now)

            existing_complaint = self._get_state(conn, "maintainer_complaint", "0") == "1"
            new_complaint = existing_complaint or complaint
            if new_complaint:
                self._set_state(conn, "maintainer_complaint", "1", now)

            reasons: list[str] = []
            if rejections >= self.settings.circuit_breaker.max_consecutive_rejections:
                reasons.append(f"{rejections} consecutive PRs closed without merge")
            if new_complaint:
                reasons.append("Maintainer raised a quality or AI policy complaint")

            if reasons:
                self._set_state(conn, "trip_reason", "; ".join(reasons), now)

            total_earned = conn.execute(
                "SELECT COALESCE(SUM(payout_earned_usd), 0.0) AS total FROM pr_submissions WHERE status = 'merged'"
            ).fetchone()["total"]
            if total_earned > 0:
                self._set_state(conn, "phase", "phase2_unlocked", now)

            cb = self._read_circuit_breaker(conn)
            self._log_event(
                conn,
                "pr_outcome",
                bounty_id=row["bounty_id"],
                details={
                    "pr_id": pr_id,
                    "outcome": outcome,
                    "payout_usd": payout_usd,
                    "complaint": complaint,
                    "circuit_breaker_tripped": cb.tripped,
                },
                now=now,
            )

        return {
            "pr_id": pr_id,
            "bounty_id": row["bounty_id"],
            "outcome": outcome,
            "total_earned_usd": float(total_earned),
            "circuit_breaker": cb.model_dump(),
        }

    def reset_circuit_breaker(self, reason: str) -> CircuitBreakerState:
        """Manually reset a tripped circuit breaker with an audit log entry."""
        if not reason.strip():
            raise ValueError("A non-empty reason is required to reset the circuit breaker.")
        now = utc_now_iso()
        with self._connect() as conn:
            self._set_state(conn, "consecutive_rejections", "0", now)
            self._set_state(conn, "maintainer_complaint", "0", now)
            self._set_state(conn, "trip_reason", "", now)
            self._log_event(conn, "circuit_breaker_reset", details={"reason": reason}, now=now)
            return self._read_circuit_breaker(conn)

    def get_status_summary(self) -> dict[str, Any]:
        with self._connect() as conn:
            cb = self._read_circuit_breaker(conn)
            approved = int(self._get_state(conn, "approved_prs_count", "0"))
            required = self.settings.autonomy.graduated_human_approvals_required
            phase = self._get_state(conn, "phase", "phase1")
            last_scout_at = self._get_state(conn, "last_scout_at", "")
            last_triage_at = self._get_state(conn, "last_triage_at", "")

            active_bounties = conn.execute(
                "SELECT COUNT(*) AS cnt FROM bounties WHERE status = 'active'"
            ).fetchone()["cnt"]
            total_bounties = conn.execute("SELECT COUNT(*) AS cnt FROM bounties").fetchone()["cnt"]
            disqualified_count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM bounties WHERE status = 'disqualified' OR policy_status = 'banned'"
            ).fetchone()["cnt"]

            cutoff_24h = (datetime.now(timezone.utc) - timedelta(hours=24)).replace(
                microsecond=0
            ).isoformat()
            prs_24h = conn.execute(
                "SELECT COUNT(*) AS cnt FROM pr_submissions WHERE created_at >= ? AND status != 'draft'",
                (cutoff_24h,),
            ).fetchone()["cnt"]
            total_earned = conn.execute(
                "SELECT COALESCE(SUM(payout_earned_usd), 0.0) AS total FROM pr_submissions WHERE status = 'merged'"
            ).fetchone()["total"]

            pr_rows = conn.execute(
                """
                SELECT p.*, b.repo, b.issue_number, b.title, b.platform
                FROM pr_submissions p
                JOIN bounties b ON p.bounty_id = b.id
                ORDER BY p.created_at DESC
                LIMIT 20
                """
            ).fetchall()

        return {
            "phase": phase,
            "autonomy_mode": (
                "autonomous" if approved >= required else f"graduated ({approved}/{required} human approvals)"
            ),
            "approved_prs_count": approved,
            "approvals_required": required,
            "circuit_breaker": cb.model_dump(),
            "active_bounties": active_bounties,
            "max_concurrent_bounties": self.settings.limits.max_concurrent_bounties,
            "prs_last_24h": prs_24h,
            "max_prs_per_24h": self.settings.limits.max_prs_per_24h,
            "total_bounties": total_bounties,
            "disqualified_count": disqualified_count,
            "total_earned_usd": float(total_earned),
            "last_scout_at": last_scout_at,
            "last_triage_at": last_triage_at,
            "recent_prs": [dict(r) for r in pr_rows],
        }

    def generate_dashboard(self, output_path: Path | str | None = None) -> Path:
        """Render DASHBOARD.md from current SQLite ledger state."""
        target = Path(output_path) if output_path else self.settings.dashboard_path
        summary = self.get_status_summary()
        cb = summary["circuit_breaker"]
        cb_label = (
            f"TRIPPED ({cb['trip_reason']})"
            if cb["tripped"]
            else f"OK (rejections: {cb['consecutive_rejections']}/{self.settings.circuit_breaker.max_consecutive_rejections})"
        )

        pool = self.list_bounties(
            statuses=["triaged", "scouted", "active"], order_by_ev=True, limit=100
        )
        top_candidates: list[BountyCandidate] = []
        overflow: list[BountyCandidate] = []
        repo_counts: dict[str, int] = {}
        for item in pool:
            if len(top_candidates) >= 25:
                break
            key = item.repo.lower()
            if repo_counts.get(key, 0) < 4:
                top_candidates.append(item)
                repo_counts[key] = repo_counts.get(key, 0) + 1
            else:
                overflow.append(item)
        for item in overflow:
            if len(top_candidates) >= 25:
                break
            top_candidates.append(item)
        recent_prs = summary["recent_prs"]

        prs_24h_display = (
            f"{summary['prs_last_24h']} (unlimited)"
            if summary["max_prs_per_24h"] <= 0
            else f"{summary['prs_last_24h']} / {summary['max_prs_per_24h']}"
        )
        lines: list[str] = [
            "# Autonomous Bounty Hunter — Live Dashboard",
            "",
            f"_Generated: {utc_now_iso()}_",
            "",
            "## System Status",
            "",
            "| Metric | Value |",
            "| :--- | :--- |",
            f"| **Phase** | `{summary['phase']}` (Phase 2 unlocks on first payout) |",
            f"| **Autonomy Mode** | `{summary['autonomy_mode']}` |",
            f"| **Circuit Breaker** | `{cb_label}` |",
            f"| **Active Bounties** | `{summary['active_bounties']} / {summary['max_concurrent_bounties']}` |",
            f"| **PRs Opened (24h)** | `{prs_24h_display}` |",
            f"| **Total Earned** | **\\${summary['total_earned_usd']:.2f} USD** |",
            f"| **Scouted / Disqualified** | `{summary['total_bounties']}` total / `{summary['disqualified_count']}` disqualified |",
            f"| **Last Scout / Triage** | `{summary['last_scout_at'] or 'never'}` / `{summary['last_triage_at'] or 'never'}` |",
            "",
            "## Top Ranked Opportunities (Expected Value)",
            "",
        ]

        if not top_candidates:
            lines.append("_No open opportunities in ledger yet. Run `python cli.py scout` and `python cli.py triage`._")
        else:
            lines.extend(
                [
                    "| Rank | Platform | Issue | Payout | Stack | AI Policy | Competing PRs | Win Prob | Est. Hours | EV (\\$/hr) |",
                    "| ---: | :--- | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: |",
                ]
            )
            for idx, item in enumerate(top_candidates, start=1):
                safe_title = item.title.replace("|", "\\|")
                if len(safe_title) > 55:
                    safe_title = safe_title[:52] + "..."
                payout_str = (
                    f"\\${item.payout_usd:,.0f} ({item.payout_currency})"
                    if item.payout_usd is not None
                    else "unpriced"
                )
                policy_str = (
                    f"{item.policy_status} (AI checkbox)"
                    if item.pr_template_has_ai_question
                    else item.policy_status
                )
                issue_link = f"[{item.repo}#{item.issue_number}]({item.url}) {safe_title}"
                lines.append(
                    f"| {idx} | `{item.platform}` | {issue_link} | {payout_str} | `{item.stack_profile}` | `{policy_str}` | {item.competing_prs} | {item.win_probability:.0%} | {item.effort_hours:.1f}h | **{item.ev_score:.2f}** |"
                )

        lines.extend(["", "## Active & Submitted PRs", ""])
        if not recent_prs:
            lines.append("_No PRs submitted yet._")
        else:
            lines.extend(
                [
                    "| PR ID | Platform | Issue | PR | Status | Human Approved | Earned |",
                    "| ---: | :--- | :--- | :--- | :--- | :--- | ---: |",
                ]
            )
            for pr in recent_prs:
                lines.append(
                    f"| {pr['id']} | `{pr['platform']}` | `{pr['repo']}#{pr['issue_number']}` | [{pr['pr_url']}]({pr['pr_url']}) | `{pr['status']}` | `{bool(pr['human_approved'])}` | \\${pr['payout_earned_usd']:.2f} |"
                )

        lines.append("")
        target.write_text("\n".join(lines), encoding="utf-8")
        return target
