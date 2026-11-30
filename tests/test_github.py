import base64
import json
from datetime import datetime, timezone

import httpx
import pytest
import respx

from agent.github_client import GitHubClient
from agent.tools import Registry, ToolContext
from agent.tools.github_tools import github_tools

API = "https://api.github.com"


@pytest.fixture
async def gh():
    c = GitHubClient("tok")
    yield c
    await c.aclose()


@pytest.fixture
def ctx(conn, settings, gh):
    return ToolContext(conn=conn, settings=settings, now=lambda: datetime.now(timezone.utc), github=gh)


@pytest.fixture
def reg():
    return Registry(github_tools())


@respx.mock
async def test_read_file_decodes_base64(ctx, reg):
    content = base64.b64encode(b"hello world\n").decode()
    route = respx.get(f"{API}/repos/me/app/contents/README.md").mock(
        return_value=httpx.Response(200, json={"type": "file", "content": content, "encoding": "base64"}))
    out = await reg.get("gh_read_file").handler(ctx, {"repo": "me/app", "path": "README.md", "ref": None})
    assert "hello world" in out
    req = route.calls.last.request
    assert req.headers["Authorization"] == "Bearer tok"
    assert req.headers["X-GitHub-Api-Version"] == "2022-11-28"


@respx.mock
async def test_list_issues_excludes_prs(ctx, reg):
    respx.get(f"{API}/repos/me/app/issues").mock(return_value=httpx.Response(200, json=[
        {"number": 1, "title": "Bug A", "state": "open", "labels": [], "user": {"login": "x"}},
        {"number": 2, "title": "PR B", "state": "open", "labels": [], "user": {"login": "x"}, "pull_request": {}},
    ]))
    out = await reg.get("gh_list_issues").handler(ctx, {"repo": "me/app", "state": None})
    assert "Bug A" in out and "PR B" not in out


@respx.mock
async def test_propose_code_change_call_sequence(ctx, reg):
    calls = []

    def rec(name, resp):
        def _side(request):
            calls.append((name, json.loads(request.content) if request.content else None))
            return resp
        return _side

    respx.get(f"{API}/repos/me/app").mock(side_effect=rec("repo", httpx.Response(200, json={"default_branch": "main"})))
    respx.get(f"{API}/repos/me/app/git/ref/heads/main").mock(
        side_effect=rec("ref", httpx.Response(200, json={"object": {"sha": "base123"}})))
    respx.get(f"{API}/repos/me/app/git/commits/base123").mock(
        side_effect=rec("basecommit", httpx.Response(200, json={"tree": {"sha": "tree0"}})))
    respx.post(f"{API}/repos/me/app/git/blobs").mock(side_effect=rec("blob", httpx.Response(201, json={"sha": "blob1"})))
    respx.post(f"{API}/repos/me/app/git/trees").mock(side_effect=rec("tree", httpx.Response(201, json={"sha": "tree1"})))
    respx.post(f"{API}/repos/me/app/git/commits").mock(side_effect=rec("commit", httpx.Response(201, json={"sha": "c1"})))
    respx.post(f"{API}/repos/me/app/git/refs").mock(side_effect=rec("newref", httpx.Response(201, json={})))
    respx.post(f"{API}/repos/me/app/pulls").mock(
        side_effect=rec("pr", httpx.Response(201, json={"html_url": "https://github.com/me/app/pull/7", "number": 7})))

    tool = reg.get("gh_propose_code_change")
    assert tool.requires_approval
    out = await tool.handler(ctx, {"repo": "me/app", "branch_slug": "Fix README typo!", "title": "Fix typo",
                                   "body": "b", "files": [{"path": "README.md", "content": "fixed\n"}], "base": None})
    assert [c[0] for c in calls] == ["repo", "ref", "basecommit", "blob", "tree", "commit", "newref", "pr"]
    assert dict(calls)["newref"] == {"ref": "refs/heads/agent/fix-readme-typo", "sha": "c1"}
    assert dict(calls)["tree"]["base_tree"] == "tree0"
    assert dict(calls)["commit"]["parents"] == ["base123"]
    assert dict(calls)["pr"]["head"] == "agent/fix-readme-typo" and dict(calls)["pr"]["base"] == "main"
    assert "https://github.com/me/app/pull/7" in out


@respx.mock
async def test_github_error_becomes_tool_error(ctx, reg):
    respx.get(f"{API}/repos/me/app/pulls").mock(return_value=httpx.Response(404, json={"message": "Not Found"}))
    out = await reg.get("gh_list_prs").handler(ctx, {"repo": "me/app", "state": None})
    assert out == "Error: GitHub 404: Not Found"


def test_write_tools_require_approval(reg):
    writes = {"gh_create_issue", "gh_comment", "gh_update_issue", "gh_review_pr", "gh_propose_code_change"}
    for name in writes:
        t = reg.get(name)
        assert t.requires_approval and t.describe is not None, name
    assert not reg.get("gh_read_file").requires_approval


def test_describe_code_change_lists_files(reg):
    text = reg.get("gh_propose_code_change").describe(
        {"repo": "me/app", "branch_slug": "fix", "title": "T", "body": "", "base": None,
         "files": [{"path": "a.py", "content": "1\n2\n"}]})
    assert "me/app" in text and "agent/fix" in text and "a.py (2 lines" in text


async def test_truncates_long_results(ctx, reg):
    with respx.mock:
        content = base64.b64encode(b"x" * 30000).decode()
        respx.get(f"{API}/repos/me/app/contents/big.txt").mock(
            return_value=httpx.Response(200, json={"type": "file", "content": content, "encoding": "base64"}))
        out = await reg.get("gh_read_file").handler(ctx, {"repo": "me/app", "path": "big.txt", "ref": None})
    assert len(out) <= 20000 + len("\n…[truncated]") and out.endswith("\n…[truncated]")
