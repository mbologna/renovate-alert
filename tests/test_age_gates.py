"""The release-age checks: merged PRs younger than the age policy, and the configs' age gate exceptions."""

# The forges fixture comes from test_needs_you, so each test taking it redefines the import.
# ruff: noqa: F811

import base64
import datetime as dt
import json
import urllib.parse

import pytest
from test_needs_you import (
    FJ,
    GH,
    GL,
    GL_DASHBOARDS,
    QUIET_BODY,
    TUESDAY,
    Responses,
    at,
    dashboard,
    forges,  # noqa: F401 (a fixture)
    only,
    route_forgejo,
    route_github,
    route_gitlab,
)

from renovate_alert import needs_you as ny

PRESET = f"{GH}/repos/owner/.github/contents/renovate-config.json"
APP_CONFIG = f"{GH}/repos/owner/app/contents/renovate.json"


def contents(config, url="https://github.com/owner/app/blob/main/renovate.json"):
    text = config if isinstance(config, str) else json.dumps(config)
    return {"content": base64.b64encode(text.encode()).decode(), "html_url": url}


def marker(manager="regex", datasource="docker", package="", source=""):
    return f"<!-- ra manager={manager} datasource={datasource} package={package} source={source} -->"


def table(*rows):
    lines = [
        "This PR contains the following updates:",
        "",
        "| Package | Type | Update | Change | Released | Pending |",
        "|---|---|---|---|---|---|",
    ]
    lines += [
        f"| {package} | | {kind} | `{old}` → `{new}` | {released} | |" for package, kind, old, new, released in rows
    ]
    return "\n".join(lines + ["", "---", "", "### Configuration"])


def merged_pr(number, body, days=1, repo="owner/app", labels=()):
    merged = (TUESDAY - dt.timedelta(days=days)).isoformat().replace("+00:00", "Z")
    return {
        "number": number,
        "title": f"chore(deps): update thing {number}",
        "html_url": f"https://github.com/{repo}/pull/{number}",
        "repository_url": f"{GH}/repos/{repo}",
        "pull_request": {"merged_at": merged},
        "body": body,
        "labels": [{"name": name} for name in labels],
    }


def merged_search(since_days=3):
    since = (TUESDAY - dt.timedelta(days=since_days)).date().isoformat()
    query = urllib.parse.quote(f"is:pr is:merged author:app/renovate user:owner merged:>={since}")
    return f"{GH}/search/issues?q={query}&per_page=100&page=1"


def released(days):
    return (TUESDAY - dt.timedelta(days=days)).date().isoformat()


@pytest.fixture
def github_only(forges, monkeypatch):
    fake, sent = forges
    only(monkeypatch, "GitHub")
    monkeypatch.setattr(ny, "OWN_PATTERN", "mbologna/")
    monkeypatch.setattr(ny, "OWN_DATASOURCES", {"custom.ghcr-packages"})
    monkeypatch.setattr(ny, "CONFIG_PRESETS", [("owner/.github", "renovate-config.json")])
    route_github(fake, [], dashboards=[dashboard(body=QUIET_BODY)])
    fake.routes[PRESET] = contents(
        {"packageRules": []}, "https://github.com/owner/.github/blob/main/renovate-config.json"
    )
    fake.routes[APP_CONFIG] = contents({"packageRules": []})
    return fake, sent


@pytest.mark.parametrize(
    ("patterns", "value", "matched"),
    [
        (["lscr.io/linuxserver/qbittorrent"], "lscr.io/linuxserver/qbittorrent", True),
        (["lscr.io/linuxserver/qbittorrent"], "lscr.io/linuxserver/qbittorrent-extra", False),
        (["**/mbologna/**"], "ghcr.io/mbologna/app", True),
        (["**/mbologna/**"], "mbologna/app", True),
        (["ghcr.io/*"], "ghcr.io/owner/app", False),
        (["ghcr.io/**"], "ghcr.io/owner/app", True),
        (["ghcr.io/mbologna/*", "!ghcr.io/mbologna/auto-release"], "ghcr.io/mbologna/auto-release", False),
        (["ghcr.io/mbologna/*", "!ghcr.io/mbologna/auto-release"], "ghcr.io/mbologna/app", True),
        (["!ghcr.io/mbologna/**"], "docker.io/library/python", True),
        (["/^PYTHON$/i"], "python", True),
        (["/^v\\d/"], "python", False),
        ("node", "node", True),
        (["python?"], "python3", True),
    ],
)
def test_list_matches(patterns, value, matched):
    assert ny.list_matches(patterns, value) is matched


@pytest.mark.parametrize(
    ("value", "days"),
    [
        ("7 days", 7),
        ("1 minute", 1 / 1440),
        ("2 weeks", 14),
        ("36 hours", 1.5),
        ("1 month", 30),
        ("0 days", 0),
        (None, None),
        ("soon", None),
        ("3 fortnights", None),
    ],
)
def test_gate_days(value, days):
    assert ny.gate_days(value) == days


def test_policy_days():
    assert ny.policy_days("patch") == 7
    assert ny.policy_days("major") == 30
    assert ny.policy_days("digest", "github-actions", "github-tags") == 7
    assert ny.policy_days("digest", "kubernetes", "docker") == 2
    assert ny.policy_days("digest", "regex", "git-refs") is None
    assert ny.policy_days("digest") == 2  # datasource unknown: the image policy
    assert ny.policy_days("pin") is None


