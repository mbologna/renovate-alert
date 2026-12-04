import datetime as dt
import json

import pytest
from test_needs_you import DASHBOARD_TITLE, FJ, GH, GL, TUESDAY, forges, only  # noqa: F401 (forges: fixture)

import renovate_alert as ra
from renovate_alert import open_issues as oi

MONDAY = TUESDAY - dt.timedelta(days=1)
SEARCH = f"{GH}/search/issues?q=is%3Aissue%20is%3Aopen%20user%3Aowner%20archived%3Afalse&per_page=100&page=1"


def ago(days):
    return (MONDAY - dt.timedelta(days=days)).isoformat()


@pytest.fixture
def issues(forges, tmp_path, monkeypatch):  # noqa: F811 (the imported fixture)
    fake, _ = forges
    monkeypatch.setattr(oi, "STATE", str(tmp_path / "open-issues-state.json"))
    monkeypatch.setattr(oi, "URL", "http://apprise.example/notify/x")
    monkeypatch.setattr(oi.ny, "NOW", MONDAY)
    sent = []
    monkeypatch.setattr(oi, "notify", lambda url, title, body, type_: sent.append((title, body, type_)) or True)
    return fake, sent


def github_issue(number, repo="owner/app", title=None, days=10):
    return {
        "number": number,
        "title": title or f"Track upstream: thing {number}",
        "html_url": f"https://github.com/{repo}/issues/{number}",
        "repository_url": f"{GH}/repos/{repo}",
        "created_at": ago(days).replace("+00:00", "Z"),
    }


def route(fake, github=(), gitlab=(), forgejo=()):
    fake.routes[SEARCH] = {"total_count": len(github), "incomplete_results": False, "items": list(github)}
    fake.routes[f"{GL}/groups/owner/issues?state=opened&per_page=100&page=1"] = 404
    fake.routes[f"{GL}/users/owner/projects?archived=false&simple=true&per_page=100&page=1"] = [{"id": 11}]
    fake.routes[f"{GL}/projects/11/issues?state=opened&per_page=100&page=1"] = [
        {
            "iid": n,
            "title": f"Upstream PR: idea {n}",
            "web_url": f"https://gitlab.example/owner/tools/-/issues/{n}",
            "references": {"full": f"owner/tools#{n}"},
            "created_at": ago(days),
        }
        for n, days in gitlab
    ]
    fake.routes[f"{FJ}/repos/owner/site/issues?state=open&type=issues&limit=50&page=1"] = [
        {
            "number": n,
            "title": f"Self-host thing {n}",
            "html_url": f"https://forgejo.example/owner/site/issues/{n}",
            "created_at": ago(days).replace("+00:00", "+01:00"),
        }
        for n, days in forgejo
    ]


def test_weekly_list_of_every_forge(issues):
    fake, sent = issues
    github = [
        github_issue(3, days=1),
        github_issue(1, days=30),
        github_issue(9, title=DASHBOARD_TITLE),  # Renovate's dashboard: left out
        github_issue(2, repo="owner/blog", days=5),
    ]
    route(fake, github, gitlab=[(2, 12)], forgejo=[(384, 52)])
    assert oi.run() == []
    title, body, type_ = sent[0]
    assert title == "Open issues: 5 in 4 repositories (weekly reminder)"
    assert type_ == "info"
    # Grouped by forge and repository, oldest first.
    assert body == (
        "Forgejo owner/site\n"
        "- #384 Self-host thing 384\n"
        "  open 52 days, https://forgejo.example/owner/site/issues/384\n"
        "\n"
        "GitHub owner/app\n"
        "- #1 Track upstream: thing 1\n"
        "  open 30 days, https://github.com/owner/app/issues/1\n"
        "- #3 Track upstream: thing 3\n"
        "  open 1 day, https://github.com/owner/app/issues/3\n"
        "\n"
        "GitHub owner/blog\n"
        "- #2 Track upstream: thing 2\n"
        "  open 5 days, https://github.com/owner/blog/issues/2\n"
        "\n"
        "GitLab owner/tools\n"
        "- #2 Upstream PR: idea 2\n"
        "  open 12 days, https://gitlab.example/owner/tools/-/issues/2"
    )
    assert json.load(open(oi.STATE)) == {"pending": False, "last_sent": "2026-11-09"}


