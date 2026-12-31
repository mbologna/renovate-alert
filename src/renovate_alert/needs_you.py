"""Renovate PRs that need a person: held for manual review, with red CI, or an automerge that never happened.

Everything else Renovate opens merges by itself, so these are the only PRs
worth a message. Reads the open Renovate PRs on GitHub, GitLab and Forgejo
(each forge only if its token is set) and sends one Apprise message listing
the ones that need you, grouped by forge and repository. A PR needs you if it
carries MANUAL_REVIEW_LABEL or lacks AUTOMERGE_LABEL, or if a check on its
head commit failed; pending checks and draft PRs don't count. On GitHub and
GitLab an automerge PR still open after STUCK_AUTOMERGE_DAYS needs you too:
something keeps it from merging that no failed check shows. On GitHub it
also lists a repository whose Dependency Dashboard still has updates awaiting
their schedule after DASHBOARD_STALE_DAYS without a change: the Renovate app
has not visited it for a whole schedule window. On GitHub and GitLab each
Repository Problem on a Dependency Dashboard is listed too, and so is a
failed lookup once the dashboard has shown it for DASHBOARD_WARNING_HOURS
(default 24): the registries sometimes miss a run and the next run clears it.
So is an update that has sat in its Pending Status Checks for
PENDING_DAYS. With OPEN_PR_DAYS set, the
PRs that aren't Renovate's join the list once they are that many days old.

A red PR is listed once its CI has stayed red for RED_PR_HOURS (default 24):
Renovate's own rebases and re-runs clear many failures first, and a green PR
waiting for its automerge is never listed before STUCK_AUTOMERGE_DAYS. With
NEEDS_YOU_INFO_URL set, the entries that wait for you without being a problem
(manual review, PRs that aren't Renovate's, the version holds) go there as a
silent message of their own, and APPRISE_URL gets the problems only. With
NEEDS_YOU_REVIEWER set, a PR listed as a problem gets that login as a reviewer.

With REBASE_RED_PR_HOURS set, a Renovate PR whose CI has stayed red that many
hours, or an automerge PR listed because it didn't merge and that has a merge
conflict, first gets Renovate's rebase checkbox ticked, once per PR ever: a
branch behind a main that already has the fix, or a lock file resolved before
its wheels were out, clears with nothing more. A green PR without a conflict is
listed but never rebased: a rebase can't unblock it (an automerge schedule, a
branch rule) and only costs a CI run. The PR stays off the list for that run,
as Renovate is about to replace its head; the new head's CI starts the
RED_PR_HOURS count again.

The message goes out when something new appears, and again every Monday as a
reminder while the list is not empty. Only the Monday one lists everything:
on other days the new entries come in full and the others as a count. The same
dashboard problem on several repositories is one entry naming them, without
Renovate's "WARN:" and "See debug logs" around it. What was last sent is kept in
STATE_DIR (default LOG_DIR)/needs-you-state.json, keyed by PR URL and reason, so a PR that merely
stays open is not repeated, and one that goes away and comes back is.

Five optional checks, each off unless switched on, add entries to the same
message with the same rules: GitLab CI minutes and project storage near the
quota (GITLAB_USAGE), GitHub Actions minutes of the private repositories near
the included minutes (GITHUB_USAGE), forge tokens close to expiry (TOKEN_EXPIRY), GitHub
workflows disabled for inactivity (DISABLED_WORKFLOWS), and every fourth
Monday the version holds (packageRules with allowedVersions) of every Renovate
config, or of HOLDS_REPO's alone, so none is forgotten (VERSION_HOLDS).
Two more watch the age policy (patch 7 days, minor 14, major 30, an image
digest 2, a GitHub Action digest 7): the Renovate PRs merged in the last
MERGED_AGE_LOOKBACK_DAYS before their update was that old (MERGED_AGE), read
row by row from the PR's update table, and the config rules that shorten or
waive the gate (AGE_EXCEPTIONS), listed when one is new and every fourth
Monday; a merged update such a rule allows isn't listed. MANUAL_REVIEW_RULES
lists, the same way, the config rules that send updates to a person: automerge
off, MANUAL_REVIEW_LABEL, reviewers or dashboard approval. Both leave out your
own builds (OWN_NAMES, OWN_DATASOURCES), and MERGED_AGE the PRs labelled
SECURITY_LABEL: security fixes merged early on purpose. The rules
ACCEPTED_EXCEPTIONS names, kept on purpose, go in NEEDS_YOU_INFO_URL's silent
message instead of the problems'.
"""

import base64
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from renovate_alert import report
from renovate_alert.report import notify

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
GITHUB_OWNER = os.environ.get("GITHUB_OWNER", "")
GITHUB_API = "https://api.github.com"
GITLAB_TOKEN = os.environ.get("GITLAB_TOKEN", "")
GITLAB_URL = os.environ.get("GITLAB_URL") or "https://gitlab.com"
GITLAB_NAMESPACE = os.environ.get("GITLAB_NAMESPACE", "")
FORGEJO_TOKEN = os.environ.get("FORGEJO_TOKEN", "")
FORGEJO_URL = os.environ.get("FORGEJO_URL", "")
FORGEJO_REPOS = [repo.strip() for repo in os.environ.get("FORGEJO_REPOS", "").split(",") if repo.strip()]
APPRISE_URL = os.environ.get("APPRISE_URL", "")
AUTOMERGE_LABEL = os.environ.get("AUTOMERGE_LABEL", "renovate-automerge")
MANUAL_REVIEW_LABEL = os.environ.get("MANUAL_REVIEW_LABEL", "manual-review")
DASHBOARD_TITLE = os.environ.get("DASHBOARD_TITLE") or "🤖 Renovate Dependency Dashboard"
DASHBOARD_STALE_DAYS = int(os.environ.get("DASHBOARD_STALE_DAYS") or 8)
# The dashboards GitLab's issue search looks for (title words; DASHBOARD_TITLE picks the exact ones).
DASHBOARD_SEARCH = urllib.parse.quote("Dependency Dashboard")
# An automerge PR on GitHub or GitLab still open after this many days, its CI
# not red: a required check that never reports, a conflict, a branch rule. On
# Forgejo the run log check reports these (OPEN_AUTOMERGE_DAYS). 0: off.
STUCK_AUTOMERGE_DAYS = int(os.environ.get("STUCK_AUTOMERGE_DAYS") or 8)
# The PRs that aren't Renovate's (a person's, another bot's), listed once they
# are this many days old, so none is forgotten. 0: off.
OPEN_PR_DAYS = int(os.environ.get("OPEN_PR_DAYS") or 0)
# A red Renovate PR is listed once its CI has stayed red this many hours: a
# rebase or re-run that Renovate does on its own often clears it first. 0: at once.
RED_PR_HOURS = int(os.environ.get("RED_PR_HOURS") or 24)
# Where the entries that wait for you but aren't problems go (manual review,
# PRs that aren't Renovate's, version holds), as a silent message: Apprise's
# tag info, as the report's good half. Empty: in the one message, as before.
INFO_URL = os.environ.get("NEEDS_YOU_INFO_URL", "")
# The login asked to review a PR that is listed as a problem (red, or an
# automerge that never happened). Empty: nobody is asked.
REVIEWER = os.environ.get("NEEDS_YOU_REVIEWER", "")
# A Renovate PR whose CI has stayed red this many hours, or an automerge PR
# listed as not merged that has a merge conflict, gets Renovate's rebase
# checkbox ticked, once per PR. A green PR without a conflict never is. 0: off.
REBASE_RED_PR_HOURS = int(os.environ.get("REBASE_RED_PR_HOURS") or 0)
# The merge states that mean a merge conflict: GitHub's mergeable_state and
# GitLab's detailed_merge_status (gitlab() also maps has_conflicts to it).
CONFLICT_STATES = {"dirty", "conflict"}
# A failed lookup on a Dependency Dashboard is listed once the dashboard has
# shown it this many hours: a registry that misses one run (a timeout, a rate
# limit) is looked up again on the next, which clears the warning. 0: at once.
DASHBOARD_WARNING_HOURS = int(os.environ.get("DASHBOARD_WARNING_HOURS") or 24)


def switch(name):
    """An on/off variable, off by default."""
    value = os.environ.get(name, "off").lower()
    if value not in ("on", "off"):
        sys.exit(f"{name} is on or off.")
    return value == "on"


# GitLab CI minutes and each project's storage against the free tier's quotas:
# 400 minutes a month, and 10 GiB of repository and LFS per project (the
# container registry counts against no limit).
GITLAB_USAGE = switch("GITLAB_USAGE")
GITLAB_MINUTES_QUOTA = int(os.environ.get("GITLAB_MINUTES_QUOTA") or 400)
GITLAB_MINUTES_WARN = int(os.environ.get("GITLAB_MINUTES_WARN") or 75)
GITLAB_MINUTES_PROJECTED_WARN = int(os.environ.get("GITLAB_MINUTES_PROJECTED_WARN") or 100)
# A projection from the first days of a month is mostly noise: one release
# build on the 1st projects to thirty.
GITLAB_MINUTES_PROJECT_AFTER_DAYS = int(os.environ.get("GITLAB_MINUTES_PROJECT_AFTER_DAYS") or 7)
GITLAB_STORAGE_LIMIT_GIB = float(os.environ.get("GITLAB_STORAGE_LIMIT_GIB") or 10)
GITLAB_STORAGE_WARN = int(os.environ.get("GITLAB_STORAGE_WARN") or 80)
# GitHub Actions minutes of GITHUB_OWNER's private repositories against the
# plan's included minutes (2,000 on Free; public repositories don't count). At
# a $0 spending limit, GitHub doesn't start a private repository's jobs once
# they're used up.
GITHUB_USAGE = switch("GITHUB_USAGE")
GITHUB_MINUTES_QUOTA = int(os.environ.get("GITHUB_MINUTES_QUOTA") or 2000)
GITHUB_MINUTES_WARN = int(os.environ.get("GITHUB_MINUTES_WARN") or 75)
GITHUB_MINUTES_PROJECTED_WARN = int(os.environ.get("GITHUB_MINUTES_PROJECTED_WARN") or 100)
GITHUB_MINUTES_PROJECT_AFTER_DAYS = int(os.environ.get("GITHUB_MINUTES_PROJECT_AFTER_DAYS") or 7)
# The GitHub and GitLab tokens' expiry dates.
TOKEN_EXPIRY = switch("TOKEN_EXPIRY")
TOKEN_EXPIRY_DAYS = int(os.environ.get("TOKEN_EXPIRY_DAYS") or 30)
# GitHub workflows disabled after 60 days without activity in the repository.
DISABLED_WORKFLOWS = switch("DISABLED_WORKFLOWS")
# The packageRules with allowedVersions in a Renovate config file, every fourth Monday.
VERSION_HOLDS = switch("VERSION_HOLDS")
HOLDS_FORGE = os.environ.get("HOLDS_FORGE", "forgejo").lower()
HOLDS_REPO = os.environ.get("HOLDS_REPO", "")
HOLDS_FILE = os.environ.get("HOLDS_FILE") or "renovate.json"
HOLDS_EVERY_DAYS = 28
# Release ages against the age policy, in days per update type (a GitHub
# Actions digest waits as long as a patch). MERGED_AGE: a Renovate PR merged
# before its update was that old. AGE_EXCEPTIONS: a Renovate config rule whose
# minimumReleaseAge is shorter than the policy, or that waives the gate.
MERGED_AGE = switch("MERGED_AGE")
AGE_EXCEPTIONS = switch("AGE_EXCEPTIONS")
# A Renovate config rule that sends updates to a person (automerge off,
# MANUAL_REVIEW_LABEL, reviewers, dashboard approval), listed with the age gate
# exceptions: the CI checks of a policy without manual reviews cover only the
# repositories that run them.
MANUAL_REVIEW_RULES = switch("MANUAL_REVIEW_RULES")


