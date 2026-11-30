"""Thin async GitHub REST client."""
from __future__ import annotations

import base64
import re
from typing import Any

import httpx


class GitHubError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"GitHub {status}: {message}")
        self.status, self.message = status, message


def slugify(s: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40].strip("-")
    return slug or "change"


class GitHubClient:
    def __init__(self, token: str, base_url: str = "https://api.github.com"):
        self._http = httpx.AsyncClient(base_url=base_url, timeout=30.0, headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "24x7-agent",
        })

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _req(self, method: str, path: str, **kw) -> Any:
        r = await self._http.request(method, path, **kw)
        if r.status_code >= 400:
            try:
                msg = r.json().get("message", r.text)
            except Exception:
                msg = r.text
            raise GitHubError(r.status_code, msg)
        return r.json() if r.content else None

    async def get(self, path: str, params: dict | None = None) -> Any:
        return await self._req("GET", path, params={k: v for k, v in (params or {}).items() if v is not None})

    async def post(self, path: str, json: dict) -> Any:
        return await self._req("POST", path, json=json)

    async def patch(self, path: str, json: dict) -> Any:
        return await self._req("PATCH", path, json=json)

    async def read_file(self, repo: str, path: str, ref: str | None = None) -> str:
        data = await self.get(f"/repos/{repo}/contents/{path}", {"ref": ref})
        if isinstance(data, list) or data.get("type") != "file":
            raise GitHubError(400, f"{path} is not a file")
        return base64.b64decode(data["content"]).decode("utf-8", errors="replace")

    async def create_code_change_pr(self, repo: str, branch_slug: str, title: str, body: str,
                                    files: list[dict], base: str | None = None) -> dict:
        base = base or (await self.get(f"/repos/{repo}"))["default_branch"]
        base_sha = (await self.get(f"/repos/{repo}/git/ref/heads/{base}"))["object"]["sha"]
        base_tree = (await self.get(f"/repos/{repo}/git/commits/{base_sha}"))["tree"]["sha"]
        tree = []
        for f in files:
            blob = await self.post(f"/repos/{repo}/git/blobs", {"content": f["content"], "encoding": "utf-8"})
            tree.append({"path": f["path"], "mode": "100644", "type": "blob", "sha": blob["sha"]})
        new_tree = await self.post(f"/repos/{repo}/git/trees", {"base_tree": base_tree, "tree": tree})
        commit = await self.post(f"/repos/{repo}/git/commits",
                                 {"message": title, "tree": new_tree["sha"], "parents": [base_sha]})
        branch = f"agent/{slugify(branch_slug)}"
        await self.post(f"/repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
        pr = await self.post(f"/repos/{repo}/pulls", {"title": title, "body": body, "head": branch, "base": base})
        return {"pr_url": pr["html_url"], "branch": branch}
