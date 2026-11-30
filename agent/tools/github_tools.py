"""GitHub tools: reads run freely; writes require Telegram approval."""
from __future__ import annotations

import json
from functools import wraps

from agent.github_client import GitHubError, slugify
from agent.tools import Tool, ToolContext, schema, truncate

S = {"type": "string"}
NS = {"type": ["string", "null"]}
I = {"type": "integer"}  # noqa: E741
STATE = {"type": ["string", "null"], "enum": ["open", "closed", "all", None]}


def _tool(fn):
    @wraps(fn)
    async def wrapper(ctx: ToolContext, inp: dict) -> str:
        if ctx.github is None:
            return "Error: GitHub is not configured (no GITHUB_TOKEN)."
        try:
            out = await fn(ctx.github, inp)
        except GitHubError as e:
            return f"Error: {e}"
        return truncate(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False))
    return wrapper


# ---- reads ----
@_tool
async def list_repos(gh, inp):
    repos = await gh.get("/user/repos", {"per_page": 100, "sort": "updated"})
    return [{"repo": r["full_name"], "private": r["private"], "desc": r.get("description")} for r in repos]


@_tool
async def read_file(gh, inp):
    return await gh.read_file(inp["repo"], inp["path"], inp.get("ref"))


@_tool
async def list_dir(gh, inp):
    data = await gh.get(f"/repos/{inp['repo']}/contents/{inp.get('path') or ''}", {"ref": inp.get("ref")})
    if not isinstance(data, list):
        return f"{inp['path']} is a file"
    return [{"name": d["name"], "type": d["type"]} for d in data]


@_tool
async def search_code(gh, inp):
    data = await gh.get("/search/code", {"q": inp["query"], "per_page": 30})
    return [{"repo": i["repository"]["full_name"], "path": i["path"]} for i in data.get("items", [])]


@_tool
async def list_commits(gh, inp):
    data = await gh.get(f"/repos/{inp['repo']}/commits", {"sha": inp.get("branch"), "per_page": 20})
    return [{"sha": c["sha"][:7], "msg": c["commit"]["message"].splitlines()[0],
             "author": c["commit"]["author"]["name"], "date": c["commit"]["author"]["date"]} for c in data]


@_tool
async def list_issues(gh, inp):
    data = await gh.get(f"/repos/{inp['repo']}/issues", {"state": inp.get("state") or "open", "per_page": 50})
    return [{"number": i["number"], "title": i["title"], "state": i["state"],
             "labels": [lb["name"] for lb in i.get("labels", [])]} for i in data if "pull_request" not in i]


@_tool
async def get_issue(gh, inp):
    repo, n = inp["repo"], inp["number"]
    issue = await gh.get(f"/repos/{repo}/issues/{n}")
    comments = await gh.get(f"/repos/{repo}/issues/{n}/comments", {"per_page": 50})
    return {"number": n, "title": issue["title"], "state": issue["state"], "body": issue.get("body"),
            "comments": [{"by": c["user"]["login"], "body": c["body"]} for c in comments]}


@_tool
async def list_prs(gh, inp):
    data = await gh.get(f"/repos/{inp['repo']}/pulls", {"state": inp.get("state") or "open", "per_page": 50})
    return [{"number": p["number"], "title": p["title"], "state": p["state"], "head": p["head"]["ref"],
             "author": p["user"]["login"]} for p in data]


@_tool
async def get_pr(gh, inp):
    repo, n = inp["repo"], inp["number"]
    pr = await gh.get(f"/repos/{repo}/pulls/{n}")
    files = await gh.get(f"/repos/{repo}/pulls/{n}/files", {"per_page": 100})
    return {"number": n, "title": pr["title"], "state": pr["state"], "body": pr.get("body"),
            "head": pr["head"]["ref"], "base": pr["base"]["ref"], "mergeable": pr.get("mergeable"),
            "files": [{"file": f["filename"], "status": f["status"], "+": f["additions"], "-": f["deletions"],
                       "patch": (f.get("patch") or "")[:3000]} for f in files]}


@_tool
async def get_checks(gh, inp):
    data = await gh.get(f"/repos/{inp['repo']}/commits/{inp['ref']}/check-runs")
    return [{"name": c["name"], "status": c["status"], "conclusion": c.get("conclusion")}
            for c in data.get("check_runs", [])]


# ---- writes (approval-gated) ----
@_tool
async def create_issue(gh, inp):
    i = await gh.post(f"/repos/{inp['repo']}/issues", {"title": inp["title"], "body": inp["body"]})
    return f"Created issue #{i['number']}: {i['html_url']}"


@_tool
async def comment(gh, inp):
    c = await gh.post(f"/repos/{inp['repo']}/issues/{inp['number']}/comments", {"body": inp["body"]})
    return f"Commented: {c['html_url']}"


@_tool
async def update_issue(gh, inp):
    body = {k: inp[k] for k in ("state", "labels") if inp.get(k) is not None}
    i = await gh.patch(f"/repos/{inp['repo']}/issues/{inp['number']}", body)
    return f"Updated #{i['number']} (state={i['state']}): {i['html_url']}"