# The config exceptions the owner keeps on purpose, comma-separated
# owner/repo:rule references, a rule named as the list names it (any one of its
# names). Listed on the same schedule, but with NEEDS_YOU_INFO_URL set in its
# silent message instead of the problems', so an accepted rule doesn't page.
def accepted_refs(text):
    """ACCEPTED_EXCEPTIONS' owner/repo:rule references as (repo, rule) pairs; one without both halves is skipped."""
    pairs = (ref.partition(":") for ref in text.split(","))
    return {(repo.strip(), name.strip()) for repo, sep, name in pairs if sep and repo.strip() and name.strip()}


ACCEPTED_EXCEPTIONS = accepted_refs(os.environ.get("ACCEPTED_EXCEPTIONS", ""))
AGE_POLICY_DAYS = {
    "patch": float(os.environ.get("AGE_PATCH_DAYS") or 7),
    "minor": float(os.environ.get("AGE_MINOR_DAYS") or 14),
    "major": float(os.environ.get("AGE_MAJOR_DAYS") or 30),
    "digest": float(os.environ.get("AGE_DIGEST_DAYS") or 2),
}
AGE_ACTIONS_DIGEST_DAYS = float(os.environ.get("AGE_ACTIONS_DIGEST_DAYS") or 7)
# The datasources whose digests (image rebuilds) the digest policy covers;
# other digests (a git branch's commit) have no policy of their own.
AGE_DIGEST_DATASOURCES = {
    d.strip() for d in (os.environ.get("AGE_DIGEST_DATASOURCES") or "docker").split(",") if d.strip()
}
# How far back the merged PRs are read. Each finding is sent once (its key is
# kept while it is in the window), so a run that fails or is skipped loses
# nothing as long as the next one comes within this many days.
MERGED_AGE_LOOKBACK_DAYS = int(os.environ.get("MERGED_AGE_LOOKBACK_DAYS") or 3)
# A merged PR with this label was a security fix merged early on purpose (image-cve-alert labels the PRs it
# expedites so), so MERGED_AGE doesn't list it.
SECURITY_LABEL = os.environ.get("SECURITY_LABEL", "security")
# Your own builds, which the policy lets through at once: a dependency whose
# name or package name matches one of OWN_NAMES, and a rule that only matches
# such names or only OWN_DATASOURCES. OWN_NAMES are Renovate match patterns,
# comma-separated: globs anchored to the owner position (mbologna/**,
# ghcr.io/mbologna/**), exact names, /regex/. Anchor them: mbologna anywhere in
# a name (another account's ghcr.io/x/mbologna/y) is not yours. A source URL
# never counts, since the package's own metadata sets it. OWN_PATTERN, text
# anywhere in a name, package or source URL, is the older and looser form.
# Empty: none.
OWN_NAMES = [p.strip() for p in os.environ.get("OWN_NAMES", "").split(",") if p.strip()]
OWN_PATTERN = os.environ.get("OWN_PATTERN", "")
OWN_DATASOURCES = {d.strip() for d in os.environ.get("OWN_DATASOURCES", "").split(",") if d.strip()}
# Shared presets read with the repositories' own configs, as owner/repo:path on
# GitHub (mbologna/.github:renovate-config.json).
CONFIG_PRESETS = [
    tuple(item.strip().split(":", 1)) for item in os.environ.get("CONFIG_PRESETS", "").split(",") if ":" in item
]
# Where a repository keeps its Renovate config, in the order Renovate looks.
# JSON5 files (renovate.json5) can't be read without a JSON5 parser: such a
# config is reported as unread.
CONFIG_FILES = ("renovate.json", ".github/renovate.json", ".gitlab/renovate.json", ".renovaterc.json")
# Update types the age policy doesn't apply to: they bring no new release.
STRUCTURAL_UPDATES = {"pin", "pinDigest", "lockFileMaintenance", "rollback", "replacement", "bump"}
FORGE_NAMES = {"github": "GitHub", "gitlab": "GitLab", "forgejo": "Forgejo"}
STATE = os.path.join(
    os.environ.get("STATE_DIR") or os.environ.get("LOG_DIR", "/logs"),
    os.environ.get("NEEDS_YOU_STATE_FILE", "needs-you-state.json"),
)

# Codeberg's PR list takes up to 30 s and answers 504 at times: Forgejo calls
# get a long timeout, and every call one retry after a timeout or a 5xx.
TIMEOUT = 30
FORGEJO_TIMEOUT = 120
RETRY_DELAY = 5

# GitHub check run conclusions that mean red CI. cancelled is left out: a
# newer run of the same workflow cancels the older one.
FAILED_CONCLUSIONS = {"failure", "timed_out", "startup_failure"}
# The same for Actions workflow runs, read when the check runs can't be.
# action_required: a run waiting for approval never reports a check.
FAILED_RUN_CONCLUSIONS = FAILED_CONCLUSIONS | {"action_required"}
# The preset's PR note for a held update; the line is quoted as it stands,
# without its emoji and bold markup.
WHY = re.compile(r"^[\W_]*(why this waits for you\b.*)", re.IGNORECASE)
# Renovate's PR body line when its merged-PR guard turned automerge off: a merged
# PR with the same branch and title exists (one merged by hand counts too), so
# Renovate won't automerge the update again. Neither a rebase nor a new title
# brings automerge back.
MERGED_BEFORE_LINE = re.compile(
    r"^[\W_]*automerge[\W_]*disabled because a matching PR was automerged previously", re.IGNORECASE
)
AWAITING = re.compile(r"^## Awaiting Schedule\s*$", re.MULTILINE)
# The key reason of a stale dashboard; the message says how many days.
NOT_VISITED = "not visited by Renovate"
# The key reason of a Repository Problem on a dashboard, followed by the problem.
DASHBOARD_PROBLEM = "dashboard problem"
DASHBOARD_STATUS = "Repository Problem on the Dependency Dashboard"
# Renovate's wrapping around a dashboard problem, left out of the message.
PROBLEM_PREFIX = re.compile(r"^(?:⚠️\s*)?(?:WARN|WARNING|ERROR):\s*", re.IGNORECASE)
PROBLEM_SUFFIX = re.compile(r"\s*See debug logs for more information\.?$")
# The first line of a dashboard's warning block (a failed lookup): GitHub and
# Forgejo render the alert syntax, GitLab gets an emoji and bold instead.
WARNING_BLOCK = re.compile(r"^>\s*(\[!WARNING\]|⚠️?\s*\*\*Warning\*\*)\s*$")
# Dashboard Repository Problems that are expected, so never reported. After
# updating a file, Renovate re-reads it to check that no version still inside
# minimumReleaseAge got pulled in; when it can't find a version to compare it
# skips that extra check and logs this. Terraform provider and lock file
# branches trigger it on every run, and the update itself goes ahead normally.
# A waived age gate ("timestamp-optional, proceeding") was listed here until
# 2026-12-09: undated sources now get a dated lookup, no gate or a manual
# review, and the shared preset's CI rejects new waivers, so one showing up
# is a rule to fix.
HARMLESS_PROBLEMS = ("Could not determine resolved version after updating package file",)
# A dashboard problem that is a failed lookup: the warning block ("Renovate
# failed to look up the following dependencies") or the Repository Problem
# Renovate logs with it ("Package lookup failures"). These wait for
# DASHBOARD_WARNING_HOURS; the other problems are listed at once.
LOOKUP_PROBLEM = re.compile(r"look(?:ed)?[ -]?up", re.IGNORECASE)
# A dashboard item: an unchecked box naming a renovate/ branch.
ITEM = re.compile(r"^ - \[ \] <!-- [\w-]+=(?P<branch>[^ ]+) -->\[?(?P<title>.*?)(\]\(pulls/\d+\))?$")
# An update in a dashboard's Pending Status Checks this many days is listed:
# longer than the longest age gate (30 days for a major), so it is held for
# lack of a release date, or stuck. The run log check reads the same
# variable for Forgejo's dashboard.
PENDING_DAYS = int(os.environ.get("PENDING_DAYS") or 35)
# The key reason of a held update; the branch follows.
PENDING = "pending"
# The key reasons of an automerge PR that stays open and of a PR that isn't Renovate's.
NOT_AUTOMERGED = "automerge didn't merge"
# The key reason of an automerge PR whose automerge Renovate's merged-PR guard
# turned off (MERGED_BEFORE_LINE), and the note that says what to do.
MERGED_BEFORE = "automerge off: the same update was merged before"
MERGED_BEFORE_NOTE = (
    "Renovate's merged-PR guard (an earlier PR with this title was merged): merge it by hand; it completes that merge"
)
NOT_MERGED = "not merged"
# The reasons that wait for you without being a problem (NEEDS_YOU_INFO_URL).
MANUAL_REVIEW = "manual review"
# The key reason of a merged PR that didn't wait out the policy (the update
# follows), and of one whose PR text predates the release-age marker, so its
# exceptions couldn't be checked (a note, not a problem).
MERGED_YOUNG = "merged before the age policy"
AGE_UNCHECKED = "release age unchecked"
INFO_REASONS = {MANUAL_REVIEW, NOT_MERGED, AGE_UNCHECKED}
# The key reason of a rule that shortens or waives the age gate; the rule follows.
AGE_EXCEPTION = "age gate exception"
# The key reason of a rule that sends updates to a person; the rule follows.
REVIEW_EXCEPTION = "manual review rule"
# The reader name of the config exceptions (age gate, manual review): listed when one is new, and every fourth
# Monday.
EXCEPTIONS = "Config exceptions"
# The reader name of the version holds, which are listed every fourth Monday only.
HOLDS = "Version holds"
# Renovate's rebase checkbox in a PR body, as it writes it and once ticked.
REBASE_BOX = "- [ ] <!-- rebase-check -->"
REBASE_TICKED = "- [x] <!-- rebase-check -->"
GIB = 1024**3

NOW = dt.datetime.now(dt.UTC)


def fetch(url, headers, timeout=TIMEOUT, data=None, with_headers=False, method=None):
    """GET url (POST data, if given, or the method given) and parse its JSON, retrying once after a timeout
    or a 5xx.

    with_headers: return (JSON, response headers).
    """
    req = urllib.request.Request(url, headers=headers, data=data, method=method)
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:  # nosec B310: forge API URLs, set by the operator
                body = json.load(r)
                return (body, r.headers) if with_headers else body
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == 2:
                raise
        except urllib.error.URLError, TimeoutError:
            if attempt == 2:
                raise
        time.sleep(RETRY_DELAY)


def pages(url, headers, size_param="per_page", size=100, timeout=TIMEOUT):
    """Every item of a paginated list: pages are read until one comes back short."""
    out, page = [], 1
    sep = "&" if "?" in url else "?"
    while True:
        batch = fetch(f"{url}{sep}{size_param}={size}&page={page}", headers, timeout)
        out += batch
        if len(batch) < size:
            return out
        page += 1


def why_note(body):
    for line in (body or "").splitlines():
        if m := WHY.match(line.replace("**", "")):
            return m[1].strip()
    return ""


def merged_before(body):
    """Whether Renovate's merged-PR guard turned the PR's automerge off (MERGED_BEFORE_LINE)."""
    return any(MERGED_BEFORE_LINE.match(line.replace("**", "")) for line in (body or "").splitlines())


def merge_note(merge_state, author=""):
    """The note under a PR that stays open: who opened it and what the forge says of merging it."""
    parts = [f"by {author}"] if author else []
    return "; ".join(parts + ([f"merge state: {merge_state}"] if merge_state else []))


def item(forge, repo, title, url, labels, created, body, failed, merge_state="", stuck_days=0, red_since=""):
    """The Renovate PR as a list entry if it needs you, else None.

    failed: the names of its failed checks, red since red_since (their earliest
    failure; the PR's creation when the forge gives no time); listed once that
    is RED_PR_HOURS ago. stuck_days: an automerge PR this many days old with no
    other reason and no red check is listed too (0: never). An automerge PR
    whose automerge Renovate's merged-PR guard turned off is listed at once,
    since it won't merge by itself; a rebase doesn't help it either.
    """
    reasons, note = [], ""
    if MANUAL_REVIEW_LABEL in labels or AUTOMERGE_LABEL not in labels:
        reasons.append(MANUAL_REVIEW)
        note = why_note(body)
    elif merged_before(body):
        reasons.append(MERGED_BEFORE)
        note = MERGED_BEFORE_NOTE
    if failed and hours_since(red_since or created) >= RED_PR_HOURS:
        reasons.append(f"CI failed: {', '.join(sorted(set(failed)))}")
    if not reasons and not failed and 0 < stuck_days <= days_since(created):
        reasons.append(NOT_AUTOMERGED)
        note = merge_note(merge_state)
    if not reasons:
        return None
    entry = {"forge": forge, "repo": repo, "title": title, "url": url, "created": created}
    return entry | {"reasons": reasons, "note": note}