@pytest.mark.parametrize(
    ("rule", "short", "waived"),
    [
        # The preset's base rule for every digest: refined per datasource later, so not an exception.
        (
            {
                "matchUpdateTypes": ["digest", "pinDigest"],
                "minimumReleaseAge": "1 minute",
                "minimumReleaseAgeBehaviour": "timestamp-optional",
            },
            [],
            False,
        ),
        ({"matchUpdateTypes": ["patch", "pin"], "minimumReleaseAge": "7 days"}, [], False),
        (
            {"matchDepNames": ["ubuntu/squid"], "matchUpdateTypes": ["digest"], "minimumReleaseAge": "1 day"},
            [("digest", 2)],
            False,
        ),
        (
            {"matchManagers": ["github-actions"], "matchUpdateTypes": ["digest"], "minimumReleaseAge": "3 days"},
            [("digest", 7)],
            False,
        ),
        (
            {"matchDatasources": ["git-refs"], "matchUpdateTypes": ["digest"], "minimumReleaseAge": "1 minute"},
            [],
            False,
        ),
        (
            {"matchDatasources": ["custom.dockerhub-suffix"], "minimumReleaseAge": "3 days"},
            [("patch", 7), ("minor", 14), ("major", 30)],
            False,
        ),
        (
            {"matchDatasources": ["custom.kodi"], "minimumReleaseAge": "0 days"},
            [("patch", 7), ("minor", 14), ("major", 30)],
            False,
        ),
        (
            {
                "matchPackageNames": ["x"],
                "minimumReleaseAge": "30 days",
                "minimumReleaseAgeBehaviour": "timestamp-optional",
            },
            [],
            True,
        ),
        ({"matchPackageNames": ["x"], "minimumReleaseAge": "never"}, [], False),
    ],
)
def test_rule_findings(rule, short, waived):
    assert ny.rule_findings(rule) == (short, waived)


def test_exception_rules_skip_own_disabled_and_compliant(monkeypatch):
    monkeypatch.setattr(ny, "OWN_PATTERN", "mbologna/")
    monkeypatch.setattr(ny, "OWN_DATASOURCES", {"custom.ghcr-packages"})
    config = {
        "minimumReleaseAge": "1 day",
        "packageRules": [
            {"matchPackageNames": ["**/mbologna/**"], "minimumReleaseAge": "1 minute"},
            {"matchSourceUrls": ["https://github.com/mbologna/**"], "minimumReleaseAge": "1 minute"},
            {"matchDatasources": ["custom.ghcr-packages"], "minimumReleaseAge": "1 minute"},
            # matchers AND: the source URL alone limits the rule to own builds
            {
                "matchDepNames": ["/^thelounge-/"],
                "matchSourceUrls": ["https://github.com/mbologna/**"],
                "minimumReleaseAge": "1 minute",
            },
            {"matchPackageNames": ["tailscale-operator"], "minimumReleaseAge": "3 days", "enabled": False},
            {"matchPackageNames": ["tailscale-operator"], "minimumReleaseAge": "3 days"},
            {"matchUpdateTypes": ["major"], "minimumReleaseAge": "30 days"},
        ],
    }
    found = ny.exception_rules(config)
    assert [(n, short) for n, _, short, _ in found] == [
        (None, [("patch", 7), ("minor", 14), ("major", 30)]),
        (5, [("patch", 7), ("minor", 14), ("major", 30)]),
    ]
    monkeypatch.setattr(ny, "OWN_PATTERN", "")
    monkeypatch.setattr(ny, "OWN_DATASOURCES", set())
    assert len(ny.exception_rules(config)) == 6  # no own builds without OWN_PATTERN and OWN_DATASOURCES


def test_table_rows_and_row_update():
    body = (
        table(
            (
                "[python](https://python.org) ([source](https://github.com/python/cpython))",
                "patch",
                "3.15.1",
                "3.15.2",
                released(3) + marker("dockerfile", "custom.dockerhub-suffix", "library/python:-slim"),
            ),
            ("plainname", "minor", "1.0", "1.1", "—"),
        )
        + "\n| not | the | table |"
    )
    rows = ny.table_rows(body)
    assert len(rows) == 2
    first = ny.row_update(rows[0])
    assert first["depName"] == "python"
    assert first["packageName"] == "library/python:-slim"
    assert first["datasource"] == "custom.dockerhub-suffix"
    assert first["manager"] == "dockerfile"
    assert first["source"] is None
    assert first["released"] == TUESDAY.date() - dt.timedelta(days=3)
    assert first["marked"]
    second = ny.row_update(rows[1])
    assert (second["depName"], second["released"], second["marked"]) == ("plainname", None, False)
    assert ny.table_rows("no table here") == []


def no_rules():
    return []


def finding(row, rules=no_rules):
    return ny.row_finding("GitHub", "owner/app", "https://github.com/owner/app/pull/1", row, TUESDAY.date(), rules)