def test_once_a_week(issues, monkeypatch):
    fake, sent = issues
    route(fake, [github_issue(1)])
    oi.run()
    oi.run()  # the same Monday: nothing more
    assert len(sent) == 1
    monkeypatch.setattr(oi.ny, "NOW", TUESDAY)
    oi.run()
    assert len(sent) == 1
    monkeypatch.setattr(oi.ny, "NOW", MONDAY + dt.timedelta(days=7))
    oi.run()
    assert len(sent) == 2


def test_first_run_any_day(issues, monkeypatch):
    fake, sent = issues
    monkeypatch.setattr(oi.ny, "NOW", TUESDAY)
    route(fake, [github_issue(1)])
    oi.run()
    assert len(sent) == 1


def test_undelivered_is_retried_next_run(issues, monkeypatch):
    fake, sent = issues
    route(fake, [github_issue(1)])
    monkeypatch.setattr(oi, "notify", lambda *a: False)
    assert oi.run() == ["Apprise did not accept the open issues reminder; it is retried next run."]
    monkeypatch.setattr(oi.ny, "NOW", TUESDAY)
    monkeypatch.setattr(oi, "notify", lambda url, title, body, type_: sent.append(title) or True)
    assert oi.run() == []
    assert len(sent) == 1


def test_unreadable_forge_is_said_and_retried(issues, monkeypatch):
    fake, sent = issues
    route(fake, [github_issue(1)])
    fake.routes[f"{GL}/users/owner/projects?archived=false&simple=true&per_page=100&page=1"] = 401
    assert oi.run() == ["GitLab could not be read (HTTP Error 401: error); its issues are missing."]
    title, body, _ = sent[0]
    assert title == "Open issues: 1 in 1 repository (weekly reminder)"
    assert body.endswith("\n\nGitLab could not be read (HTTP Error 401: error); its issues are missing.")
    # The list was incomplete: the next run sends it again.
    monkeypatch.setattr(oi.ny, "NOW", TUESDAY)
    route(fake, [github_issue(1)])
    assert oi.run() == []
    assert len(sent) == 2


def test_no_issues_sends_nothing(issues):
    fake, sent = issues
    route(fake)
    assert oi.run() == []
    assert sent == []
    assert json.load(open(oi.STATE))["last_sent"] == "2026-11-09"


def test_gitlab_group_namespace(issues, monkeypatch):
    fake, sent = issues
    only(monkeypatch, "GitLab")
    fake.routes[f"{GL}/groups/owner/issues?state=opened&per_page=100&page=1"] = [
        {
            "iid": 4,
            "title": "A group issue",
            "web_url": "https://gitlab.example/owner/sub/app/-/issues/4",
            "references": {"full": "owner/sub/app#4"},
            "created_at": ago(3),
        }
    ]
    oi.run()
    assert sent[0][1].startswith("GitLab owner/sub/app\n- #4 A group issue\n")


def test_gitlab_other_errors_fail_the_forge(issues, monkeypatch):
    fake, sent = issues
    only(monkeypatch, "GitLab")
    fake.routes[f"{GL}/groups/owner/issues?state=opened&per_page=100&page=1"] = 500
    monkeypatch.setattr(oi.ny, "RETRY_DELAY", 0)
    assert oi.run() == ["GitLab could not be read (HTTP Error 500: error); its issues are missing."]


def test_needs_a_forge(issues, monkeypatch):
    only(monkeypatch)
    with pytest.raises(SystemExit, match="OPEN_ISSUES needs a forge"):
        oi.run()


def test_main_runs_it_when_on(monkeypatch):
    calls = []
    monkeypatch.setattr(ra, "NEEDS_YOU", "only")
    monkeypatch.setattr(ra.needs_you, "run", lambda: [])
    monkeypatch.setattr(ra.report, "ENABLED", False)
    monkeypatch.setattr(oi, "ENABLED", True)
    monkeypatch.setattr(oi, "run", lambda: calls.append("open issues") or [])
    ra.main()
    assert calls == ["open issues"]