def renovate_pr(found, forge, repo, number, url, body, failed, red_since, merge_state=""):
    """A reader's record of an open Renovate PR: its list entry (a stub without reasons when it isn't listed)
    with what a rebase request needs under "_pr", which run() takes out before anything else sees the entry.

    red_since: when its CI went red, or its creation where the forge gives no time. merge_state: the forge's
    word on merging it. An automerge PR listed as not merged is due a rebase only with a merge conflict: when
    it is green and mergeable, something else holds it (Renovate's schedule, a branch rule), which a rebase
    can't change.
    """
    red = bool(failed) and hours_since(red_since) >= REBASE_RED_PR_HOURS
    stuck = found is not None and NOT_AUTOMERGED in found["reasons"] and merge_state in CONFLICT_STATES
    pr = {"forge": forge, "repo": repo, "number": number, "url": url, "body": body or "", "due": red or stuck}
    return (found or {"url": url, "reasons": []}) | {"_pr": pr}


def due(created):
    """Whether a PR that isn't Renovate's is old enough to list (OPEN_PR_DAYS)."""
    return 0 < OPEN_PR_DAYS <= days_since(created)


def other(forge, repo, title, url, created, author, merge_state=""):
    """A PR that isn't Renovate's as a list entry; the caller checks it is due."""
    entry = {"forge": forge, "repo": repo, "title": title, "url": url, "created": created}
    return entry | {"reasons": [NOT_MERGED], "note": merge_note(merge_state, author)}


def search(query, headers, kind="issues"):
    """Every issue or PR (or with kind="repositories", repository) the GitHub search finds."""
    query = urllib.parse.quote(query)
    found, page = [], 1
    while True:
        batch = fetch(f"{GITHUB_API}/search/{kind}?q={query}&per_page=100&page={page}", headers)
        found += batch["items"]
        if len(batch["items"]) < 100 or len(found) >= batch["total_count"]:
            return found
        page += 1


def days_since(timestamp):
    return (NOW - dt.datetime.fromisoformat(timestamp)).days


def hours_since(timestamp):
    return (NOW - dt.datetime.fromisoformat(timestamp)).total_seconds() / 3600


def earliest(stamps):
    """The earliest of the timestamps given (empty ones skipped), None if none."""
    return min((dt.datetime.fromisoformat(t) for t in stamps if t), default=None)


def red_since(failures):
    """The earliest failure time of (name, time) pairs, as an ISO timestamp, "" if none has a time."""
    first = earliest(when for _, when in failures)
    return first.isoformat() if first else ""


def sections(body):
    """A dashboard's "## " sections, as lists of lines."""
    out, name = {}, None
    for line in body.splitlines():
        if line.startswith("## "):
            name = line[3:].strip()
            out[name] = []
        elif name:
            out[name].append(line)
    return out


def items(lines):
    """The renovate/ branches the lines' unchecked boxes name, with their titles."""
    found = {}
    for line in lines:
        m = ITEM.match(line)
        if m and m["branch"].startswith("renovate/"):
            found[m["branch"]] = re.sub(r"^chore\(deps\): ", "", m["title"])
    return found


def pending_entries(forge, repo, url, body):
    """A dashboard's Pending Status Checks updates, as candidates run() lists once they have waited PENDING_DAYS."""
    held = items(sections(body or "").get("Pending Status Checks", []))
    return [
        entry(forge, repo, title, url, [f"{PENDING}: {branch}"], "") | {"_pending": f"{url} {branch}"}
        for branch, title in held.items()
    ]


def dashboard_problems(body):
    """A Dependency Dashboard's Repository Problems and lookup warnings, the harmless ones left out.

    The problems are the bullets under "## Repository Problems"; Renovate puts
    a failed lookup in a warning block instead, one line per paragraph, which
    starts "> [!WARNING]" on GitHub and Forgejo and "> ⚠️ **Warning**" on GitLab.
    """
    found, section, block = [], False, None
    for line in (body or "").splitlines():
        if block is not None:
            if line.startswith(">"):
                if text := line[1:].strip():
                    block.append(text)
                continue
            found.append(" ".join(block))
            block = None
        if line.startswith("## "):
            section = line[3:].strip().lower() == "repository problems"
        elif WARNING_BLOCK.match(line):
            block = []
        elif section and line.startswith(" - "):
            found.append(line[3:].strip())
    if block:
        found.append(" ".join(block))
    return [problem for problem in found if not any(harmless in problem for harmless in HARMLESS_PROBLEMS)]


def problem_entries(forge, repo, url, body):
    """One entry per problem on a dashboard, keyed by the problem, so one appearing never re-sends the others.

    A failed lookup carries the key run() times it by (held_long), so it is
    listed only once it has stayed DASHBOARD_WARNING_HOURS.
    """
    out = []
    for problem in dashboard_problems(body):
        e = entry(forge, repo, problem, url, [f"{DASHBOARD_PROBLEM}: {problem}"], DASHBOARD_STATUS)
        out.append(e | {"_lookup": f"{url} {problem}"} if LOOKUP_PROBLEM.search(problem) else e)
    return out


def github_dashboards(headers):
    """The dashboards' Repository Problems, and the dashboards stale for DASHBOARD_STALE_DAYS.

    The Renovate app visits a quiet repository irregularly. On its visit in a
    schedule window it opens the PRs awaiting that window, which changes the
    dashboard; a dashboard that still lists them after a whole window means no
    visit. One with nothing awaiting may rightly stay unchanged for months.
    """
    # Renovate skips archived repositories, so their dashboards never change.
    query = f'is:issue is:open in:title "Renovate Dependency Dashboard" user:{GITHUB_OWNER} archived:false'
    items = []
    for issue in search(query, headers):
        if issue["title"] != DASHBOARD_TITLE:
            continue
        repo = issue["repository_url"].split("/repos/", 1)[1]
        items += problem_entries("GitHub", repo, issue["html_url"], issue["body"])
        items += pending_entries("GitHub", repo, issue["html_url"], issue["body"])
        if DASHBOARD_STALE_DAYS <= 0 or not AWAITING.search(issue["body"] or ""):
            continue
        if days_since(issue["updated_at"]) < DASHBOARD_STALE_DAYS:
            continue
        entry = {"forge": "GitHub", "repo": repo, "title": issue["title"], "url": issue["html_url"]}
        dates = {"created": issue["created_at"], "updated": issue["updated_at"]}
        items.append(entry | dates | {"reasons": [NOT_VISITED], "note": ""})
    return items


def github_failed_checks(api, sha, headers):
    """The failed check runs on sha, as (name, when it failed).

    A fine-grained token can't read check runs (403, or 404 on a private
    repository), so then the failed Actions workflow runs are named instead,
    which its Actions read permission covers.
    """
    try:
        runs = fetch(f"{api}/commits/{sha}/check-runs?per_page=100", headers)["check_runs"]
        return [(run["name"], run.get("completed_at") or "") for run in runs if run["conclusion"] in FAILED_CONCLUSIONS]
    except urllib.error.HTTPError as e:
        if e.code not in (403, 404):
            raise
    runs = fetch(f"{api}/actions/runs?head_sha={sha}&per_page=100", headers)["workflow_runs"]
    return [(run["name"], run.get("updated_at") or "") for run in runs if run["conclusion"] in FAILED_RUN_CONCLUSIONS]


def github_headers():
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def gitlab_web():
    return GITLAB_URL.rstrip("/").removesuffix("/api/v4")


def gitlab_api():
    return gitlab_web() + "/api/v4"


def gitlab_headers():
    # Bearer takes a personal, group or project access token, and an OAuth token too.
    return {"Authorization": f"Bearer {GITLAB_TOKEN}"}


def forgejo_api():
    return FORGEJO_URL.rstrip("/").removesuffix("/api/v1") + "/api/v1"


def github_others(headers):
    """The open PRs in GITHUB_OWNER's unarchived repositories that aren't the Renovate app's, once due."""
    if OPEN_PR_DAYS <= 0:
        return []
    query = f"is:pr is:open -author:app/renovate user:{GITHUB_OWNER} archived:false"
    items = []
    for pr in search(query, headers):
        if pr.get("draft") or not due(pr["created_at"]):
            continue
        repo = pr["repository_url"].split("/repos/", 1)[1]
        # The search leaves out the merge state; the single PR has it.
        state = fetch(f"{GITHUB_API}/repos/{repo}/pulls/{pr['number']}", headers).get("mergeable_state", "")
        author = pr["user"]["login"]
        items.append(other("GitHub", repo, pr["title"], pr["html_url"], pr["created_at"], author, state))
    return items


def github():
    """Open PRs in GITHUB_OWNER's unarchived repositories, private ones included: the Renovate app's that need
    you, the others once due, and the dashboards' problems and staleness."""
    headers = github_headers()
    prs = search(f"is:pr is:open author:app/renovate user:{GITHUB_OWNER} archived:false", headers)
    items = []
    for pr in prs:
        if pr.get("draft"):
            continue
        repo = pr["repository_url"].split("/repos/", 1)[1]
        api = f"{GITHUB_API}/repos/{repo}"
        pull = fetch(f"{api}/pulls/{pr['number']}", headers)
        sha = pull["head"]["sha"]
        failures = github_failed_checks(api, sha, headers)
        statuses = fetch(f"{api}/commits/{sha}/status?per_page=100", headers)["statuses"]
        failures += [
            (status["context"], status.get("updated_at") or "")
            for status in statuses
            if status["state"] in ("failure", "error")
        ]
        failed = [name for name, _ in failures]
        labels = {label["name"] for label in pr["labels"]}
        since = red_since(failures)
        found = item(
            "GitHub",
            repo,
            pr["title"],
            pr["html_url"],
            labels,
            pr["created_at"],
            pr["body"],
            failed,
            pull.get("mergeable_state", ""),
            STUCK_AUTOMERGE_DAYS,
            since,
        )
        url, created, state = pr["html_url"], pr["created_at"], pull.get("mergeable_state", "")
        items.append(renovate_pr(found, "GitHub", repo, pr["number"], url, pr["body"], failed, since or created, state))
    return items + github_others(headers) + github_dashboards(headers)