def row(kind="patch", days=3, package="python", mark=None, change=("1.0.0", "1.0.1")):
    when = "—" if days is None else released(days)
    return {
        "Package": package,
        "Update": kind,
        "Change": f"`{change[0]}` → `{change[1]}`",
        "Released": when + (marker() if mark is None else mark),
    }


def test_row_finding_day_boundary():
    # Released 7 days before the merge date: the gate held.
    assert finding(row(days=7)) is None
    found = finding(row(days=6))
    assert found["title"] == "python 1.0.0 → 1.0.1"
    assert found["status"] == "merged 6 days after its release; policy 7 days (patch)"
    assert found["reasons"] == [f"{ny.MERGED_YOUNG}: python 1.0.0 → 1.0.1"]
    assert finding(row("major", 29))["status"] == "merged 29 days after its release; policy 30 days (major)"
    assert finding(row("minor", 1))["status"] == "merged 1 day after its release; policy 14 days (minor)"


def test_row_finding_skips_own_structural_and_unknown(monkeypatch):
    monkeypatch.setattr(ny, "OWN_PATTERN", "mbologna/")
    assert finding(row(package="[mbologna/.github](https://github.com/mbologna/.github)", days=0)) is None
    assert finding(row(days=0, mark=marker(source="https://github.com/mbologna/thelounge-theme-chat"))) is None
    assert finding(row(days=0, mark=marker(package="ghcr.io/mbologna/app"))) is None
    assert finding(row("lockFileMaintenance", days=None)) is None
    assert finding(row("pinDigest", days=0)) is None
    assert finding(row("something-new", days=0)) is None


def test_row_finding_digests():
    # Digests: images 2 days, GitHub Actions 7, others no policy; no date is fine for a rebuild.
    assert finding(row("digest", 1))["status"] == "merged 1 day after its release; policy 2 days (digest)"
    assert finding(row("digest", 2)) is None
    actions = marker("github-actions", "github-tags")
    assert (
        finding(row("digest", 5, mark=actions))["status"] == "merged 5 days after its release; policy 7 days (digest)"
    )
    assert finding(row("digest", 0, mark=marker("regex", "git-refs"))) is None
    assert finding(row("digest", None)) is None


def test_row_finding_without_a_release_date():
    found = finding(row("patch", None))
    assert found["status"] == "merged with no release date; policy 7 days (patch)"


def test_row_finding_without_the_marker_is_a_note():
    found = finding(row("patch", 1, mark=""))
    assert found["reasons"] == [ny.AGE_UNCHECKED]
    assert "predates the release-age marker" in found["note"]
    assert ny.informational(found)
    assert finding(row("patch", 8, mark="")) is None


def test_row_finding_exceptions_excuse_only_what_they_allow():
    kodi = {"matchDatasources": ["custom.kodi"], "minimumReleaseAge": "0 days"}
    tailscale = {"matchPackageNames": ["tailscale-operator"], "minimumReleaseAge": "3 days"}
    waiver = {"matchDepNames": ["undated"], "minimumReleaseAgeBehaviour": "timestamp-optional"}
    rules = [(kodi, 0, False), (tailscale, 3, False), (waiver, None, True)]

    def check(r):
        return finding(r, rules=lambda: rules)

    assert check(row(days=0, mark=marker(datasource="custom.kodi"))) is None
    # Whole days: 3 days by the dates may be a little less, but the 3-day rule may have held; 2 can't have.
    assert check(row(days=3, package="tailscale-operator", mark=marker("argocd", "helm", "tailscale-operator"))) is None
    assert check(row(days=2, package="tailscale-operator", mark=marker("argocd", "helm", "tailscale-operator")))
    assert check(row(days=None, package="undated")) is None
    assert check(row(days=1, package="undated"))  # the waiver excuses a missing date, not a short wait
    assert check(row(days=1, package="other"))


def test_merged_age_alerts_once_with_its_exceptions_read_from_the_configs(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "MERGED_AGE", True)
    preset = {"packageRules": [{"matchDatasources": ["custom.kodi"], "minimumReleaseAge": "0 days"}]}
    app = {"packageRules": [{"matchPackageNames": ["tailscale-operator"], "minimumReleaseAge": "3 days"}]}
    fake.routes[PRESET] = contents(preset)
    fake.routes[APP_CONFIG] = contents(app)
    body = table(
        ("[traefik](https://traefik.io)", "patch", "3.6.1", "3.6.2", released(4) + marker("helm", "helm", "traefik")),
        ("skin.arctic", "minor", "3.3.11", "3.3.12", released(1) + marker("regex", "custom.kodi", "skin.arctic")),
        (
            "tailscale-operator",
            "minor",
            "1.90.0",
            "1.92.0",
            released(4) + marker("argocd", "helm", "tailscale-operator"),
        ),
        ("old", "patch", "1.0.0", "1.0.1", released(30) + marker()),
    )
    fake.routes[merged_search()] = {"total_count": 2, "items": [merged_pr(5, body), merged_pr(4, table(), days=5)]}
    assert ny.run() == []
    title, text = sent[0]
    assert title == "Renovate: 1 item(s) need you, 1 new"
    assert text == (
        "GitHub owner/app\n"
        "- traefik 3.6.1 → 3.6.2\n"
        "  merged 3 days after its release; policy 7 days (patch) (new)\n"
        "  https://github.com/owner/app/pull/5"
    )
    ny.run()  # the next run: nothing new
    assert len(sent) == 1


