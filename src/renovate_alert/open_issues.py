"""A weekly reminder of the open issues on every forge, so none is forgotten.

With OPEN_ISSUES=on, the first run on a Monday lists the open issues of the
repositories the needs-you check reads (GitHub: GITHUB_OWNER's unarchived
repositories; GitLab: GITLAB_NAMESPACE's unarchived projects; Forgejo: each of
FORGEJO_REPOS), grouped by forge and repository, oldest first, and sends them as
one Apprise message of type info to OPEN_ISSUES_URL (default APPRISE_URL).
Renovate's Dependency Dashboard (an issue titled DASHBOARD_TITLE) is left out.

It is a message of its own, also with REPORT=on: open issues are no failure, so
they stay out of the report's list of what went bad. It goes out on the first
run after OPEN_ISSUES is switched on too, and on the run after one that wasn't
delivered or missed a forge it couldn't read. What was last sent is kept in
STATE_DIR/open-issues-state.json.
"""

import json
import os
import sys
import urllib.error
import urllib.parse

from renovate_alert import needs_you as ny
from renovate_alert.report import notify

ENABLED = ny.switch("OPEN_ISSUES")
URL = os.environ.get("OPEN_ISSUES_URL") or os.environ.get("APPRISE_URL", "")
STATE = os.path.join(
    os.environ.get("STATE_DIR") or os.environ.get("LOG_DIR", "/logs"),
    os.environ.get("OPEN_ISSUES_STATE_FILE", "open-issues-state.json"),
)


def issue(forge, repo, number, title, url, created):
    return {"forge": forge, "repo": repo, "number": number, "title": title, "url": url, "created": created}


def github():
    """The open issues in GITHUB_OWNER's unarchived repositories, private ones included."""
    query = f"is:issue is:open user:{ny.GITHUB_OWNER} archived:false"
    found = []
    for item in ny.search(query, ny.github_headers()):
        repo = item["repository_url"].split("/repos/", 1)[1]
        found.append(issue("GitHub", repo, item["number"], item["title"], item["html_url"], item["created_at"]))
    return found


def gitlab():
    """The open issues in GITLAB_NAMESPACE, a group (subgroups included) or a user's unarchived projects."""
    api, headers = ny.gitlab_api(), ny.gitlab_headers()
    namespace = urllib.parse.quote(ny.GITLAB_NAMESPACE, safe="")
    try:
        issues = ny.pages(f"{api}/groups/{namespace}/issues?state=opened", headers)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        # A user namespace has no issue listing of its own: go through its projects.
        projects = ny.pages(f"{api}/users/{namespace}/projects?archived=false&simple=true", headers)
        issues = [i for p in projects for i in ny.pages(f"{api}/projects/{p['id']}/issues?state=opened", headers)]
    found = []
    for item in issues:
        repo = item["references"]["full"].rsplit("#", 1)[0]
        found.append(issue("GitLab", repo, item["iid"], item["title"], item["web_url"], item["created_at"]))
    return found


def forgejo():
    """The open issues, not pull requests, in each of FORGEJO_REPOS."""
    api, headers = ny.forgejo_api(), {"Authorization": f"token {ny.FORGEJO_TOKEN}"}
    found = []
    for repo in ny.FORGEJO_REPOS:
        url = f"{api}/repos/{repo}/issues?state=open&type=issues"
        for item in ny.pages(url, headers, "limit", 50, ny.FORGEJO_TIMEOUT):
            found.append(issue("Forgejo", repo, item["number"], item["title"], item["html_url"], item["created_at"]))
    return found


def readers():
    """The forges with a token, as (name, reader)."""
    found = [
        (name, reader)
        for name, reader, token in (
            ("GitHub", github, ny.GITHUB_TOKEN and ny.GITHUB_OWNER),
            ("GitLab", gitlab, ny.GITLAB_TOKEN and ny.GITLAB_NAMESPACE),
            ("Forgejo", forgejo, ny.FORGEJO_TOKEN and ny.FORGEJO_URL and ny.FORGEJO_REPOS),
        )
        if token
    ]
    if not found:
        sys.exit("OPEN_ISSUES needs a forge: GITHUB_TOKEN, GITLAB_TOKEN or FORGEJO_TOKEN, with what it reads.")
    return found


def render(issues):
    lines, group = [], None
    for entry in sorted(issues, key=lambda e: (e["forge"], e["repo"], e["created"])):
        if (entry["forge"], entry["repo"]) != group:
            group = entry["forge"], entry["repo"]
            lines += [""] if lines else []
            lines.append(f"{entry['forge']} {entry['repo']}")
        days = ny.days_since(entry["created"])
        lines.append(f"- #{entry['number']} {entry['title']}")
        lines.append(f"  open {days} day{'' if days == 1 else 's'}, {entry['url']}")
    return "\n".join(lines)


def due(state):
    """Mondays, once; the first run after the reminder is on; and the run after one that wasn't delivered or
    missed a forge."""
    last = state.get("last_sent")
    if last is None or state.get("pending"):
        return True
    return ny.NOW.weekday() == 0 and last != ny.NOW.date().isoformat()


def run():
    """Send the reminder if it's due; return what failed, for the exit status."""
    try:
        with open(STATE) as f:
            state = json.load(f)
    except FileNotFoundError, json.JSONDecodeError:
        state = {}
    if not due(state):
        return []
    found, errors = [], []
    for name, reader in readers():
        try:
            found += [i for i in reader() if i["title"] != ny.DASHBOARD_TITLE]
        except (OSError, ValueError) as e:
            errors.append(f"{name} could not be read ({e}); its issues are missing.")
    delivered = True
    if found or errors:
        repos = len({(i["forge"], i["repo"]) for i in found})
        title = f"Open issues: {len(found)} in {repos} repositor{'y' if repos == 1 else 'ies'} (weekly reminder)"
        body = render(found) + "".join(f"\n\n{error}" for error in errors)
        delivered = notify(URL, title, body.strip(), "info")
    print(f"{len(found)} open issue(s)", *(i["url"] for i in found), *errors, sep="\n")
    # A forge that couldn't be read: the list is incomplete, so the next run sends it again.
    state["pending"] = not delivered or bool(errors)
    if delivered:
        state["last_sent"] = ny.NOW.date().isoformat()
    with open(STATE + ".tmp", "w") as f:
        json.dump(state, f, indent=1)
    os.replace(STATE + ".tmp", STATE)
    failures = errors[:]
    if not delivered:
        failures.append("Apprise did not accept the open issues reminder; it is retried next run.")
    return failures