def gitlab():
    """Open MRs in GITLAB_NAMESPACE, a group (subgroups included) or a user: those from renovate/ branches that
    need you, the others once due; and the Repository Problems on its projects' dashboards."""
    api, headers = gitlab_api(), gitlab_headers()
    namespace = urllib.parse.quote(GITLAB_NAMESPACE, safe="")
    try:
        mrs = pages(f"{api}/groups/{namespace}/merge_requests?state=opened", headers)
        dashboards = pages(f"{api}/groups/{namespace}/issues?state=opened&in=title&search={DASHBOARD_SEARCH}", headers)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        # A user namespace has no MR or issue listing of its own: go through its projects.
        projects = pages(f"{api}/users/{namespace}/projects?archived=false&simple=true", headers)
        mrs = [mr for p in projects for mr in pages(f"{api}/projects/{p['id']}/merge_requests?state=opened", headers)]
        dashboards = [
            issue
            for p in projects
            for issue in pages(
                f"{api}/projects/{p['id']}/issues?state=opened&in=title&search={DASHBOARD_SEARCH}", headers
            )
        ]
    items = []
    for issue in dashboards:
        if issue["title"] == DASHBOARD_TITLE:
            repo, url, body = issue["references"]["full"].rsplit("#", 1)[0], issue["web_url"], issue["description"]
            items += problem_entries("GitLab", repo, url, body) + pending_entries("GitLab", repo, url, body)
    for mr in mrs:
        if mr.get("draft"):
            continue
        repo = mr["references"]["full"].rsplit("!", 1)[0]
        if not mr["source_branch"].startswith("renovate/"):
            if due(mr["created_at"]):
                state, author = mr.get("detailed_merge_status", ""), mr["author"]["username"]
                items.append(other("GitLab", repo, mr["title"], mr["web_url"], mr["created_at"], author, state))
            continue
        # The MR list leaves out the pipeline; the single MR has it.
        single = fetch(f"{api}/projects/{mr['project_id']}/merge_requests/{mr['iid']}", headers)
        pipeline = single.get("head_pipeline")
        failed, failures = [], []
        if pipeline and pipeline["status"] == "failed":
            project = pipeline.get("project_id", mr["project_id"])
            jobs = pages(f"{api}/projects/{project}/pipelines/{pipeline['id']}/jobs?scope%5B%5D=failed", headers)
            failures = [(job["name"], job.get("finished_at") or "") for job in jobs if not job.get("allow_failure")]
            failures = failures or [(f"pipeline {pipeline['id']}", pipeline.get("updated_at") or "")]
            failed = [name for name, _ in failures]
        since = red_since(failures)
        found = item(
            "GitLab",
            repo,
            mr["title"],
            mr["web_url"],
            set(mr["labels"]),
            mr["created_at"],
            mr["description"],
            failed,
            single.get("detailed_merge_status", ""),
            STUCK_AUTOMERGE_DAYS,
            since,
        )
        url, body, created = mr["web_url"], mr["description"], mr["created_at"]
        state = "conflict" if single.get("has_conflicts") else single.get("detailed_merge_status", "")
        items.append(renovate_pr(found, "GitLab", repo, mr["iid"], url, body, failed, since or created, state))
    return items


def forgejo():
    """Open PRs in each of FORGEJO_REPOS: those from renovate/ branches that need you, the others once due."""
    api, headers = forgejo_api(), {"Authorization": f"token {FORGEJO_TOKEN}"}
    items = []
    for repo in FORGEJO_REPOS:
        for pr in pages(f"{api}/repos/{repo}/pulls?state=open", headers, "limit", 50, FORGEJO_TIMEOUT):
            if pr.get("draft"):
                continue
            if not pr["head"]["ref"].startswith("renovate/"):
                if due(pr["created_at"]):
                    state = "conflict" if pr.get("mergeable") is False else ""
                    author = pr["user"]["login"]
                    items.append(other("Forgejo", repo, pr["title"], pr["html_url"], pr["created_at"], author, state))
                continue
            status_url = f"{api}/repos/{repo}/commits/{pr['head']['sha']}/status?limit=50"
            combined = fetch(status_url, headers, FORGEJO_TIMEOUT)
            failures = []
            if combined["state"] in ("failure", "error"):
                statuses = combined.get("statuses") or []
                failures = [
                    (s["context"], s.get("updated_at") or "") for s in statuses if s["status"] in ("failure", "error")
                ] or [("combined status", "")]
            labels = {label["name"] for label in pr["labels"]}
            failed = [name for name, _ in failures]
            since = red_since(failures)
            found = item(
                "Forgejo",
                repo,
                pr["title"],
                pr["html_url"],
                labels,
                pr["created_at"],
                pr["body"],
                failed,
                red_since=since,
            )
            url, created = pr["html_url"], pr["created_at"]
            items.append(renovate_pr(found, "Forgejo", repo, pr["number"], url, pr["body"], failed, since or created))
    return items


def entry(forge, group, title, url, reasons, status, note=""):
    """A list entry that isn't a PR: its status line is given, not worked out from its age."""
    fields = {"forge": forge, "repo": group, "title": title, "url": url, "created": ""}
    return fields | {"reasons": reasons, "status": status, "note": note}


def gitlab_token_info():
    """The GitLab token's own details (name, scopes, expires_at); None if it isn't an access token."""
    try:
        return fetch(f"{gitlab_api()}/personal_access_tokens/self", gitlab_headers())
    except urllib.error.HTTPError as e:
        if e.code not in (401, 403, 404):
            raise
        return None


def graphql(query, variables):
    """A GitLab GraphQL query's data; its errors raise."""
    url = gitlab_web() + "/api/graphql"
    data = json.dumps({"query": query, "variables": variables}).encode()
    answer = fetch(url, gitlab_headers() | {"Content-Type": "application/json"}, data=data)
    if answer.get("errors"):
        raise ValueError("; ".join(error.get("message", "?") for error in answer["errors"]))
    return answer["data"]


USAGE_QUERY = """query($path: ID!, $after: String) {
  namespace(fullPath: $path) {
    id
    projects(includeSubgroups: true, first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { fullPath webUrl statistics { repositorySize lfsObjectsSize containerRegistrySize } }
    }
  }
}"""
MINUTES_QUERY = """query($id: NamespaceID, $month: Date) {
  ciMinutesUsage(namespaceId: $id, date: $month) { nodes { monthIso8601 minutes } }
}"""


def counted_storage(stats):
    """The GiB of a project's statistics that count against its storage limit: repository and LFS."""
    return ((stats["repositorySize"] or 0) + (stats["lfsObjectsSize"] or 0)) / GIB


def minutes_check(label, used, quota, warn, projected_warn, project_after_days):
    """A monthly minutes allowance as (title, reasons): the minutes used this month against quota, and the same
    projected linearly to the month's end once project_after_days full days have passed."""
    month = NOW.date().replace(day=1)
    following = (month + dt.timedelta(days=32)).replace(day=1)
    start = dt.datetime.combine(month, dt.time(), dt.UTC)
    elapsed = (NOW - start) / (dt.datetime.combine(following, dt.time(), dt.UTC) - start)
    projected = used / elapsed if (NOW - start).days >= project_after_days else None
    percent = 100 * used / quota
    reasons = []
    if percent >= warn:
        reasons.append(f"{label} over {warn}%")
    if projected is not None and 100 * projected / quota >= projected_warn:
        reasons.append(f"{label} projected over {projected_warn}%")
    title = f"{label}: {used} of {quota} used ({percent:.0f}%)"
    if projected is not None:
        title += f", {projected:.0f} projected by month end ({100 * projected / quota:.0f}%)"
    return title, reasons


def gitlab_usage():
    """GITLAB_NAMESPACE's CI minutes this month, used and projected, and its projects' storage, against their limits."""
    info = gitlab_token_info()
    if info is not None and not {"api", "read_api"} & set(info.get("scopes", [])):
        print("GitLab usage skipped: GITLAB_TOKEN has no read_api scope (api works too).")
        return []
    try:
        namespace = graphql(USAGE_QUERY, {"path": GITLAB_NAMESPACE, "after": None})["namespace"]
    except urllib.error.HTTPError as e:
        if e.code not in (401, 403):
            raise
        print(f"GitLab usage skipped: GraphQL answered HTTP {e.code}; GITLAB_TOKEN needs the read_api scope.")
        return []
    if not namespace:
        raise ValueError(f"namespace {GITLAB_NAMESPACE} not found")
    web = gitlab_web()
    user = "UserNamespace" in namespace["id"]
    quotas = f"{web}/-/profile/usage_quotas" if user else f"{web}/groups/{GITLAB_NAMESPACE}/-/usage_quotas"
    group, items = f"{GITLAB_NAMESPACE} usage quotas", []

    month = NOW.date().replace(day=1)
    nodes = graphql(MINUTES_QUERY, {"id": namespace["id"], "month": month.isoformat()})["ciMinutesUsage"]
    used = sum(node["minutes"] or 0 for node in (nodes or {}).get("nodes", []) if node["monthIso8601"] == str(month))
    title, reasons = minutes_check(
        "CI minutes",
        used,
        GITLAB_MINUTES_QUOTA,
        GITLAB_MINUTES_WARN,
        GITLAB_MINUTES_PROJECTED_WARN,
        GITLAB_MINUTES_PROJECT_AFTER_DAYS,
    )
    print(title)
    if reasons:
        items.append(entry("GitLab", group, title, f"{quotas}#pipelines-quota-tab", reasons, "; ".join(reasons)))

    projects, page = [], namespace["projects"]
    while True:
        projects += [node for node in page["nodes"] if node["statistics"]]
        if not page["pageInfo"]["hasNextPage"]:
            break
        variables = {"path": GITLAB_NAMESPACE, "after": page["pageInfo"]["endCursor"]}
        page = graphql(USAGE_QUERY, variables)["namespace"]["projects"]
    if not projects:
        print("GitLab storage skipped: no storage statistics (the token's user must own the namespace).")
        return items
    # The limit counts a project's repository and LFS objects; the registry is listed, not counted.
    sizes = {node["fullPath"]: counted_storage(node["statistics"]) for node in projects}
    registry = sum(node["statistics"]["containerRegistrySize"] or 0 for node in projects) / GIB
    for node in sorted(projects, key=lambda node: node["fullPath"]):
        size = sizes[node["fullPath"]]
        percent = 100 * size / GITLAB_STORAGE_LIMIT_GIB
        if percent >= GITLAB_STORAGE_WARN:
            title = f"Storage: {node['fullPath']} {size:.1f} GiB of {GITLAB_STORAGE_LIMIT_GIB:g} GiB ({percent:.0f}%)"
            print(title)
            reason = f"storage over {GITLAB_STORAGE_WARN}%"
            items.append(entry("GitLab", group, title, f"{node['webUrl']}/-/usage_quotas", [reason], reason))
    largest = max(sizes, key=sizes.get)
    print(
        f"Storage: {len(sizes)} projects, the largest {largest} at {sizes[largest]:.1f} GiB of"
        f" {GITLAB_STORAGE_LIMIT_GIB:g} GiB; container registry {registry:.1f} GiB, not counted"
    )
    return items