def test_merged_age_reads_no_config_when_nothing_is_young(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "MERGED_AGE", True)
    del fake.routes[PRESET], fake.routes[APP_CONFIG]
    body = table(("traefik", "patch", "3.6.1", "3.6.2", released(9) + marker()))
    fake.routes[merged_search()] = {"total_count": 1, "items": [merged_pr(5, body)]}
    assert ny.run() == []
    assert sent == []


def test_merged_age_leaves_out_security_fixes(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "MERGED_AGE", True)
    body = table(("traefik", "patch", "3.6.1", "3.6.2", released(1) + marker()))
    fake.routes[merged_search()] = {
        "total_count": 3,
        "items": [
            # Expedited by image-cve-alert: labelled security, its proof in a comment the body doesn't carry.
            merged_pr(5, body, labels=("automerge", "security")),
            merged_pr(6, body, labels=("security",)),
            merged_pr(7, body, labels=("automerge",)),
        ],
    }
    ny.run()
    assert "pull/7" in sent[0][1]
    assert "pull/5" not in sent[0][1] and "pull/6" not in sent[0][1]
    assert sent[0][0] == "Renovate: 1 item(s) need you, 1 new"


def test_merged_age_lookback_is_configurable(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "MERGED_AGE", True)
    monkeypatch.setattr(ny, "MERGED_AGE_LOOKBACK_DAYS", 7)
    body = table(("traefik", "patch", "3.6.1", "3.6.2", released(7) + marker()))
    # GitHub's search goes by day: a PR merged earlier that day is outside the window.
    early = merged_pr(5, body, days=7.5)
    fake.routes[merged_search(7)] = {"total_count": 1, "items": [early, merged_pr(6, body, days=6)]}
    ny.run()
    assert "pull/6" in sent[0][1]
    assert "pull/5" not in sent[0][1]


def test_merged_age_on_gitlab(forges, monkeypatch):
    fake, sent = forges
    only(monkeypatch, "GitLab")
    monkeypatch.setattr(ny, "MERGED_AGE", True)
    route_gitlab(fake)
    since = urllib.parse.quote((TUESDAY - dt.timedelta(days=3)).isoformat())
    query = f"merge_requests?state=merged&updated_after={since}&per_page=100&page=1"
    fake.routes[f"{GL}/groups/owner/{query}"] = 404
    young = table(("python", "minor", "3.14", "3.15", released(2) + marker()))
    mr = {
        "references": {"full": "owner/app!3"},
        "web_url": "https://gitlab.example/owner/app/-/merge_requests/3",
        "merged_at": (TUESDAY - dt.timedelta(days=1)).isoformat(),
        "description": young,
    }
    fake.routes[f"{GL}/projects/11/{query}"] = [
        mr | {"source_branch": "renovate/python-3.x", "labels": ["automerge"]},
        mr
        | {
            "source_branch": "renovate/syncthing-2.x",
            "labels": ["automerge", "dependencies", "security"],
            "web_url": "https://gitlab.example/owner/app/-/merge_requests/5",
        },
        mr | {"source_branch": "feature/x", "web_url": "https://gitlab.example/owner/app/-/merge_requests/4"},
        mr | {"source_branch": "renovate/old", "merged_at": (TUESDAY - dt.timedelta(days=4)).isoformat()},
    ]
    fake.routes[f"{GL}/groups/owner/issues?state=opened&in=title&search=Dependency%20Dashboard&per_page=100&page=1"] = (
        404
    )
    fake.routes[f"{GL}/projects/11/{GL_DASHBOARDS}"] = []
    ny.run()
    assert sent[0][1] == (
        "GitLab owner/app\n"
        "- python 3.14 → 3.15\n"
        "  merged 1 day after its release; policy 14 days (minor) (new)\n"
        "  https://gitlab.example/owner/app/-/merge_requests/3"
    )


def test_merged_age_on_forgejo_stops_at_the_window(forges, monkeypatch):
    fake, sent = forges
    only(monkeypatch, "Forgejo")
    monkeypatch.setattr(ny, "MERGED_AGE", True)
    route_forgejo(fake)
    young = table(("traefik", "major", "38.0.0", "39.0.0", released(10) + marker()))

    def pr(number, days, ref="renovate/traefik-39.x", merged=True):
        stamp = (TUESDAY - dt.timedelta(days=days)).isoformat()
        return {
            "number": number,
            "html_url": f"https://forgejo.example/owner/site/pulls/{number}",
            "head": {"ref": ref},
            "merged_at": stamp if merged else None,
            "updated_at": stamp,
            "body": young,
        }

    first = [pr(10, 1), pr(9, 1, ref="fix/x"), pr(8, 1, merged=False)] + [pr(100 + n, 2) for n in range(47)]
    fake.routes[f"{FJ}/repos/owner/site/contents/renovate.json"] = contents({})
    url = f"{FJ}/repos/owner/site/pulls?state=closed&sort=recentupdate&limit=50&page="
    fake.routes[url + "1"] = first
    fake.routes[url + "2"] = [pr(7, 4)] * 50  # all older than the window: the last page read
    ny.run()
    assert (
        "Forgejo owner/site\n- traefik 38.0.0 → 39.0.0\n  merged 9 days after its release; policy 30 days" in sent[0][1]
    )
    assert sent[0][0] == "Renovate: 48 item(s) need you, 48 new"
    assert all("page=3" not in req.full_url for req, _ in fake.requests)


