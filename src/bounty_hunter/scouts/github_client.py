"""Rate-limit-aware GitHub REST and raw.githubusercontent.com client."""

from __future__ import annotations

import base64
import re
import time
from typing import Any

import httpx


class GitHubClient:
    """HTTP client for public GitHub search/REST APIs and zero-quota raw file fetches."""

    API_BASE = "https://api.github.com"
    RAW_BASE = "https://raw.githubusercontent.com"

    def __init__(
        self,
        token: str | None = None,
        timeout: float = 15.0,
        client: httpx.Client | None = None,
        search_interval: float | None = None,
        secondary_retry_seconds: float = 60.0,
    ) -> None:
        self.token = token.strip() if token else None
        self._search_interval = search_interval
        self._secondary_retry_seconds = secondary_retry_seconds
        headers = {
            "User-Agent": "antigrav-bounty-hunter/0.1",
            "Accept": "application/vnd.github+json",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers=headers,
        )
        self._raw_client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": "antigrav-bounty-hunter/0.1"},
        )
        self._repo_cache: dict[str, dict[str, Any]] = {}
        self._raw_cache: dict[tuple[str, str, str], str | None] = {}
        self._issue_status_cache: dict[tuple[str, int], str] = {}
        self._competing_prs_cache: dict[tuple[str, int], int] = {}
        self._last_search_at: float = 0.0
        self.rest_remaining: int | None = None
        self.search_remaining: int | None = None
        self.warnings: list[str] = []

    def close(self) -> None:
        if self._owns_client:
            self._client.close()
        self._raw_client.close()

    def __enter__(self) -> GitHubClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _update_rate_headers(self, response: httpx.Response, is_search: bool = False) -> None:
        rem = response.headers.get("X-RateLimit-Remaining")
        if rem is not None and rem.isdigit():
            if is_search:
                self.search_remaining = int(rem)
            else:
                self.rest_remaining = int(rem)

    def _pace_search(self) -> None:
        min_interval = (
            self._search_interval
            if self._search_interval is not None
            else (5.0 if self.token else 6.5)
        )
        elapsed = time.monotonic() - self._last_search_at
        if self._last_search_at > 0 and elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        self._last_search_at = time.monotonic()

    def _compute_search_retry_delay(self, resp: httpx.Response) -> float:
        raw_retry = resp.headers.get("Retry-After")
        if raw_retry is not None:
            try:
                return max(1.0, min(65.0, float(raw_retry)))
            except ValueError:
                pass

        if resp.headers.get("X-RateLimit-Remaining") == "0":
            raw_reset = resp.headers.get("X-RateLimit-Reset")
            if raw_reset is not None:
                try:
                    return max(1.0, min(65.0, float(raw_reset) - time.time() + 1.0))
                except ValueError:
                    pass

        return max(0.0, min(65.0, self._secondary_retry_seconds))

    def _api_get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        is_search: bool = False,
    ) -> dict[str, Any] | list[Any] | None:
        if is_search:
            if self.search_remaining is not None and self.search_remaining <= 0:
                self.warnings.append(f"GitHub search quota exhausted; skipping {path}")
                return None
            self._pace_search()
        elif self.rest_remaining is not None and self.rest_remaining <= 1:
            self.warnings.append(f"GitHub REST quota low ({self.rest_remaining}); skipping {path}")
            return None

        url = f"{self.API_BASE}{path}"
        resp: httpx.Response | None = None
        for attempt in range(2):
            try:
                resp = self._client.get(url, params=params)
            except httpx.HTTPError as exc:
                self.warnings.append(f"GitHub HTTP error on {path}: {exc}")
                return None

            if is_search:
                self._last_search_at = time.monotonic()
            self._update_rate_headers(resp, is_search=is_search)
            if is_search and attempt == 0 and resp.status_code in (403, 429):
                delay = self._compute_search_retry_delay(resp)
                if delay > 0:
                    time.sleep(delay)
                self._last_search_at = time.monotonic()
                continue
            break

        assert resp is not None
        if resp.status_code in (403, 429):
            self.warnings.append(f"GitHub rate limit ({resp.status_code}) on {path}")
            return None
        if resp.status_code >= 400:
            self.warnings.append(f"GitHub status {resp.status_code} on {path}")
            return None

        try:
            return resp.json()
        except ValueError:
            self.warnings.append(f"Invalid JSON from GitHub on {path}")
            return None

    def search_issues(
        self, query: str, per_page: int = 15, sort: str = "updated"
    ) -> list[dict[str, Any]]:
        """Query GitHub Search API for open issues (excluding pull requests)."""
        data = self._api_get(
            "/search/issues",
            params={
                "q": query,
                "sort": sort,
                "order": "desc",
                "per_page": per_page,
            },
            is_search=True,
        )
        if not isinstance(data, dict):
            return []
        items = data.get("items", [])
        return [item for item in items if "pull_request" not in item]

    def get_repo_meta(self, repo: str) -> dict[str, Any]:
        """Fetch repository metadata (cached per client instance)."""
        if repo in self._repo_cache:
            return self._repo_cache[repo]
        data = self._api_get(f"/repos/{repo}")
        meta = data if isinstance(data, dict) else {}
        self._repo_cache[repo] = meta
        return meta

    def get_issue(self, repo: str, issue_number: int) -> dict[str, Any] | None:
        data = self._api_get(f"/repos/{repo}/issues/{issue_number}")
        return data if isinstance(data, dict) and "pull_request" not in data else None

    def get_issue_comments(
        self, repo: str, issue_number: int, per_page: int = 20
    ) -> list[dict[str, Any]]:
        data = self._api_get(
            f"/repos/{repo}/issues/{issue_number}/comments",
            params={"per_page": per_page},
        )
        return data if isinstance(data, list) else []

    def verify_issue_status(self, repo: str, issue_number: int) -> str:
        """Verify whether an issue exists and is open ('open', 'closed', 'not_found', 'unknown')."""
        cache_key = (repo, issue_number)
        if cache_key in self._issue_status_cache:
            return self._issue_status_cache[cache_key]

        if self.token and (self.rest_remaining is None or self.rest_remaining > 5):
            try:
                resp = self._client.get(f"{self.API_BASE}/repos/{repo}/issues/{issue_number}")
                self._update_rate_headers(resp, is_search=False)
                if resp.status_code in (404, 410):
                    self._issue_status_cache[cache_key] = "not_found"
                    return "not_found"
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict):
                        if "pull_request" in data or str(data.get("state") or "").lower() != "open":
                            self._issue_status_cache[cache_key] = "closed"
                            return "closed"
                        self._issue_status_cache[cache_key] = "open"
                        return "open"
            except (httpx.HTTPError, ValueError):
                pass

        try:
            resp = self._raw_client.get(f"https://github.com/{repo}/issues/{issue_number}")
            if resp.status_code in (404, 410):
                self._issue_status_cache[cache_key] = "not_found"
                return "not_found"
            if resp.status_code == 200:
                if "/pull/" in str(resp.url):
                    self._issue_status_cache[cache_key] = "closed"
                    return "closed"
                m = re.search(r'"state":"(OPEN|CLOSED)"[^}]{0,120}"stateReason"', resp.text)
                state = "closed" if (m and m.group(1) == "CLOSED") else "open"
                self._issue_status_cache[cache_key] = state
                return state
        except httpx.HTTPError:
            pass
        return "unknown"

    def _count_web_prs(self, repo: str, issue_number: int) -> int:
        try:
            resp = self._raw_client.get(
                f"https://github.com/{repo}/pulls",
                params={"q": f'is:pr is:open "#{issue_number}"'},
            )
            if resp.status_code == 200:
                pr_nums = set(
                    re.findall(
                        rf"/{re.escape(repo)}/pull/(\d+)",
                        resp.text,
                        flags=re.IGNORECASE,
                    )
                )
                return len(pr_nums)
        except httpx.HTTPError:
            pass
        return 0

    def count_competing_prs(
        self, repo: str, issue_number: int, prefer_web: bool = False
    ) -> int:
        """Count open linked PRs via REST timeline, with zero-quota public HTML fallback."""
        cache_key = (repo, issue_number)
        if cache_key in self._competing_prs_cache:
            return self._competing_prs_cache[cache_key]

        if prefer_web or self.token is None or (
            self.rest_remaining is not None and self.rest_remaining <= 5
        ):
            count = self._count_web_prs(repo, issue_number)
            self._competing_prs_cache[cache_key] = count
            return count

        data = self._api_get(
            f"/repos/{repo}/issues/{issue_number}/timeline",
            params={"per_page": 100},
        )
        if not isinstance(data, list):
            count = self._count_web_prs(repo, issue_number)
            self._competing_prs_cache[cache_key] = count
            return count

        seen_prs: set[str] = set()
        merged_found = False
        expected_repo_suffix = f"/repos/{repo.lower()}"
        for event in data:
            if not isinstance(event, dict):
                continue
            if event.get("event") != "cross-referenced":
                continue
            issue = (event.get("source") or {}).get("issue") or {}
            pr_repo_url = str(issue.get("repository_url") or "").strip().lower()
            if pr_repo_url and not pr_repo_url.endswith(expected_repo_suffix):
                continue
            if "pull_request" in issue:
                if (issue.get("pull_request") or {}).get("merged_at"):
                    merged_found = True
                if issue.get("state") == "open":
                    pr_url = issue.get("html_url") or str(issue.get("number", ""))
                    if pr_url:
                        seen_prs.add(pr_url)

        count = max(len(seen_prs), 3) if merged_found else len(seen_prs)
        self._competing_prs_cache[cache_key] = count
        return count

    def fetch_raw_file(
        self,
        repo: str,
        branch: str,
        path: str,
        fallback_branches: bool = False,
    ) -> str | None:
        """Fetch a repository file via raw.githubusercontent.com (consumes ZERO API quota)."""
        branches = [branch]
        if fallback_branches:
            for candidate in ("main", "master"):
                if candidate not in branches:
                    branches.append(candidate)

        clean_path = path.lstrip("/")
        for target_branch in branches:
            cache_key = (repo, target_branch, clean_path)
            if cache_key in self._raw_cache:
                cached = self._raw_cache[cache_key]
                if cached is not None:
                    return cached
                continue

            url = f"{self.RAW_BASE}/{repo}/{target_branch}/{clean_path}"
            try:
                resp = self._raw_client.get(url)
            except httpx.HTTPError:
                self._raw_cache[cache_key] = None
                continue

            if resp.status_code == 200:
                text = resp.text
                self._raw_cache[cache_key] = text
                return text
            self._raw_cache[cache_key] = None
        return None

    def create_pull_request(
        self,
        repo: str,
        title: str,
        head: str,
        base: str,
        body: str,
        draft: bool = False,
        maintainer_can_modify: bool = True,
    ) -> dict[str, Any]:
        """Open a pull request on a verified public GitHub repository."""
        if not self.token:
            raise RuntimeError("GITHUB_TOKEN is required to submit a pull request.")

        meta = self.get_repo_meta(repo)
        if not meta or meta.get("private") is True:
            raise PermissionError(
                f"Refusing to open PR on non-public or inaccessible repository: {repo}"
            )

        resp = self._client.post(
            f"{self.API_BASE}/repos/{repo}/pulls",
            json={
                "title": title,
                "head": head,
                "base": base,
                "body": body,
                "draft": draft,
                "maintainer_can_modify": maintainer_can_modify,
            },
        )
        self._update_rate_headers(resp, is_search=False)
        if resp.status_code >= 400:
            detail = f"HTTP {resp.status_code}"
            try:
                err_json = resp.json()
                if isinstance(err_json, dict) and err_json.get("message"):
                    detail = str(err_json["message"])
            except ValueError:
                pass
            raise RuntimeError(f"GitHub PR creation failed ({resp.status_code}): {detail}")

        data = resp.json()
        return data if isinstance(data, dict) else {}

    def create_issue(
        self,
        repo: str,
        title: str,
        body: str,
        labels: list[str] | None = None,
    ) -> dict[str, Any]:
        """Open an issue on a verified public GitHub repository."""
        if not self.token:
            raise RuntimeError("GITHUB_TOKEN is required to create an issue.")

        meta = self.get_repo_meta(repo)
        if not meta or meta.get("private") is True:
            raise PermissionError(
                f"Refusing to open issue on non-public or inaccessible repository: {repo}"
            )

        payload: dict[str, Any] = {"title": title, "body": body}
        if labels:
            payload["labels"] = labels

        resp = self._client.post(f"{self.API_BASE}/repos/{repo}/issues", json=payload)
        self._update_rate_headers(resp, is_search=False)
        if resp.status_code >= 400:
            detail = f"HTTP {resp.status_code}"
            try:
                err_json = resp.json()
                if isinstance(err_json, dict) and err_json.get("message"):
                    detail = str(err_json["message"])
            except ValueError:
                pass
            raise RuntimeError(f"GitHub issue creation failed ({resp.status_code}): {detail}")

        data = resp.json()
        return data if isinstance(data, dict) else {}

    def _raise_for_api_error(self, resp: httpx.Response, action: str) -> None:
        if resp.status_code < 400:
            return
        detail = f"HTTP {resp.status_code}"
        try:
            err_json = resp.json()
            if isinstance(err_json, dict) and err_json.get("message"):
                detail = str(err_json["message"])
        except ValueError:
            pass
        raise RuntimeError(f"GitHub {action} failed ({resp.status_code}): {detail}")

    def commit_files_to_branch(
        self,
        repo: str,
        branch: str,
        files: dict[str, bytes],
        message: str,
    ) -> dict[str, Any]:
        """Atomically commit multiple files to an existing branch on a public GitHub repo."""
        if not self.token:
            raise RuntimeError("GITHUB_TOKEN is required to push files.")
        if not files:
            raise ValueError("files mapping must be non-empty.")

        meta = self.get_repo_meta(repo)
        if not meta or meta.get("private") is True:
            raise PermissionError(
                f"Refusing to push to non-public or inaccessible repository: {repo}"
            )

        ref_resp = self._client.get(f"{self.API_BASE}/repos/{repo}/git/ref/heads/{branch}")
        self._update_rate_headers(ref_resp, is_search=False)
        self._raise_for_api_error(ref_resp, f"get ref {branch}")
        parent_sha = str(ref_resp.json()["object"]["sha"])

        commit_resp = self._client.get(f"{self.API_BASE}/repos/{repo}/git/commits/{parent_sha}")
        self._update_rate_headers(commit_resp, is_search=False)
        self._raise_for_api_error(commit_resp, f"get commit {parent_sha}")
        base_tree_sha = str(commit_resp.json()["tree"]["sha"])

        tree_entries: list[dict[str, str]] = []
        for repo_path, raw_bytes in files.items():
            blob_resp = self._client.post(
                f"{self.API_BASE}/repos/{repo}/git/blobs",
                json={
                    "content": base64.b64encode(raw_bytes).decode("ascii"),
                    "encoding": "base64",
                },
            )
            self._update_rate_headers(blob_resp, is_search=False)
            self._raise_for_api_error(blob_resp, f"create blob for {repo_path}")
            tree_entries.append(
                {
                    "path": repo_path.lstrip("/"),
                    "mode": "100644",
                    "type": "blob",
                    "sha": str(blob_resp.json()["sha"]),
                }
            )

        tree_resp = self._client.post(
            f"{self.API_BASE}/repos/{repo}/git/trees",
            json={"base_tree": base_tree_sha, "tree": tree_entries},
        )
        self._update_rate_headers(tree_resp, is_search=False)
        self._raise_for_api_error(tree_resp, "create tree")
        new_tree_sha = str(tree_resp.json()["sha"])

        new_commit_resp = self._client.post(
            f"{self.API_BASE}/repos/{repo}/git/commits",
            json={"message": message, "tree": new_tree_sha, "parents": [parent_sha]},
        )
        self._update_rate_headers(new_commit_resp, is_search=False)
        self._raise_for_api_error(new_commit_resp, "create commit")
        new_commit_sha = str(new_commit_resp.json()["sha"])

        patch_resp = self._client.patch(
            f"{self.API_BASE}/repos/{repo}/git/refs/heads/{branch}",
            json={"sha": new_commit_sha, "force": False},
        )
        self._update_rate_headers(patch_resp, is_search=False)
        self._raise_for_api_error(patch_resp, f"update ref {branch}")

        return {
            "repo": repo,
            "branch": branch,
            "commit_sha": new_commit_sha,
            "files": sorted(files.keys()),
        }