def github_usage():
    """The Actions minutes GITHUB_OWNER's private repositories used this month, and projected, against
    GITHUB_MINUTES_QUOTA.

    The billing usage report lists every repository's minutes, public ones too (free, so not counted against
    the plan); the private ones are the owner's, archived ones included, as GITHUB_TOKEN lists them. A
    private repository deleted since its runs is no longer listed, so its minutes are missed.

    GitHub keeps no history of a repository's visibility, so the rows are sorted by today's: a repository
    made private since its runs counts minutes that were free, and one made public since misses minutes
    that counted. In December 2026 the rows added up to 2398 of 2000, 650 of them free runs of a repository
    made private two days later, while GitHub had counted 2001. What GitHub billed beyond the included
    minutes is exact, so it decides: billed minutes mean the included ones are used up, and none caps the
    rows' sum at the quota.
    """
    headers = github_headers()
    month = NOW.date().replace(day=1)
    url = f"{GITHUB_API}/users/{GITHUB_OWNER}/settings/billing/usage?year={month.year}&month={month.month}"
    try:
        usage = fetch(url, headers)
    except urllib.error.HTTPError as e:
        if e.code not in (401, 403, 404):
            raise
        print(
            f"GitHub usage skipped: the billing usage report answered HTTP {e.code}; GITHUB_TOKEN needs the"
            " account's Plan read permission (fine-grained) or the user scope (classic)."
        )
        return []
    private = {repo["name"] for repo in pages(f"{GITHUB_API}/user/repos?visibility=private&affiliation=owner", headers)}
    per_repo = {}
    for row in usage.get("usageItems", []):
        if row.get("product", "").lower() != "actions" or row.get("unitType", "").lower() != "minutes":
            continue
        if row.get("repositoryName") in private:
            per_repo[row["repositoryName"]] = per_repo.get(row["repositoryName"], 0) + (row.get("quantity") or 0)
    rows = round(sum(per_repo.values()))
    billed = github_billed_minutes(month, headers)
    if billed:
        used = GITHUB_MINUTES_QUOTA + billed
    elif billed == 0:
        used = min(rows, GITHUB_MINUTES_QUOTA)
    else:
        used = rows
    title, reasons = minutes_check(
        "Actions minutes",
        used,
        GITHUB_MINUTES_QUOTA,
        GITHUB_MINUTES_WARN,
        GITHUB_MINUTES_PROJECTED_WARN,
        GITHUB_MINUTES_PROJECT_AFTER_DAYS,
    )
    if billed:
        title += f", {billed} billed beyond the included minutes"
    if used != rows:
        title += f" (the private repositories' rows add up to {rows}; a change of visibility skews them)"
    top = sorted(per_repo.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    if top:
        title += "; most: " + ", ".join(f"{name} {round(minutes)}" for name, minutes in top)
    print(title)
    if not reasons:
        return []
    group = f"{GITHUB_OWNER} private repositories"
    return [entry("GitHub", group, title, "https://github.com/settings/billing/usage", reasons, "; ".join(reasons))]


def github_billed_minutes(month, headers):
    """The Actions minutes GitHub billed GITHUB_OWNER this month beyond the plan's included ones, from the
    billing usage summary, or None when the summary can't be read (the rows' sum then stands alone)."""
    url = f"{GITHUB_API}/users/{GITHUB_OWNER}/settings/billing/usage/summary?year={month.year}&month={month.month}"
    try:
        summary = fetch(url, headers)
    except urllib.error.HTTPError as e:
        if e.code not in (401, 403, 404):
            raise
        print(f"GitHub usage: the billing usage summary answered HTTP {e.code}, so billed minutes are unknown.")
        return None
    return round(
        sum(
            row.get("netQuantity") or 0
            for row in summary.get("usageItems", [])
            if row.get("product", "").lower() == "actions" and row.get("unitType", "").lower() == "minutes"
        )
    )


def expiry_entry(forge, var, label, expires, url):
    """An entry for a token that expires on date expires within TOKEN_EXPIRY_DAYS, else None."""
    days = (expires - NOW.date()).days
    print(f"{var} expires {expires}, in {days} days")
    if days > TOKEN_EXPIRY_DAYS:
        return None
    when = f"expired {-days} day(s) ago" if days < 0 else f"expires in {days} day{'' if days == 1 else 's'}"
    reason = f"{var} expires within {TOKEN_EXPIRY_DAYS} days"
    return entry(forge, "access token", f"{label} expires {expires}", url, [reason], when)


def github_token_expiry():
    """GITHUB_TOKEN's expiry, from the header GitHub adds to an authenticated call; none without an expiry."""
    _, headers = fetch(f"{GITHUB_API}/rate_limit", github_headers(), with_headers=True)
    value = headers.get("github-authentication-token-expiration")
    if not value:
        print("GITHUB_TOKEN has no expiry date.")
        return []
    expires = dt.date.fromisoformat(value.strip()[:10])
    kind = "personal-access-tokens" if GITHUB_TOKEN.startswith("github_pat_") else "tokens"
    found = expiry_entry("GitHub", "GITHUB_TOKEN", "GITHUB_TOKEN", expires, f"https://github.com/settings/{kind}")
    return [found] if found else []


def gitlab_token_expiry():
    """GITLAB_TOKEN's expiry, from the token's own details."""
    info = gitlab_token_info()
    if info is None:
        print("GITLAB_TOKEN expiry skipped: it is not an access token GitLab can describe.")
        return []
    if not info.get("expires_at"):
        print("GITLAB_TOKEN has no expiry date.")
        return []
    web = gitlab_web()
    label = f"GITLAB_TOKEN ({info.get('name', '?')})"
    url = f"{web}/-/user_settings/personal_access_tokens"
    found = expiry_entry("GitLab", "GITLAB_TOKEN", label, dt.date.fromisoformat(info["expires_at"]), url)
    return [found] if found else []


def disabled_workflows():
    """Workflows that GitHub disabled for inactivity in GITHUB_OWNER's non-archived repositories."""
    headers = github_headers()
    items = []
    for repo in search(f"user:{GITHUB_OWNER} archived:false", headers, "repositories"):
        name = repo["full_name"]
        workflows = fetch(f"{GITHUB_API}/repos/{name}/actions/workflows?per_page=100", headers)["workflows"]
        for workflow in workflows:
            if workflow["state"] == "disabled_inactivity":
                status = "disabled after 60 days without activity: no scheduled runs until enabled again"
                items.append(entry("GitHub", name, workflow["name"], workflow["html_url"], ["disabled"], status))
    return items


def config_file():
    """HOLDS_FILE in HOLDS_REPO, read through HOLDS_FORGE's contents API, as (text, web URL)."""
    path = urllib.parse.quote(HOLDS_FILE)
    if HOLDS_FORGE == "github":
        found = fetch(f"{GITHUB_API}/repos/{HOLDS_REPO}/contents/{path}", github_headers())
        url = found["html_url"]
    elif HOLDS_FORGE == "gitlab":
        project, file = urllib.parse.quote(HOLDS_REPO, safe=""), urllib.parse.quote(HOLDS_FILE, safe="")
        found = fetch(f"{gitlab_api()}/projects/{project}/repository/files/{file}?ref=HEAD", gitlab_headers())
        url = f"{gitlab_web()}/{HOLDS_REPO}/-/blob/HEAD/{HOLDS_FILE}"
    else:
        headers = {"Authorization": f"token {FORGEJO_TOKEN}"}
        found = fetch(f"{forgejo_api()}/repos/{HOLDS_REPO}/contents/{path}", headers, FORGEJO_TIMEOUT)
        url = found["html_url"]
    return base64.b64decode(found["content"]).decode(), url


# The match fields that name what a rule applies to, the first one set naming it in the list.
MATCHERS = (
    "matchPackageNames",
    "matchDepNames",
    "matchPackagePatterns",
    "matchPackagePrefixes",
    "matchSourceUrls",
    "matchSourceUrlPrefixes",
)


def as_list(value):
    """A config field that takes a string or a list, as a list."""
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def holds_in(config, forge, group, url):
    """Every packageRules entry with allowedVersions in a Renovate config, with its description."""
    items = []
    for n, rule in enumerate(config.get("packageRules", [])):
        if "allowedVersions" not in rule:
            continue
        names = next((rule[m] for m in MATCHERS if rule.get(m)), [f"packageRules[{n}]"])
        title = f"{', '.join(as_list(names))}: allowedVersions {rule['allowedVersions']}"
        status = "version hold: still needed?"
        items.append(entry(forge, group, title, url, ["hold"], status, description(rule)))
    return items


def description(rule):
    text = rule.get("description") or ""
    return " ".join(text) if isinstance(text, list) else text


def version_holds():
    """The version holds of every Renovate config (renovate_configs), or of HOLDS_FILE in HOLDS_REPO alone when
    that is set. A config that can't be read is skipped here; AGE_EXCEPTIONS and MANUAL_REVIEW_RULES list it."""
    if HOLDS_REPO:
        text, url = config_file()
        return holds_in(json.loads(text), FORGE_NAMES[HOLDS_FORGE], f"{HOLDS_REPO} {HOLDS_FILE}", url)
    items = []
    for found in renovate_configs():
        if found["config"] is not None:
            items += holds_in(found["config"], found["forge"], f"{found['repo']} {found['path']}", found["url"])
    return items


def gitlab_listing(query):
    """GITLAB_NAMESPACE's issues or MRs (query: "issues?..." or "merge_requests?..."): the group's listing, or
    project by project in a user namespace, which has none."""
    api, headers = gitlab_api(), gitlab_headers()
    namespace = urllib.parse.quote(GITLAB_NAMESPACE, safe="")
    try:
        return pages(f"{api}/groups/{namespace}/{query}", headers)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    projects = pages(f"{api}/users/{namespace}/projects?archived=false&simple=true", headers)
    return [found for p in projects for found in pages(f"{api}/projects/{p['id']}/{query}", headers)]


def read_file(forge, repo, path):
    """path in repo on forge (GitHub, GitLab, Forgejo) as (text, web URL); None if it isn't there."""
    try:
        if forge == "GitHub":
            found = fetch(f"{GITHUB_API}/repos/{repo}/contents/{urllib.parse.quote(path)}", github_headers())
            url = found["html_url"]
        elif forge == "GitLab":
            project, file = urllib.parse.quote(repo, safe=""), urllib.parse.quote(path, safe="")
            found = fetch(f"{gitlab_api()}/projects/{project}/repository/files/{file}?ref=HEAD", gitlab_headers())
            url = f"{gitlab_web()}/{repo}/-/blob/HEAD/{path}"
        else:
            headers = {"Authorization": f"token {FORGEJO_TOKEN}"}
            found = fetch(f"{forgejo_api()}/repos/{repo}/contents/{urllib.parse.quote(path)}", headers, FORGEJO_TIMEOUT)
            url = found["html_url"]
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return base64.b64decode(found["content"]).decode(), url


def repo_url(forge, repo):
    base = {"GitHub": "https://github.com", "GitLab": gitlab_web(), "Forgejo": FORGEJO_URL.rstrip("/")}[forge]
    return f"{base}/{repo}"


def config_repos():
    """(forge, repository, paths to try) for CONFIG_PRESETS, then every repository with a Dependency Dashboard on
    the forges configured (GitHub, GitLab), then FORGEJO_REPOS."""
    found = [("GitHub", repo, (path,)) for repo, path in CONFIG_PRESETS]
    if GITHUB_TOKEN and GITHUB_OWNER:
        query = f'is:issue is:open in:title "Renovate Dependency Dashboard" user:{GITHUB_OWNER} archived:false'
        dashboards = search(query, github_headers())
        repos = {i["repository_url"].split("/repos/", 1)[1] for i in dashboards if i["title"] == DASHBOARD_TITLE}
        found += [("GitHub", repo, CONFIG_FILES) for repo in sorted(repos)]
    if GITLAB_TOKEN and GITLAB_NAMESPACE:
        dashboards = gitlab_listing(f"issues?state=opened&in=title&search={DASHBOARD_SEARCH}")
        repos = {i["references"]["full"].rsplit("#", 1)[0] for i in dashboards if i["title"] == DASHBOARD_TITLE}
        found += [("GitLab", repo, CONFIG_FILES) for repo in sorted(repos)]
    if FORGEJO_TOKEN:
        found += [("Forgejo", repo, CONFIG_FILES) for repo in FORGEJO_REPOS]
    return found


# The configs read in this run, which the holds, the exceptions and the merged PRs share.
CONFIG_CACHE: dict = {}


def renovate_configs():
    """Every Renovate config of config_repos(), read once a run, as dicts: forge, repo, path, url, config (None
    when it can't be read) and problem (why not)."""
    if "configs" in CONFIG_CACHE:
        return CONFIG_CACHE["configs"]
    out = []
    for forge, repo, paths in config_repos():
        for path in paths:
            read = read_file(forge, repo, path)
            if read is None:
                continue
            text, url = read
            try:
                config = json.loads(text)
            except ValueError:
                config = None
            ok = isinstance(config, dict)
            problem = "" if ok else f"{path} isn't plain JSON (JSON5?), so its rules weren't read"
            found = {"forge": forge, "repo": repo, "path": path, "url": url}
            out.append(found | {"config": config if ok else None, "problem": problem})
            break
        else:
            problem = f"no Renovate config found at {', '.join(paths)} (JSON5 or package.json isn't read)"
            found = {"forge": forge, "repo": repo, "path": "", "url": repo_url(forge, repo)}
            out.append(found | {"config": None, "problem": problem})
    CONFIG_CACHE["configs"] = out
    return out


GATE_UNITS = {
    **dict.fromkeys(("m", "min", "mins", "minute", "minutes"), 1 / 1440),
    **dict.fromkeys(("h", "hr", "hrs", "hour", "hours"), 1 / 24),
    **dict.fromkeys(("d", "day", "days"), 1),
    **dict.fromkeys(("w", "week", "weeks"), 7),
    **dict.fromkeys(("mo", "month", "months"), 30),
    **dict.fromkeys(("y", "year", "years"), 365),
}


def gate_days(value):
    """A minimumReleaseAge ("3 days", "1 minute", "2 weeks") in days; None if unset or not understood."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]+)\s*", value) if isinstance(value, str) else None
    if not m or m[2].lower() not in GATE_UNITS:
        return None
    return float(m[1]) * GATE_UNITS[m[2].lower()]


def days_text(days):
    days = int(days) if days == int(days) else days
    return f"{days} day{'' if days == 1 else 's'}"


def policy_days(update_type, manager="", datasource=None):
    """The age policy of an update, None if it has none. A digest's depends on its manager (GitHub Actions)
    and datasource (AGE_DIGEST_DATASOURCES); with the datasource unknown (None), the image one."""
    if update_type != "digest":
        return AGE_POLICY_DAYS.get(update_type)
    if manager == "github-actions":
        return AGE_ACTIONS_DIGEST_DAYS
    if datasource is None or datasource in AGE_DIGEST_DATASOURCES:
        return AGE_POLICY_DAYS["digest"]
    return None


def glob_regex(pattern):
    """A Renovate (minimatch) glob as a regex: * stays within a path segment, ** crosses them, and **/ or a
    trailing /** may match no segment at all."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("/**", i) and i + 3 == len(pattern):
            out.append("(?:/.*)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out), re.DOTALL)


def pattern_matches(pattern, value):
    """A Renovate match pattern: /regex/flags (searched), or else a glob or exact name (the whole value)."""
    if m := re.fullmatch(r"/(.+)/([a-z]*)", pattern, re.DOTALL):
        return re.search(m[1], value, re.IGNORECASE if "i" in m[2] else 0) is not None
    return glob_regex(pattern).fullmatch(value) is not None


def list_matches(patterns, value):
    """Renovate's list matching: no ! pattern may match, and one positive must (if there is any)."""
    patterns = as_list(patterns)
    if any(pattern_matches(p[1:], value) for p in patterns if p.startswith("!")):
        return False
    positives = [p for p in patterns if not p.startswith("!")]
    return not positives or any(pattern_matches(p, value) for p in positives)


# The rule matchers a merged PR's table can be checked against, with the update fields each reads.
RULE_FIELDS = (
    ("matchDepNames", ("depName",)),
    ("matchPackageNames", ("packageName", "depName")),
    ("matchDatasources", ("datasource",)),
    ("matchManagers", ("manager",)),
    ("matchUpdateTypes", ("updateType",)),
)


def rule_matches(rule, update):
    """Whether a packageRules entry applies to an update by its name, datasource, manager and update type
    matchers. The others (files, current value, JSONata...) are ignored, so a rule with only those matches."""
    for field, names in RULE_FIELDS:
        if field not in rule:
            continue
        values = [update[name] for name in names if update.get(name)]
        if not any(list_matches(rule[field], value) for value in values):
            return False
    return True


def own(*names, urls=()):
    """Whether any of the names is one of your own builds: it matches an OWN_NAMES pattern, or it (or one of
    the urls, which OWN_NAMES never trusts) contains OWN_PATTERN."""
    if any(name and any(pattern_matches(p, name) for p in OWN_NAMES) for name in names):
        return True
    return bool(OWN_PATTERN) and any(OWN_PATTERN in (name or "") for name in (*names, *urls))


def own_rule(rule):
    """A rule for your own builds only: one name matcher whose positive patterns are all own names (Renovate
    ANDs the matchers, so that one limits the whole rule), or every datasource is one of OWN_DATASOURCES. A
    pattern is own if OWN_NAMES matches its text (mbologna/** matches mbologna/**, a loose **/mbologna/** doesn't).
    Source URL matchers count through OWN_PATTERN only."""
    for matcher in MATCHERS:
        names = [p for p in as_list(rule.get(matcher)) if not p.startswith("!")]
        source = matcher.startswith("matchSourceUrl")
        if names and all(own(urls=(name,)) if source else own(name) for name in names):
            return True
    datasources = [d for d in as_list(rule.get("matchDatasources")) if not d.startswith("!")]
    return bool(datasources and OWN_DATASOURCES) and set(datasources) <= OWN_DATASOURCES


def rule_findings(rule):
    """What a rule does to the age policy: (the (type, policy) pairs its minimumReleaseAge is shorter for,
    whether it waives the gate for undated releases).

    Digests count only in a rule that names what it applies to (packages,
    datasources or managers): a rule for every digest is a base that later
    rules refine per datasource, and digests outside the policy's datasources
    have no policy. They may be waived: a rebuild often has no date.
    """
    covered = as_list(rule.get("matchUpdateTypes")) or list(AGE_POLICY_DAYS)
    targeted = any(rule.get(m) for m in MATCHERS + ("matchDatasources", "matchManagers"))
    covered = [t for t in AGE_POLICY_DAYS if t in covered and (t != "digest" or targeted)]
    managers = [m for m in as_list(rule.get("matchManagers")) if not m.startswith("!")]
    actions = bool(managers) and set(managers) == {"github-actions"}
    datasources = {d for d in as_list(rule.get("matchDatasources")) if not d.startswith("!")}
    if datasources and not actions and not datasources & AGE_DIGEST_DATASOURCES:
        covered = [t for t in covered if t != "digest"]
    gate = gate_days(rule.get("minimumReleaseAge"))
    short = []
    if gate is not None:
        for kind in covered:
            policy = policy_days(kind, "github-actions" if actions else "")
            if gate < policy:
                short.append((kind, policy))
    waived = rule.get("minimumReleaseAgeBehaviour") == "timestamp-optional" and any(t != "digest" for t in covered)
    return short, waived


def exception_rules(config):
    """The packageRules entries (and the top level, as a rule without matchers) that shorten or waive the age
    gate: (index or None, rule, short, waived). Disabled rules and your own builds' rules are left out."""
    top = {key: config[key] for key in ("minimumReleaseAge", "minimumReleaseAgeBehaviour") if key in config}
    found = []
    for n, rule in ([(None, top)] if top else []) + list(enumerate(config.get("packageRules", []))):
        if rule.get("enabled") is False or own_rule(rule):
            continue
        short, waived = rule_findings(rule)
        if short or waived:
            found.append((n, rule, short, waived))
    return found


def rule_name(n, rule):
    if n is None:
        return "all packages (top level)"
    names = next((rule[m] for m in MATCHERS + ("matchDatasources", "matchManagers") if rule.get(m)), None)
    return ", ".join(as_list(names)) if names else f"packageRules[{n}]"


def person_asks(rule):
    """What a Renovate config rule, the top level or a top-level object asks of a person, as a list."""
    asks = []
    if rule.get("automerge") is False:
        asks.append("automerge false")
    if MANUAL_REVIEW_LABEL in as_list(rule.get("labels")) + as_list(rule.get("addLabels")):
        asks.append(f"{MANUAL_REVIEW_LABEL} label")
    if rule.get("reviewers"):
        asks.append("reviewers")
    if rule.get("dependencyDashboardApproval"):
        asks.append("dashboard approval")
    return asks


def review_rules(config):
    """The top level, the top-level objects (major, vulnerabilityAlerts, ...) and the packageRules entries of a
    Renovate config that send updates to a person: (name, rule, asks). Disabled rules are left out."""
    found = []
    if asks := person_asks(config):
        found.append(("all packages (top level)", config, asks))
    for key, value in config.items():
        if isinstance(value, dict) and (asks := person_asks(value)):
            found.append((key, value, asks))
    for n, rule in enumerate(config.get("packageRules", [])):
        if rule.get("enabled") is not False and (asks := person_asks(rule)):
            found.append((rule_name(n, rule), rule, asks))
    return found


def accepted(repo, name):
    """Whether the owner keeps the rule named name in repo's config on purpose (ACCEPTED_EXCEPTIONS)."""
    return any((repo, part) in ACCEPTED_EXCEPTIONS for part in name.split(", "))


def exception_entry(forge, repo, group, url, name, title, reason, status, rule):
    """A config exception's entry; an accepted one (ACCEPTED_EXCEPTIONS) says so and is marked."""
    if accepted(repo, name):
        return entry(forge, group, title, url, [reason], f"{status}, accepted", description(rule)) | {"accepted": True}
    return entry(forge, group, title, url, [reason], status, description(rule))


def config_exceptions():
    """Every rule of every Renovate config (renovate_configs) that shortens or waives the age gate
    (AGE_EXCEPTIONS) or sends updates to a person (MANUAL_REVIEW_RULES), and every config that couldn't be
    read."""
    items = []
    for found in renovate_configs():
        forge, url = found["forge"], found["url"]
        group = f"{found['repo']} {found['path']}".strip()
        if found["config"] is None:
            reason = f"{AGE_EXCEPTION}: unread {group}"
            items.append(entry(forge, group, "Renovate config not read", url, [reason], found["problem"]))
            continue
        for name, rule, asks in review_rules(found["config"]) if MANUAL_REVIEW_RULES else []:
            title = f"{name}: {', '.join(asks)}"
            status = "updates wait for a person"
            reason = f"{REVIEW_EXCEPTION}: {title}"
            items.append(exception_entry(forge, found["repo"], group, url, name, title, reason, status, rule))
        for n, rule, short, waived in exception_rules(found["config"]) if AGE_EXCEPTIONS else []:
            name = rule_name(n, rule)
            if short:
                policy = ", ".join(f"{days_text(days)} for {kind}" for kind, days in short)
                title = f"{name}: minimumReleaseAge {rule['minimumReleaseAge']} (policy {policy})"
                status = "age gate below policy"
                reason = f"{AGE_EXCEPTION}: {title}"
                items.append(exception_entry(forge, found["repo"], group, url, name, title, reason, status, rule))
            if waived:
                title = f"{name}: minimumReleaseAgeBehaviour timestamp-optional"
                status = "age gate waived for releases without a date"
                reason = f"{AGE_EXCEPTION}: {title}"
                items.append(exception_entry(forge, found["repo"], group, url, name, title, reason, status, rule))
    return items


# The hidden marker the shared preset puts in each PR table row's Released cell.
MARKER = re.compile(r"<!--\s*ra\s+(?P<fields>.*?)\s*-->")


def table_rows(body):
    """A Renovate PR's update table (the one with Update and Released columns) as dicts by column name."""
    rows, header = [], None
    for line in (body or "").splitlines():
        line = line.strip()
        if not line.startswith("|"):
            if header:
                break
            continue
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip("|"))]
        if header is None:
            if "Update" in cells and "Released" in cells:
                header = cells
        elif not set(line) <= set("|-: "):
            rows.append(dict(zip(header, cells, strict=False)))
    return rows


def row_update(row):
    """A table row as an update: depName, packageName, datasource, manager, source, updateType, released (a
    date or None) and marked (whether the row carries the marker)."""
    released = row.get("Released", "")
    marker = MARKER.search(released)
    fields = dict(f.split("=", 1) for f in marker["fields"].split() if "=" in f) if marker else {}
    package = row.get("Package", "")
    linked = re.match(r"\[([^\]]+)\]", package)
    name = linked[1] if linked else re.sub(r"\s*\(.*$", "", package).strip("` ")
    date = re.search(r"\d{4}-\d{2}-\d{2}", MARKER.sub("", released))
    update = {"depName": name, "updateType": row.get("Update", "").strip(), "marked": bool(marker)}
    update |= {
        key: fields.get(field) or None
        for key, field in (
            ("packageName", "package"),
            ("datasource", "datasource"),
            ("manager", "manager"),
            ("source", "source"),
        )
    }
    return update | {"released": dt.date.fromisoformat(date[0]) if date else None, "package": package}


def row_finding(forge, repo, url, row, merged, rules):
    """The finding for one row of a merged PR's table, None if the update kept the policy.

    merged: the merge date. rules: a function returning the exception rules
    (rule, gate in days or None, waived) that may excuse it, read only when needed.
    """
    update = row_update(row)
    kind = update["updateType"]
    if kind in STRUCTURAL_UPDATES or own(
        update["depName"], update["packageName"], urls=(update["source"], update["package"])
    ):
        return None
    policy = policy_days(kind, update["manager"] or "", update["datasource"] if update["marked"] else None)
    if policy is None:
        return None
    released = update["released"]
    if released is None:
        if kind == "digest":  # a rebuild often has no date, and the policy lets its gate be waived
            return None
        age, status = None, f"merged with no release date; policy {days_text(policy)} ({kind})"
    else:
        age = (merged - released).days  # whole days: never more than the real age's
        if age >= policy:
            return None
        status = f"merged {days_text(age)} after its release; policy {days_text(policy)} ({kind})"
    title = f"{update['depName']} {row.get('Change', '').replace('`', '')}".strip()
    if not update["marked"]:
        note = "The PR text predates the release-age marker, so its config's exceptions weren't checked."
        return entry(forge, repo, title, url, [AGE_UNCHECKED], status, note)
    for rule, gate, waived in rules():
        if not rule_matches(rule, update):
            continue
        if (age is None and waived) or (age is not None and gate is not None and age + 1 > gate):
            return None  # an exception AGE_EXCEPTIONS lists, kept
    return entry(forge, repo, title, url, [f"{MERGED_YOUNG}: {title}"], status)


def merged_prs():
    """The Renovate PRs merged in the last MERGED_AGE_LOOKBACK_DAYS on the forges configured, as (forge,
    repository, URL, merge time, body, label names)."""
    since = NOW - dt.timedelta(days=MERGED_AGE_LOOKBACK_DAYS)
    found = []
    if GITHUB_TOKEN and GITHUB_OWNER:
        query = f"is:pr is:merged author:app/renovate user:{GITHUB_OWNER} merged:>={since.date().isoformat()}"
        for pr in search(query, github_headers()):
            merged = (pr.get("pull_request") or {}).get("merged_at")
            if merged and dt.datetime.fromisoformat(merged) >= since:
                repo = pr["repository_url"].split("/repos/", 1)[1]
                labels = {label["name"] for label in pr.get("labels") or []}
                found.append(("GitHub", repo, pr["html_url"], merged, pr["body"], labels))
    if GITLAB_TOKEN and GITLAB_NAMESPACE:
        stamp = urllib.parse.quote(since.isoformat())
        for mr in gitlab_listing(f"merge_requests?state=merged&updated_after={stamp}"):
            merged = mr.get("merged_at")
            if mr["source_branch"].startswith("renovate/") and merged and dt.datetime.fromisoformat(merged) >= since:
                repo = mr["references"]["full"].rsplit("!", 1)[0]
                found.append(("GitLab", repo, mr["web_url"], merged, mr["description"], set(mr.get("labels") or [])))
    if FORGEJO_TOKEN:
        api, headers = forgejo_api(), {"Authorization": f"token {FORGEJO_TOKEN}"}
        for repo in FORGEJO_REPOS:
            page = 1
            while True:
                url = f"{api}/repos/{repo}/pulls?state=closed&sort=recentupdate&limit=50&page={page}"
                batch = fetch(url, headers, FORGEJO_TIMEOUT)
                for pr in batch:
                    merged = pr.get("merged_at")
                    if pr["head"]["ref"].startswith("renovate/") and merged:
                        if dt.datetime.fromisoformat(merged) >= since:
                            labels = {label["name"] for label in pr.get("labels") or []}
                            found.append(("Forgejo", repo, pr["html_url"], merged, pr["body"], labels))
                # Most recently updated first: a page that is all older than the window ends the read.
                if len(batch) < 50 or all(dt.datetime.fromisoformat(pr["updated_at"]) < since for pr in batch):
                    break
                page += 1
    return found


def merged_age():
    """The rows of recently merged Renovate PRs that didn't wait out the age policy, the exceptions of the
    shared presets and the repository's own config left out (MERGED_AGE), and the PRs labelled
    SECURITY_LABEL: security fixes merged early on purpose."""
    cache = {}

    def rules_for(forge, repo):
        def rules():
            if (forge, repo) not in cache:
                configs = renovate_configs()
                chosen = configs[: len(CONFIG_PRESETS)] + [
                    c for c in configs if (c["forge"], c["repo"]) == (forge, repo)
                ]
                cache[(forge, repo)] = [
                    (rule, gate_days(rule.get("minimumReleaseAge")), waived)
                    for c in chosen
                    if c["config"] is not None
                    for _, rule, _, waived in exception_rules(c["config"])
                ]
            return cache[(forge, repo)]

        return rules

    items = []
    for forge, repo, url, merged_at, body, labels in merged_prs():
        if SECURITY_LABEL in labels:
            continue
        merged = dt.datetime.fromisoformat(merged_at).astimezone(dt.UTC).date()
        for row in table_rows(body):
            if found := row_finding(forge, repo, url, row, merged, rules_for(forge, repo)):
                items.append(found)
    return items


def forges():
    """The configured forges as (name, reader, what it reads); exits on a half-configured one."""
    found = []
    for name, reader, token, needed in (
        ("GitHub", github, GITHUB_TOKEN, {"GITHUB_OWNER": GITHUB_OWNER}),
        ("GitLab", gitlab, GITLAB_TOKEN, {"GITLAB_NAMESPACE": GITLAB_NAMESPACE}),
        ("Forgejo", forgejo, FORGEJO_TOKEN, {"FORGEJO_URL": FORGEJO_URL, "FORGEJO_REPOS": FORGEJO_REPOS}),
    ):
        if token:
            missing = [var for var, value in needed.items() if not value]
            if missing:
                sys.exit(f"{name}'s token is set but {' and '.join(missing)} is not.")
            found.append((name, reader, "PRs"))
    if not found:
        sys.exit("NEEDS_YOU needs GITHUB_TOKEN, GITLAB_TOKEN or FORGEJO_TOKEN.")
    return found


def checks():
    """The checks switched on, as (name, reader, what it reads); exits on one that lacks what it needs."""
    found = []
    if GITLAB_USAGE:
        if not GITLAB_TOKEN:
            sys.exit("GITLAB_USAGE needs GITLAB_TOKEN and GITLAB_NAMESPACE.")
        found.append(("GitLab usage", gitlab_usage, "entries"))
    if GITHUB_USAGE:
        if not (GITHUB_TOKEN and GITHUB_OWNER):
            sys.exit("GITHUB_USAGE needs GITHUB_TOKEN and GITHUB_OWNER.")
        found.append(("GitHub usage", github_usage, "entries"))
    if TOKEN_EXPIRY:
        if not (GITHUB_TOKEN or GITLAB_TOKEN):
            sys.exit("TOKEN_EXPIRY needs GITHUB_TOKEN or GITLAB_TOKEN.")
        if GITHUB_TOKEN:
            found.append(("GitHub token", github_token_expiry, "entries"))
        if GITLAB_TOKEN:
            found.append(("GitLab token", gitlab_token_expiry, "entries"))
    if DISABLED_WORKFLOWS:
        if not GITHUB_TOKEN:
            sys.exit("DISABLED_WORKFLOWS needs GITHUB_TOKEN and GITHUB_OWNER.")
        found.append(("GitHub workflows", disabled_workflows, "entries"))
    if VERSION_HOLDS:
        if HOLDS_FORGE not in FORGE_NAMES:
            sys.exit("HOLDS_FORGE is github, gitlab or forgejo.")
        token = {"github": GITHUB_TOKEN, "gitlab": GITLAB_TOKEN, "forgejo": FORGEJO_TOKEN}[HOLDS_FORGE]
        if HOLDS_REPO and not token:
            sys.exit(f"HOLDS_REPO needs {HOLDS_FORGE.upper()}_TOKEN.")
        found.append((HOLDS, version_holds, "holds"))
    if CONFIG_PRESETS and not GITHUB_TOKEN and (VERSION_HOLDS or AGE_EXCEPTIONS or MANUAL_REVIEW_RULES or MERGED_AGE):
        sys.exit("CONFIG_PRESETS are read from GitHub: they need GITHUB_TOKEN.")
    if AGE_EXCEPTIONS or MANUAL_REVIEW_RULES:
        found.append((EXCEPTIONS, config_exceptions, "exceptions"))
    if MERGED_AGE:
        found.append(("Merged release ages", merged_age, "entries"))
    return found


def keys(entry):
    return [f"{entry['url']} {reason}" for reason in entry["reasons"]]


def status(entry):
    """The entry's reasons and age, as listed."""
    if "status" in entry:  # not a PR: an extra check's finding
        return entry["status"]
    if "updated" in entry:  # a stale dashboard
        days = days_since(entry["updated"])
        return f"Renovate hasn't visited in {days} days (updates awaiting schedule)"
    days = days_since(entry["created"])
    return f"{'; '.join(entry['reasons'])}, open {days} day{'' if days == 1 else 's'}"


def problem_text(title):
    """A dashboard problem without Renovate's "⚠️ WARN:" and "See debug logs for more information"."""
    return PROBLEM_SUFFIX.sub("", PROBLEM_PREFIX.sub("", title)).strip()


def render(items, new):
    """The entries grouped by repository; a dashboard problem that several
    repositories share is one block naming them (2026-12-12: the same
    releaseTimestamp warning on 20 dashboards filled two messages)."""
    shared = {}
    for e in items:
        if e.get("status") == DASHBOARD_STATUS:
            shared.setdefault(problem_text(e["title"]), []).append(e)
    shared = {text: es for text, es in shared.items() if len(es) > 1}
    grouped = {id(e) for es in shared.values() for e in es}
    lines, group = [], None
    for entry in sorted(
        (e for e in items if id(e) not in grouped), key=lambda e: (e["forge"], e["repo"], e["created"])
    ):
        if (entry["forge"], entry["repo"]) != group:
            group = entry["forge"], entry["repo"]
            lines += [""] if lines else []
            lines.append(f"{entry['forge']} {entry['repo']}")
        flag = " (new)" if new & set(keys(entry)) else ""
        title = problem_text(entry["title"]) if entry.get("status") == DASHBOARD_STATUS else entry["title"]
        lines.append(f"- {title}")
        lines.append(f"  {status(entry)}{flag}")
        if entry["note"]:
            lines.append(f"  {entry['note']}")
        lines.append(f"  {entry['url']}")
    for text, es in sorted(shared.items()):
        lines += [""] if lines else []
        flag = " (new)" if any(new & set(keys(e)) for e in es) else ""
        lines.append(f"Dependency Dashboards of {len(es)} repositories{flag}")
        lines.append(f"- {text}")
        by_forge = {}
        for e in sorted(es, key=lambda e: (e["forge"], e["repo"])):
            by_forge.setdefault(e["forge"], []).append(e["repo"].split("/", 1)[-1])
        for forge, repos in by_forge.items():
            lines.append(f"  {forge}: {', '.join(repos)}")
    return "\n".join(lines)


def informational(entry):
    """Whether the entry waits for you without being a problem: only manual review or a PR that isn't Renovate's."""
    return bool(entry["reasons"]) and set(entry["reasons"]) <= INFO_REASONS


def pr_number(entry):
    """The PR or MR number in the entry's URL, None for an entry that isn't a PR."""
    match = re.search(r"/(?:pull|pulls|merge_requests)/(\d+)$", entry["url"])
    return match.group(1) if match and "status" not in entry and "updated" not in entry else None


def review_requests(entries):
    """Ask REVIEWER to review each PR listed as a problem; return a note for each the forge refused."""
    notes = []
    for entry in entries:
        number = pr_number(entry)
        if number is None:
            continue
        try:
            if entry["forge"] == "GitHub":
                body = json.dumps({"reviewers": [REVIEWER]}).encode()
                url = f"{GITHUB_API}/repos/{entry['repo']}/pulls/{number}/requested_reviewers"
                fetch(url, github_headers() | {"Content-Type": "application/json"}, data=body)
            elif entry["forge"] == "GitLab":
                api, headers = gitlab_api(), gitlab_headers() | {"Content-Type": "application/json"}
                users = fetch(f"{api}/users?username={urllib.parse.quote(REVIEWER)}", headers)
                if not users:
                    raise ValueError(f"no GitLab user {REVIEWER}")
                project = urllib.parse.quote(entry["repo"], safe="")
                mr = fetch(f"{api}/projects/{project}/merge_requests/{number}", headers)
                ids = sorted({user["id"] for user in mr.get("reviewers", [])} | {users[0]["id"]})
                body = json.dumps({"reviewer_ids": ids}).encode()
                fetch(f"{api}/projects/{project}/merge_requests/{number}", headers, data=body, method="PUT")
            else:
                body = json.dumps({"reviewers": [REVIEWER]}).encode()
                url = f"{forgejo_api()}/repos/{entry['repo']}/pulls/{number}/requested_reviewers"
                headers = {"Authorization": f"token {FORGEJO_TOKEN}", "Content-Type": "application/json"}
                fetch(url, headers, FORGEJO_TIMEOUT, data=body)
        except (OSError, ValueError) as e:
            notes.append(f"Could not ask {REVIEWER} to review {entry['url']} ({e}).")
    return notes


def request_rebases(prs, requested):
    """Tick Renovate's rebase checkbox on each PR due a rebase that was never asked for one.

    prs: the readers' "_pr" records. requested: {URL: date asked}, to which the PRs asked now are added.
    Returns the URLs asked now and a note for each PR the forge refused. A PR whose body has no unticked
    checkbox (ticked already, or none) is left alone.
    """
    asked, notes = set(), []
    for pr in prs:
        if not pr["due"] or pr["url"] in requested or REBASE_BOX not in pr["body"]:
            continue
        body = pr["body"].replace(REBASE_BOX, REBASE_TICKED, 1)
        json_type = {"Content-Type": "application/json"}
        try:
            if pr["forge"] == "GitHub":
                url = f"{GITHUB_API}/repos/{pr['repo']}/pulls/{pr['number']}"
                fetch(url, github_headers() | json_type, data=json.dumps({"body": body}).encode(), method="PATCH")
            elif pr["forge"] == "GitLab":
                project = urllib.parse.quote(pr["repo"], safe="")
                url = f"{gitlab_api()}/projects/{project}/merge_requests/{pr['number']}"
                data = json.dumps({"description": body}).encode()
                fetch(url, gitlab_headers() | json_type, data=data, method="PUT")
            else:
                url = f"{forgejo_api()}/repos/{pr['repo']}/pulls/{pr['number']}"
                headers = {"Authorization": f"token {FORGEJO_TOKEN}"} | json_type
                fetch(url, headers, FORGEJO_TIMEOUT, data=json.dumps({"body": body}).encode(), method="PATCH")
        except (OSError, ValueError) as e:
            notes.append(f"Could not ask Renovate to rebase {pr['url']} ({e}).")
            continue
        requested[pr["url"]] = NOW.date().isoformat()
        asked.add(pr["url"])
    return asked, notes


def hold(entries, asked):
    """The entries without the reasons of the PRs whose rebase was asked for in this run: Renovate is about to
    replace their heads, so their CI and merge state say nothing yet. Manual review stays."""
    out = []
    for entry in entries:
        if entry["url"] in asked:
            entry = entry | {"reasons": [reason for reason in entry["reasons"] if reason == MANUAL_REVIEW]}
        if entry["reasons"]:
            out.append(entry)
    return out


def due_every_fourth_monday(state, name):
    """Whether a list kept under name in the state goes out today: every fourth Monday, on the first run after
    it's on, and on the run after one that failed to deliver it."""
    last = state.get(f"{name}_last_sent")
    if last is None or state.get(f"{name}_pending"):
        return True
    return NOW.weekday() == 0 and (NOW.date() - dt.date.fromisoformat(last)).days >= HOLDS_EVERY_DAYS


def holds_due(state):
    """Whether the version holds go out today (due_every_fourth_monday)."""
    return due_every_fourth_monday(state, "holds")


def first_seen(state, kind, name, keys):
    """When each of keys was first seen, from state[kind][name], which then holds only these keys.

    A key that leaves the dashboard leaves the state too, so one that comes
    back starts again from its new sighting.
    """
    seen = state.setdefault(kind, {})
    before = seen.get(name, {})
    now_seen = {key: before.get(key, NOW.isoformat()) for key in keys}
    if now_seen or name in seen:
        seen[name] = now_seen
    return now_seen


def held_long(name, found, state):
    """found, with each held update (a pending_entries candidate) kept only once it has waited PENDING_DAYS,
    and each failed lookup (problem_entries) once the dashboard has shown it for DASHBOARD_WARNING_HOURS.

    Their first sightings are kept per forge in state["pending_seen"] and
    state["lookup_seen"].
    """
    pending = first_seen(state, "pending_seen", name, [e["_pending"] for e in found if "_pending" in e])
    lookups = first_seen(state, "lookup_seen", name, [e["_lookup"] for e in found if "_lookup" in e])
    out = []
    for entry in found:
        key, lookup = entry.pop("_pending", None), entry.pop("_lookup", None)
        if key is not None:
            days = days_since(pending[key])
            if days >= PENDING_DAYS:
                out.append(entry | {"status": f"pending {days} days on the dashboard (no release date, or stuck)"})
        elif lookup is not None:
            if hours_since(lookups[lookup]) >= DASHBOARD_WARNING_HOURS:
                out.append(entry)
        else:
            out.append(entry)
    return out


def run():
    """Check the forges and send the list if needed; return what failed, for the exit status."""
    readers = forges() + checks()
    CONFIG_CACHE.clear()
    try:
        with open(STATE) as f:
            state = json.load(f)
    except FileNotFoundError, json.JSONDecodeError:
        state = {}
    previous = state.get("items", {})
    read, errors, prs, all_read = {}, [], [], True
    for name, reader, what in readers:
        try:
            found = [entry for entry in reader() if entry]
        except (OSError, ValueError) as e:
            # Keep the last good read, so a forge that is down for a day
            # neither drops its PRs from the list nor brings them back as new.
            errors.append(f"{name} could not be read ({e}); its {what} are as of the last check.")
            read[name] = previous.get(name, [])
            all_read = all_read and what != "PRs"
            continue
        prs += [entry.pop("_pr") for entry in found if "_pr" in entry]
        found = held_long(name, found, state)
        read[name] = [entry for entry in found if entry["reasons"]]
    rebase_notes = []
    if REBASE_RED_PR_HOURS > 0:
        requested = state.get("rebase_requested", {})
        asked, rebase_notes = request_rebases(prs, requested)
        rebase_notes = [f"Asked Renovate to rebase {url}; not listed this run." for url in sorted(asked)] + rebase_notes
        read = {name: hold(entries, asked) for name, entries in read.items()}
        # A PR is asked once ever; its URL goes once it is no longer open. A
        # forge that couldn't be read says nothing of its PRs, so then none goes.
        if all_read:
            open_urls = {pr["url"] for pr in prs}
            requested = {url: day for url, day in requested.items() if url in open_urls}
        state["rebase_requested"] = requested
    items = [entry for name, entries in read.items() if name not in (HOLDS, EXCEPTIONS) for entry in entries]
    # The holds are no news on their own: they never count as new, and are
    # listed only on the days they are due.
    holds = read.get(HOLDS, [])
    holds_today = bool(holds) and holds_due(state)
    # The config exceptions are problems, but lasting ones: listed (all of
    # them) when one is new, and otherwise every fourth Monday like the holds.
    exceptions = read.get(EXCEPTIONS, [])
    exception_keys = {key for entry in exceptions for key in keys(entry)}
    new_exceptions = exception_keys - set(state.get("exceptions_sent", []))
    exceptions_today = bool(exceptions) and (bool(new_exceptions) or due_every_fourth_monday(state, "exceptions"))
    due_exceptions = exceptions if exceptions_today else []
    # The accepted ones go with the silent message when there is one.
    due_accepted = [e for e in due_exceptions if e.get("accepted")] if INFO_URL else []
    due_problems = [e for e in due_exceptions if e not in due_accepted]

    current = {key for entry in items for key in keys(entry)}
    sent_before = set(state.get("sent", []))
    new = current - sent_before
    today = NOW.date().isoformat()
    reminder = NOW.weekday() == 0 and state.get("last_sent") != today
    sent, delivered = sent_before & current, True
    due_holds = holds if holds_today else []
    if INFO_URL:
        problems = [entry for entry in items if not informational(entry)]
        messages = [
            (problems + due_problems, problems, "need you", False),
            (
                [e for e in items if informational(e)] + due_holds + due_accepted,
                [e for e in items if informational(e)],
                "wait for you",
                True,
            ),
        ]
    else:
        messages = [(items + due_holds + due_exceptions, items, "need you", False)]
    problems_new = [e for e in items if not informational(e) and new & set(keys(e))]
    reviewer_notes = review_requests(problems_new) if REVIEWER else []
    any_sent, exception_sends, exceptions_sent = False, [], set()
    for listed, part, phrase, silent in messages:
        part_keys = {key for entry in part for key in keys(entry)}
        holds_here = bool(holds_today) and any(entry in holds for entry in listed)
        exceptions_here = bool(due_exceptions) and any(entry in due_exceptions for entry in listed)
        if not ((part and (new & part_keys or reminder)) or holds_here or exceptions_here):
            continue
        what = "PR(s)" if all("updated" not in e and "status" not in e for e in listed) else "item(s)"
        fresh = sum(1 for entry in part if new & set(keys(entry)))
        if exceptions_here:
            fresh += sum(1 for entry in listed if entry in due_exceptions and new_exceptions & set(keys(entry)))
        if fresh:
            why = f", {fresh} new"
        elif reminder and part:
            why = " (Monday reminder)"
        elif exceptions_here and not holds_here:
            why = " (config exception reminder)"
        else:
            why = " (version hold reminder)"
        title = f"Renovate: {len(listed)} {what} {phrase}{why}"
        # The full list on the Monday reminder; otherwise what is new (and the
        # holds and exceptions due today) in full, the rest as a count.
        shown = listed
        if not reminder:
            due = due_holds + due_exceptions
            shown = [e for e in listed if new & set(keys(e)) or new_exceptions & set(keys(e)) or e in due]
        body = render(shown, new | new_exceptions)
        if older := len(listed) - len(shown):
            body += (
                f"\n\n{older} older {'entry' if older == 1 else 'entries'} still open: the full list comes on Monday."
            )
        if not silent:
            body += "".join(f"\n\n{error}" for error in errors)
            ok = report.send(notify, APPRISE_URL, title, body, "info")
        else:
            ok = report.post_silent(INFO_URL, title, body)
        if ok:
            sent |= part_keys
            any_sent = True
        delivered = delivered and ok
        if holds_here:
            state["holds_pending"] = not ok
            if ok:
                state["holds_last_sent"] = today
        if exceptions_here:
            exception_sends.append(ok)
            if ok:
                exceptions_sent |= {key for e in listed if e in due_exceptions for key in keys(e)}
    # The exceptions may be split over both messages: both delivered, or all of
    # them again next run.
    if exception_sends:
        state["exceptions_pending"] = not all(exception_sends)
        if all(exception_sends):
            state["exceptions_last_sent"] = today
    if any_sent and delivered:
        sent = current
    # A rule that is gone leaves the sent keys, so it counts as new if it comes back.
    state["exceptions_sent"] = sorted((set(state.get("exceptions_sent", [])) | exceptions_sent) & exception_keys)
    if any_sent:
        state["last_sent"] = today
    holds_found = (f"Version hold: {e['title']}" for e in holds)
    exceptions_found = (
        f"Config exception{' (accepted)' if e.get('accepted') else ''}: {e['repo']}: {e['title']}" for e in exceptions
    )
    urls = (e["url"] for e in items)
    print(
        f"{len(items)} {'PR(s)' if all('updated' not in e and 'status' not in e for e in items) else 'item(s)'} "
        f"need you, {len(new)} new reason(s)",
        *urls,
        *holds_found,
        *exceptions_found,
        *errors,
        *reviewer_notes,
        *rebase_notes,
        sep="\n",
    )

    state.update(items=read, sent=sorted(sent))
    with open(STATE + ".tmp", "w") as f:
        json.dump(state, f, indent=1)
    os.replace(STATE + ".tmp", STATE)
    failures = errors[:]
    if not delivered:
        failures.append("Apprise did not accept the needs-you message; it is retried next run.")
    return failures