def test_age_exceptions_new_then_every_fourth_monday(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "AGE_EXCEPTIONS", True)
    preset = {
        "packageRules": [
            {
                "matchUpdateTypes": ["digest", "pinDigest"],
                "minimumReleaseAge": "1 minute",
                "minimumReleaseAgeBehaviour": "timestamp-optional",
            },
            {"matchPackageNames": ["**/mbologna/**"], "minimumReleaseAge": "1 minute"},
        ]
    }
    app = {
        "packageRules": [
            {"description": "No dated source.", "matchDatasources": ["custom.kodi"], "minimumReleaseAge": "0 days"}
        ]
    }
    fake.routes[PRESET] = contents(preset)
    fake.routes[APP_CONFIG] = contents(app)
    assert ny.run() == []
    title, text = sent[0]
    assert title == "Renovate: 1 item(s) need you, 1 new"
    assert text == (
        "GitHub owner/app renovate.json\n"
        "- custom.kodi: minimumReleaseAge 0 days (policy 7 days for patch, 14 days for minor, 30 days for major)\n"
        "  age gate below policy (new)\n"
        "  No dated source.\n"
        "  https://github.com/owner/app/blob/main/renovate.json"
    )
    for day in range(1, 28):  # the next days and Mondays: nothing
        at(monkeypatch, TUESDAY.date() + dt.timedelta(days=day))
        ny.run()
    assert len(sent) == 1
    at(monkeypatch, TUESDAY.date() + dt.timedelta(days=34))  # four weeks on, a Monday
    ny.run()
    ny.run()
    assert len(sent) == 2
    assert sent[1][0] == "Renovate: 1 item(s) need you (config exception reminder)"
    # A new rule: all of them again, the new one flagged.
    app["packageRules"].append({"matchPackageNames": ["tailscale-operator"], "minimumReleaseAge": "3 days"})
    fake.routes[APP_CONFIG] = contents(app)
    at(monkeypatch, TUESDAY.date() + dt.timedelta(days=35))
    ny.run()
    assert sent[2][0] == "Renovate: 2 item(s) need you, 1 new"
    assert sent[2][1].count("(new)") == 1
    # A rule that goes leaves the state, so it would count as new again.
    app["packageRules"].pop()
    fake.routes[APP_CONFIG] = contents(app)
    ny.run()
    assert len(json.load(open(ny.STATE))["exceptions_sent"]) == 1


def test_age_exceptions_go_with_the_problems_not_the_info_message(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "AGE_EXCEPTIONS", True)
    monkeypatch.setattr(ny, "INFO_URL", "http://apprise.example/notify/info")
    silent = []
    monkeypatch.setattr(ny.report, "post_silent", lambda url, title, body: silent.append(title) or True)
    fake.routes[APP_CONFIG] = contents({"packageRules": [{"matchPackageNames": ["x"], "minimumReleaseAge": "1 day"}]})
    ny.run()
    assert sent[0][0] == "Renovate: 1 item(s) need you, 1 new"
    assert silent == []


def test_age_exceptions_undelivered_are_retried(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "AGE_EXCEPTIONS", True)
    fake.routes[APP_CONFIG] = contents({"packageRules": [{"matchPackageNames": ["x"], "minimumReleaseAge": "1 day"}]})
    monkeypatch.setattr(ny, "notify", lambda *a: False)
    assert ny.run() == ["Apprise did not accept the needs-you message; it is retried next run."]
    assert json.load(open(ny.STATE))["exceptions_pending"] is True
    monkeypatch.setattr(ny, "notify", lambda url, title, body, type_: sent.append((title, body)) or True)
    at(monkeypatch, TUESDAY.date() + dt.timedelta(days=1))
    ny.run()
    assert sent[0][0] == "Renovate: 1 item(s) need you, 1 new"


def test_age_exceptions_unreadable_and_missing_configs(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "AGE_EXCEPTIONS", True)
    route_github(
        fake, [], dashboards=[dashboard(days=1), dashboard("owner/json5", days=1), dashboard("owner/other", title="x")]
    )
    fake.routes[APP_CONFIG] = contents("{packageRules: [], // JSON5\n}")
    for path in ny.CONFIG_FILES:
        fake.routes[f"{GH}/repos/owner/json5/contents/{urllib.parse.quote(path)}"] = 404
    ny.run()
    text = sent[0][1]
    assert "- Renovate config not read\n  renovate.json isn't plain JSON (JSON5?)" in text
    assert "GitHub owner/json5\n- Renovate config not read\n  no Renovate config found at renovate.json" in text
    assert "https://github.com/owner/json5\n" in text + "\n"