@_tool
async def review_pr(gh, inp):
    r = await gh.post(f"/repos/{inp['repo']}/pulls/{inp['number']}/reviews",
                      {"event": inp["event"], "body": inp["body"]})
    return f"Review submitted ({inp['event']}): {r.get('html_url', '')}"


@_tool
async def propose_code_change(gh, inp):
    res = await gh.create_code_change_pr(inp["repo"], inp["branch_slug"], inp["title"], inp["body"],
                                         inp["files"], inp.get("base"))
    return f"Opened PR on branch {res['branch']}: {res['pr_url']}"


def _cut(s: str, n: int = 1500) -> str:
    s = s or ""
    return s if len(s) <= n else s[:n] + "\n…(truncated)"


PREVIEW_LINES = 25
SENSITIVE = (".github/", ".gitlab-ci", ".circleci/", "Jenkinsfile", "azure-pipelines")


def _d_issue(i):
    return f"Create issue in {i['repo']}\nTitle: {i['title']}\n\n{_cut(i['body'])}"


def _d_comment(i):
    return f"Comment on {i['repo']}#{i['number']}:\n\n{_cut(i['body'])}"


def _d_update(i):
    return f"Update {i['repo']}#{i['number']}: state={i.get('state')} labels={i.get('labels')}"


def _d_review(i):
    return f"Review {i['repo']} PR #{i['number']} as {i['event']}:\n\n{_cut(i['body'])}"


def _d_change(i):
    parts = [f"Open PR in {i['repo']} (base: {i.get('base') or 'default branch'})",
             f"Branch: agent/{slugify(i['branch_slug'])}", f"Title: {i['title']}"]
    if i.get("body"):
        parts.append(_cut(i["body"], 600))
    for f in i["files"]:
        lines = f["content"].splitlines()
        head = f"── {f['path']} ({len(lines)} lines, full new content)"
        if any(s in f["path"] for s in SENSITIVE):
            head += "\n⚠️ CI/workflow file: it can run with repository secrets as soon as the branch is pushed."
        more = f"\n…(+{len(lines) - PREVIEW_LINES} more lines)" if len(lines) > PREVIEW_LINES else ""
        parts.append(f"{head}\n" + "\n".join(lines[:PREVIEW_LINES]) + more)
    return "\n\n".join(parts)


FILES = {"type": "array", "items": {"type": "object", "properties": {"path": S, "content": S},
                                     "required": ["path", "content"], "additionalProperties": False}}
REPO_D = "Repository as owner/name."


def github_tools() -> list[Tool]:
    return [
        Tool("gh_list_repos", "List the owner's GitHub repositories.", schema(), list_repos),
        Tool("gh_read_file", f"Read a file. {REPO_D} ref = branch/sha or null.",
             schema(repo=S, path=S, ref=NS), read_file),
        Tool("gh_list_dir", f"List a directory ('' for root). {REPO_D}", schema(repo=S, path=S, ref=NS), list_dir),
        Tool("gh_search_code", "Search code with GitHub search syntax, e.g. 'auth repo:me/app'.",
             schema(query=S), search_code),
        Tool("gh_list_commits", f"Recent commits. {REPO_D}", schema(repo=S, branch=NS), list_commits),
        Tool("gh_list_issues", f"List issues (not PRs). {REPO_D}", schema(repo=S, state=STATE), list_issues),
        Tool("gh_get_issue", "Get an issue with its comments.", schema(repo=S, number=I), get_issue),
        Tool("gh_list_prs", f"List pull requests. {REPO_D}", schema(repo=S, state=STATE), list_prs),
        Tool("gh_get_pr", "Get a PR with changed files and patches.", schema(repo=S, number=I), get_pr),
        Tool("gh_get_checks", "CI check runs for a branch or commit sha.", schema(repo=S, ref=S), get_checks),
        Tool("gh_create_issue", "Create an issue. Requires owner approval.",
             schema(repo=S, title=S, body=S), create_issue, True, _d_issue),
        Tool("gh_comment", "Comment on an issue or PR. Requires owner approval.",
             schema(repo=S, number=I, body=S), comment, True, _d_comment),
        Tool("gh_update_issue", "Change an issue's state (open/closed) and/or labels. Requires owner approval.",
             schema(repo=S, number=I, state={"type": ["string", "null"], "enum": ["open", "closed", None]},
                    labels={"type": ["array", "null"], "items": S}), update_issue, True, _d_update),
        Tool("gh_review_pr", "Submit a PR review. Requires owner approval.",
             schema(repo=S, number=I, event={"type": "string", "enum": ["COMMENT", "APPROVE", "REQUEST_CHANGES"]},
                    body=S), review_pr, True, _d_review),
        Tool("gh_propose_code_change",
             "Commit full new contents of one or more files to a new branch agent/<branch_slug> and open a PR. "
             "Read files first; send complete file contents. The only way to change code. Requires owner approval.",
             schema(repo=S, branch_slug=S, title=S, body=S, files=FILES, base=NS),
             propose_code_change, True, _d_change),
    ]