def test_age_exceptions_and_holds_read_each_config_once(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "AGE_EXCEPTIONS", True)
    monkeypatch.setattr(ny, "VERSION_HOLDS", True)
    monkeypatch.setattr(ny, "MERGED_AGE", True)
    fake.routes[merged_search()] = {
        "total_count": 1,
        "items": [merged_pr(5, table(("x", "patch", "1", "2", released(1) + marker())))],
    }
    app = {"packageRules": [{"matchPackageNames": ["qbittorrent"], "allowedVersions": "/^5\\.2\\./"}]}
    preset = {"packageRules": [{"matchDepNames": ["opensuse/leap"], "allowedVersions": "<42"}]}
    fake.routes[APP_CONFIG] = contents(app)
    fake.routes[PRESET] = contents(preset, "https://github.com/owner/.github/blob/main/renovate-config.json")
    assert ny.run() == []
    assert sum(req.full_url == APP_CONFIG for req, _ in fake.requests) == 1
    text = sent[0][1]
    assert "GitHub owner/.github renovate-config.json\n- opensuse/leap: allowedVersions <42" in text
    assert "GitHub owner/app renovate.json\n- qbittorrent: allowedVersions /^5\\.2\\./" in text
    assert "- x 1 → 2\n  merged 0 days after its release" in text


def test_configs_on_gitlab_and_forgejo(forges, monkeypatch):
    fake, sent = forges
    monkeypatch.setattr(ny, "AGE_EXCEPTIONS", True)
    only(monkeypatch, "GitLab", "Forgejo")
    route_gitlab(fake)
    route_forgejo(fake)
    fake.routes[f"{GL}/groups/owner/issues?state=opened&in=title&search=Dependency%20Dashboard&per_page=100&page=1"] = [
        {"title": ny.DASHBOARD_TITLE, "references": {"full": "owner/bot#1"}}
    ]
    rule = {"packageRules": [{"matchPackageNames": ["x"], "minimumReleaseAge": "1 day"}]}
    fake.routes[f"{GL}/projects/owner%2Fbot/repository/files/renovate.json?ref=HEAD"] = contents(rule)
    fake.routes[f"{FJ}/repos/owner/site/contents/renovate.json"] = 404
    fake.routes[f"{FJ}/repos/owner/site/contents/.github/renovate.json"] = contents(
        rule, "https://forgejo.example/owner/site/src/branch/main/.github/renovate.json"
    )
    ny.run()
    text = sent[0][1]
    assert "Forgejo owner/site .github/renovate.json\n- x: minimumReleaseAge 1 day" in text
    assert "GitLab owner/bot renovate.json\n- x: minimumReleaseAge 1 day" in text
    assert "https://gitlab.example/owner/bot/-/blob/HEAD/renovate.json" in text


def test_configs_unreadable_keep_the_last_read(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "AGE_EXCEPTIONS", True)
    fake.routes[APP_CONFIG] = Responses(
        contents({"packageRules": [{"matchPackageNames": ["x"], "minimumReleaseAge": "1 day"}]}), 500, 500
    )
    ny.run()
    at(monkeypatch, TUESDAY.date() + dt.timedelta(days=1))
    failures = ny.run()
    assert failures == [
        "Config exceptions could not be read (HTTP Error 500: error); its exceptions are as of the last check."
    ]
    assert len(sent) == 1


def test_top_level_gate_names_all_packages(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "AGE_EXCEPTIONS", True)
    fake.routes[APP_CONFIG] = contents({"minimumReleaseAge": "0 days"})
    ny.run()
    assert "- all packages (top level): minimumReleaseAge 0 days" in sent[0][1]


def test_waived_gate_is_an_exception(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "AGE_EXCEPTIONS", True)
    rule = {
        "matchPackageNames": ["x"],
        "minimumReleaseAge": "7 days",
        "minimumReleaseAgeBehaviour": "timestamp-optional",
    }
    fake.routes[APP_CONFIG] = contents({"packageRules": [rule]})
    ny.run()
    assert (
        "- x: minimumReleaseAgeBehaviour timestamp-optional\n  age gate waived for releases without a date"
        in sent[0][1]
    )


def test_rule_without_names_is_named_by_index():
    assert ny.rule_name(3, {"matchFileNames": ["a"]}) == "packageRules[3]"
    assert ny.rule_name(3, {"matchManagers": ["npm"]}) == "npm"


def test_glob_double_star_inside_a_segment():
    assert ny.list_matches(["ghcr.io/mbologna/app**"], "ghcr.io/mbologna/app-x/y")
    assert not ny.list_matches(["ghcr.io/mbologna/app**"], "ghcr.io/mbologna/other")


def test_gitlab_listing_other_errors_raise(forges, monkeypatch):
    fake, sent = forges
    fake.routes[f"{GL}/groups/owner/issues?x=1&per_page=100&page=1"] = 403
    with pytest.raises(ny.urllib.error.HTTPError):
        ny.gitlab_listing("issues?x=1")


def test_merged_age_findings_ask_no_review(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "MERGED_AGE", True)
    monkeypatch.setattr(ny, "REVIEWER", "someone")
    body = table(("traefik", "patch", "3.6.1", "3.6.2", released(2) + marker()))
    fake.routes[merged_search()] = {"total_count": 1, "items": [merged_pr(5, body)]}
    assert ny.run() == []
    assert len(sent) == 1
    assert not any("requested_reviewers" in req.full_url for req, _ in fake.requests)


OWN_NAMES = [
    "mbologna/**",
    "ghcr.io/mbologna/**",
    "registry.gitlab.com/mbologna/**",
    "https://github.com/mbologna/**",
    "thelounge-theme-chat",
]


def test_own_names_are_anchored(monkeypatch):
    monkeypatch.setattr(ny, "OWN_NAMES", OWN_NAMES)
    assert ny.own("mbologna/.github") and ny.own("ghcr.io/mbologna/app") and ny.own("thelounge-theme-chat")
    assert ny.own(None, "registry.gitlab.com/mbologna/qbittorrent-tools/windows-iso-fetcher")
    # mbologna anywhere else is someone else's name
    for name in (
        "ghcr.io/attacker/mbologna/payload",
        "registry.gitlab.com/x/mbologna/img",
        "quay.io/mbologna/x",
        "attacker/mbologna",
        "mbologna-fan/x",
    ):
        assert not ny.own(name), name
    # a source URL comes from the package's own metadata: never proof of ownership
    assert not ny.own("left-pad", urls=("https://github.com/mbologna/left-pad",))


def test_row_finding_own_names(monkeypatch):
    monkeypatch.setattr(ny, "OWN_NAMES", OWN_NAMES)
    assert finding(row(package="[mbologna/.github](https://github.com/mbologna/.github)", days=0)) is None
    assert finding(row(days=0, mark=marker(package="ghcr.io/mbologna/app"))) is None
    assert finding(row(package="thelounge-theme-chat", days=0)) is None
    # a foreign package claiming a mbologna source, merged the day it came out, is flagged
    assert finding(row(days=0, mark=marker(source="https://github.com/mbologna/x"))) is not None


def test_own_rule_with_own_names(monkeypatch):
    monkeypatch.setattr(ny, "OWN_NAMES", OWN_NAMES)
    assert ny.own_rule({"matchPackageNames": ["mbologna/**", "ghcr.io/mbologna/**"]})
    assert ny.own_rule(
        {
            "matchDatasources": ["npm"],
            "matchPackageNames": ["thelounge-theme-chat"],
            "matchSourceUrls": ["https://github.com/mbologna/**"],
        }
    )
    assert not ny.own_rule({"matchPackageNames": ["**/mbologna/**"]})  # loose: matches other people's names
    assert not ny.own_rule({"matchSourceUrls": ["https://github.com/mbologna/**"]})  # a source URL alone


@pytest.mark.parametrize(
    ("rule", "asks"),
    [
        ({"automerge": False}, ["automerge false"]),
        ({"labels": ["dependencies", "manual-review"]}, ["manual-review label"]),
        ({"addLabels": "manual-review"}, ["manual-review label"]),
        ({"reviewers": ["owner"]}, ["reviewers"]),
        ({"dependencyDashboardApproval": True}, ["dashboard approval"]),
        ({"automerge": False, "labels": ["manual-review"]}, ["automerge false", "manual-review label"]),
        ({"automerge": True, "labels": ["automerge"], "reviewers": []}, []),
    ],
)
def test_person_asks(rule, asks):
    assert ny.person_asks(rule) == asks


def test_review_rules_cover_top_level_objects_and_rules_not_disabled_ones():
    config = {
        "automerge": False,
        "major": {"dependencyDashboardApproval": True},
        "packageRules": [
            {"matchDatasources": ["custom.kodi-release"], "automerge": False},
            {"matchPackageNames": ["x"], "automerge": False, "enabled": False},
            {"matchPackageNames": ["y"], "automerge": True},
        ],
    }
    assert [(name, asks) for name, _, asks in ny.review_rules(config)] == [
        ("all packages (top level)", ["automerge false"]),
        ("major", ["dashboard approval"]),
        ("custom.kodi-release", ["automerge false"]),
    ]


def test_manual_review_rules_listed_with_the_exceptions(forges, monkeypatch):
    fake, sent = forges
    monkeypatch.setattr(ny, "MANUAL_REVIEW_RULES", True)
    only(monkeypatch, "GitLab")
    route_gitlab(fake)
    fake.routes[f"{GL}/groups/owner/issues?state=opened&in=title&search=Dependency%20Dashboard&per_page=100&page=1"] = [
        {"title": ny.DASHBOARD_TITLE, "references": {"full": "owner/infra#1"}}
    ]
    rule = {
        "description": "Kodi itself: a merge reinstalls Kodi everywhere.",
        "matchDatasources": ["custom.kodi-release"],
        "automerge": False,
        "labels": ["dependencies", "manual-review"],
        # an age gate exception, not listed: AGE_EXCEPTIONS is off
        "minimumReleaseAge": "0 days",
    }
    fake.routes[f"{GL}/projects/owner%2Finfra/repository/files/renovate.json?ref=HEAD"] = contents(
        {"packageRules": [rule]}
    )
    assert ny.run() == []
    title, text = sent[0]
    assert title == "Renovate: 1 item(s) need you, 1 new"
    assert text == (
        "GitLab owner/infra renovate.json\n"
        "- custom.kodi-release: automerge false, manual-review label\n"
        "  updates wait for a person (new)\n"
        "  Kodi itself: a merge reinstalls Kodi everywhere.\n"
        "  https://gitlab.example/owner/infra/-/blob/HEAD/renovate.json"
    )
    at(monkeypatch, TUESDAY.date() + dt.timedelta(days=1))
    ny.run()
    assert len(sent) == 1  # lasting: not again until it is new or four weeks on


def test_manual_review_rules_and_age_exceptions_together(github_only, monkeypatch):
    fake, sent = github_only
    monkeypatch.setattr(ny, "AGE_EXCEPTIONS", True)
    monkeypatch.setattr(ny, "MANUAL_REVIEW_RULES", True)
    rules = [
        {"matchPackageNames": ["x"], "minimumReleaseAge": "1 day"},
        {"matchPackageNames": ["y"], "reviewers": ["owner"]},
    ]
    fake.routes[APP_CONFIG] = contents({"packageRules": rules})
    ny.run()
    assert sent[0][0] == "Renovate: 2 item(s) need you, 2 new"
    assert "- y: reviewers\n  updates wait for a person (new)" in sent[0][1]
    assert "- x: minimumReleaseAge 1 day" in sent[0][1]


def test_accepted_refs_parse_owner_repo_and_rule():
    assert ny.accepted_refs(" owner/infra:custom.kodi-release ,owner/app:x,no-rule:, :y,plain") == {
        ("owner/infra", "custom.kodi-release"),
        ("owner/app", "x"),
    }
    assert ny.accepted_refs("") == set()


def accepted_setup(fake, monkeypatch):
    """Two exceptions in owner/app's config, the first one accepted."""
    monkeypatch.setattr(ny, "AGE_EXCEPTIONS", True)
    monkeypatch.setattr(ny, "MANUAL_REVIEW_RULES", True)
    monkeypatch.setattr(ny, "ACCEPTED_EXCEPTIONS", {("owner/app", "custom.kodi-release")})
    rules = [
        {"description": "Kodi itself.", "matchDatasources": ["custom.kodi-release"], "automerge": False},
        {"matchPackageNames": ["x"], "minimumReleaseAge": "1 day"},
    ]
    fake.routes[APP_CONFIG] = contents({"packageRules": rules})


def test_accepted_exceptions_go_with_the_silent_message(github_only, monkeypatch, capsys):
    fake, sent = github_only
    accepted_setup(fake, monkeypatch)
    monkeypatch.setattr(ny, "INFO_URL", "http://apprise.example/notify/info")
    silent = []
    monkeypatch.setattr(ny.report, "post_silent", lambda url, title, body: silent.append((title, body)) or True)
    assert ny.run() == []
    assert sent[0][0] == "Renovate: 1 item(s) need you, 1 new"
    assert "- x: minimumReleaseAge 1 day" in sent[0][1]
    assert "kodi" not in sent[0][1]
    assert silent == [
        (
            "Renovate: 1 item(s) wait for you, 1 new",
            "GitHub owner/app renovate.json\n"
            "- custom.kodi-release: automerge false\n"
            "  updates wait for a person, accepted (new)\n"
            "  Kodi itself.\n"
            "  https://github.com/owner/app/blob/main/renovate.json",
        )
    ]
    assert "Config exception (accepted): owner/app renovate.json: custom.kodi-release" in capsys.readouterr().out
    assert len(json.load(open(ny.STATE))["exceptions_sent"]) == 2
    at(monkeypatch, TUESDAY.date() + dt.timedelta(days=1))
    ny.run()
    assert (len(sent), len(silent)) == (1, 1)  # lasting: not again until new or four weeks on
    at(monkeypatch, TUESDAY.date() + dt.timedelta(days=34))  # four weeks on, a Monday
    ny.run()
    assert sent[1][0] == "Renovate: 1 item(s) need you (config exception reminder)"
    assert silent[1][0] == "Renovate: 1 item(s) wait for you (config exception reminder)"


def test_accepted_exceptions_stay_listed_without_a_silent_message(github_only, monkeypatch):
    fake, sent = github_only
    accepted_setup(fake, monkeypatch)
    ny.run()
    assert sent[0][0] == "Renovate: 2 item(s) need you, 2 new"
    assert "  updates wait for a person, accepted (new)" in sent[0][1]


def test_accepted_exceptions_undelivered_are_retried_with_the_rest(github_only, monkeypatch):
    fake, sent = github_only
    accepted_setup(fake, monkeypatch)
    monkeypatch.setattr(ny, "INFO_URL", "http://apprise.example/notify/info")
    silent = []
    monkeypatch.setattr(ny.report, "post_silent", lambda url, title, body: False)
    assert ny.run() == ["Apprise did not accept the needs-you message; it is retried next run."]
    state = json.load(open(ny.STATE))
    assert state["exceptions_pending"] is True
    assert "exceptions_last_sent" not in state
    assert len(state["exceptions_sent"]) == 1  # the problem's, delivered
    monkeypatch.setattr(ny.report, "post_silent", lambda url, title, body: silent.append(title) or True)
    at(monkeypatch, TUESDAY.date() + dt.timedelta(days=1))
    ny.run()
    assert silent == ["Renovate: 1 item(s) wait for you, 1 new"]
    assert json.load(open(ny.STATE))["exceptions_pending"] is False
