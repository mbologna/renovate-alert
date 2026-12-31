# PRs that need you

With `NEEDS_YOU=on` each run also reads the open Renovate PRs on up to three
forges and sends one more Apprise message listing those that need a person.
With `OPEN_PR_DAYS` it lists the other open PRs too, once they are that old.
`NEEDS_YOU=only` runs this check alone, without the run log checks;
`APPRISE_URL` is still required. The code is in `src/renovate_alert/needs_you.py`;
the optional checks that add to the same message are in [upkeep.md](upkeep.md).

## Forges

Each forge is checked only if its token is set. A token without the variables
its forge needs stops the run with, for example, `GitHub's token is set but
GITHUB_OWNER is not.`; `NEEDS_YOU` with no token at all stops it with `NEEDS_YOU
needs GITHUB_TOKEN, GITLAB_TOKEN or FORGEJO_TOKEN.`

- GitHub: the search `is:pr is:open author:app/renovate user:<GITHUB_OWNER>`,
  which finds the PRs of the Mend Renovate app in every repository the token
  can read, private ones included.
- GitLab: the open MRs of the group `GITLAB_NAMESPACE`, subgroups included, in
  one listing. A user namespace has no such listing (HTTP 404), so its
  non-archived projects are read one by one. Only MRs from `renovate/` branches
  count, whoever authored them.
- Forgejo or Gitea: the open PRs of each repository in `FORGEJO_REPOS`; only
  PRs from `renovate/` branches count.

`GITLAB_URL` and `FORGEJO_URL` may end in `/api/v4` or `/api/v1`; the suffix is
removed. Draft PRs never count.

## Which PRs need you

A Renovate PR is listed for one or both of the first two reasons, or for the
third alone.

It waits for a manual review when it has the `MANUAL_REVIEW_LABEL` label or
lacks `AUTOMERGE_LABEL`. If its body has a line starting with "Why this waits
for you" (case aside, after any emoji and bold markup), that line is quoted
under it.

Its CI failed when a check on its head commit failed:

- GitHub: a check run concluded `failure`, `timed_out` or `startup_failure`, or
  a commit status is `failure` or `error`. `cancelled` is ignored, since a newer
  run of the same workflow cancels the older one. A fine-grained token can't
  read check runs (HTTP 403, or 404 on a private repository); the check then
  reads the head commit's GitHub Actions workflow runs, counting the same
  conclusions and `action_required` (a run waiting for approval reports no
  check), and names the workflows.
- GitLab: the head pipeline failed. The failed jobs that aren't allowed to fail
  are named, or the pipeline if every failed job was allowed to.
- Forgejo: the combined commit status is `failure` or `error`. The failing
  contexts are named, or `combined status` if none is.

Pending or running CI doesn't count, and neither does CI that has been red for
less than `RED_PR_HOURS` (default 24, `0`: at once): Renovate's own rebases and
re-runs clear many failures first. The time counts from the earliest failure on
the head commit: a GitHub check run's `completed_at` (a workflow run's
`updated_at`, a commit status's `updated_at`), a GitLab failed job's
`finished_at` (the pipeline's `updated_at`), a Forgejo status's `updated_at`,
or the PR's creation where the forge gives no time. A new commit on the branch
starts the count again.

Its automerge didn't happen when, on GitHub or GitLab, it has
`AUTOMERGE_LABEL`, isn't listed for either reason above, has no red check (even
one younger than `RED_PR_HOURS`), and has been open
`STUCK_AUTOMERGE_DAYS` (default 8, `0`: off). Something keeps it from merging
that no failed check shows: a required check that never reports, a merge
conflict, a branch rule. The forge's merge state is quoted under it (GitHub's
`mergeable_state`, such as `blocked` or `dirty`; GitLab's
`detailed_merge_status`, such as `conflict` or `ci_still_running`). Renovate
creates a branch only once its updates have passed their age gate, so the days
count from a PR that could merge. On Forgejo the run log check reports these
for the dashboard's repository (`OPEN_AUTOMERGE_DAYS`, in [checks.md](checks.md)).

Its automerge is off because a matching PR was merged before: Renovate wrote
"Automerge: Disabled because a matching PR was automerged previously" into its
text. Renovate's merged-PR guard found a merged PR with the same branch and
title (one merged by hand counts too) and won't automerge the update again, so
the PR waits for a person whatever its age. It is listed at once, on every
forge, as "automerge off: the same update was merged before", in place of the
automerge that didn't happen, with what to do: merge it by hand, which
completes the earlier merge. Neither a rebase nor a new title brings automerge
back, so it gets no rebase request. It happens when a manager or a match is
added while the update's PR is open and that PR merges before Renovate rebases
it: the newly matched file is left at the old version, and the next run
proposes the same update for it (rancher-platform #161 after #133, 2026-12).
Renovate's `recreateWhen: always` would skip the guard, but it would also
re-merge an update that was reverted, with no review, so the guard stays.

## Problems and the rest

By default every entry goes into the one message. With `NEEDS_YOU_INFO_URL` set,
the entries that wait for you without being a problem go there instead, as a
silent message of their own (Apprise's tag `info`, like the report's good half):
a PR held only for manual review, a PR that isn't Renovate's, and the version
holds. `APPRISE_URL` then gets the problems only: red CI, an automerge that
didn't happen, a repository Renovate stopped visiting, and the upkeep checks.
Each message follows the new-or-Monday rule by itself.

With `NEEDS_YOU_REVIEWER` set to a login, each PR that newly appears as a
problem gets that login as a reviewer: on GitHub through `requested_reviewers`
(the token needs pull requests write), on GitLab added to the MR's
`reviewer_ids` (the user is looked up by name), on Forgejo through
`requested_reviewers`. A forge that refuses (a read-only token, the PR's own
author) is noted in the job log; the run doesn't fail for it.

## A rebase before the alert

Many red Renovate PRs need nothing but a rebase: a branch behind a main that
already has the fix, or a lock file that caught a release before its wheels
were out (uv's `exclude-newer`). With `REBASE_RED_PR_HOURS` above 0 (default 0:
off), renovate-alert ticks Renovate's rebase checkbox for you, on GitHub,
GitLab and Forgejo, on a Renovate PR whose head commit has been red that many
hours (counted as for `RED_PR_HOURS`), and on an automerge PR listed because it
didn't merge that has a merge conflict (GitHub's merge state `dirty`, GitLab's
`conflict`). A green PR that the forge can merge is listed but never rebased:
what holds it is Renovate's automerge schedule or a branch rule, which a rebase
doesn't change, and the force-push would only cost a CI run. It edits the PR
body (an MR's description on GitLab), replacing the first
`- [ ] <!-- rebase-check -->` with `- [x] <!-- rebase-check -->`, and Renovate
rebases the branch on its next visit. A PR whose body has no unticked
checkbox, ticked already or without one, is left alone.

Each PR is asked once, ever: `rebase_requested` in the state file keeps the
URLs asked and the day, and a URL goes once its PR is no longer open (not on a
run that couldn't read one of the forges). A PR still red after its rebase is
listed as usual: the new head's CI starts the `RED_PR_HOURS` count again.

A PR asked in this run stays off this run's list, as Renovate is about to
replace its head, and the job log says `Asked Renovate to rebase <URL>; not
listed this run.` A PR also held for manual review stays listed for that. Set
`REBASE_RED_PR_HOURS` below `RED_PR_HOURS` to try the rebase before the PR is
ever listed. A forge that refuses the edit is noted in the job log, and the PR
is listed as usual and asked again on the next run; the run doesn't fail for it.

## PRs that aren't Renovate's

With `OPEN_PR_DAYS` above 0 (default 0: off), every other open PR is listed
once it has been open that many days, whoever opened it: a person, an agent or
another bot. On GitHub they come from the search `is:pr is:open
-author:app/renovate user:<GITHUB_OWNER>`; on GitLab and Forgejo they are the
MRs and PRs whose branch doesn't start with `renovate/`. Drafts never count.
The entry says who opened it and, where the forge says, its merge state
(Forgejo's only when it can't merge: `conflict`).

## Repositories Renovate stopped visiting

On GitHub a repository is listed too when its Dependency Dashboard (an open
issue titled exactly `DASHBOARD_TITLE`) has an `## Awaiting Schedule` section
and hasn't changed in `DASHBOARD_STALE_DAYS`. The dashboards come from a second
search, `is:issue is:open in:title "Renovate Dependency Dashboard"
user:<GITHUB_OWNER>`.

The hosted Renovate app visits quiet repositories irregularly. A visit in the
schedule window opens the updates awaiting it, which changes the dashboard, so
one that still lists them after 8 days means a whole weekly window passed with
no visit. A quiet repository with nothing awaiting rightly stays unchanged for
months, and is not listed. The default suits schedules that come round at least
weekly; raise `DASHBOARD_STALE_DAYS` for longer ones, or set it to `0` to turn
this off. The entry links the dashboard and says how many days it has been.

## Dashboard problems

On GitHub and GitLab, every Repository Problem on a Dependency Dashboard (an
open issue titled exactly `DASHBOARD_TITLE`) is an entry of its own: each
` - ` line under `## Repository Problems`, and each warning block of a failed
lookup (`> [!WARNING]`, or `> ⚠️ **Warning**` on GitLab), minus the harmless lines in `HARMLESS_PROBLEMS`. On GitHub the
dashboards come from the same search as the stale ones; on GitLab from each
project's issues (`in=title&search=Dependency Dashboard`), or the group's. The
key holds the problem, so one appearing or clearing never re-sends the others.
Forgejo's dashboard is the run log check's (`FORGE_API`).

An update in a GitHub or GitLab dashboard's `## Pending Status Checks` is an entry too, once
it has been there `PENDING_DAYS` (default 35, longer than the longest age gate): held for
lack of a release date, or stuck. Renovate opens no PR for an update whose source has no
date, and the hosted app leaves no run logs, so this is the only place it shows. The first
sighting of each is kept per forge in the state file (`pending_seen`); one that leaves the
dashboard leaves the state.

## The message

Entries are grouped by forge and repository. Each has its title, a status line
(the reasons and the age in days, marked `(new)` when new), the quoted note if
any, and the URL. The title is `Renovate: <N> PR(s) need you, <M> new`, ending
in `(Monday reminder)` or `(version hold reminder)` when nothing is new; it
says `item(s)` when the list holds more than PRs. Apprise type is `info`.

The message is sent when something new appears: a PR, or a new reason for one
already listed (its CI going red, say). A PR that merely stays open is not
repeated, nor is a dashboard that goes another day without a visit. One that
goes away (merged, CI fixed, visited) sends nothing; if it comes back, it is
new again. The first run on a Monday sends the full list as a reminder, if it
isn't empty.

`STATE_DIR/NEEDS_YOU_STATE_FILE` (default `needs-you-state.json`) keeps what
was last sent, keyed by URL and reason, and the last good read of each forge.

## Failures

Each call is retried once, after 5 seconds, on a timeout, a network error or an
HTTP 5xx. Calls time out after 30 seconds, Forgejo calls after 120, as
Codeberg's PR list can take 30. A forge that still can't be read keeps the
entries of its last good read, so a day of 504s neither drops its PRs nor makes
them new; the error is added to the message, if one goes out, and the run
exits non-zero.

A message that Apprise doesn't accept leaves the sent keys as they were, so the
next run sends it again, and the run exits non-zero with `Apprise did not
accept the needs-you message; it is retried next run.`

## Tokens

All read-only, unless `NEEDS_YOU_REVIEWER` or `REBASE_RED_PR_HOURS` is set:

- GitHub: a fine-grained token for the owner's repositories, private ones
  included, with Pull requests, Issues, Contents, Commit statuses and Actions
  set to read. A classic token works too: one with no scopes for public
  repositories only, with the `repo` scope for private ones. The search returns
  the private repositories the token can read. `GITHUB_USAGE` also needs the
  owner's token to read billing: the account permission Plan set to read
  (fine-grained) or the `user` scope (classic).
- GitLab: a personal, group or project access token with `read_api`.
  `GITLAB_USAGE` also needs the token's user to own the namespace.
- Forgejo: a token with `read:repository` and `read:issue`.

`NEEDS_YOU_REVIEWER` and `REBASE_RED_PR_HOURS` write to the PRs. On GitHub
that takes Pull requests set to read and write on the repositories (a
fine-grained token gets no write access to public repositories by default, so
list them) or a classic token with the `repo` scope (`public_repo` for public
repositories only); on GitLab the `api` scope; on Forgejo `write:repository`.

## Example

A Kubernetes CronJob's environment, with the run log checks and every upkeep
check:

```yaml
env:
  - name: NEEDS_YOU
    value: "on"
  - name: AUTOMERGE_LABEL
    value: automerge
  - name: GITHUB_OWNER
    value: owner
  - name: GITLAB_NAMESPACE
    value: owner
  - name: FORGEJO_URL
    value: https://forgejo.example.org
  - name: FORGEJO_REPOS
    value: owner/infra
  - name: GITLAB_USAGE
    value: "on"
  - name: GITHUB_USAGE
    value: "on"
  - name: TOKEN_EXPIRY
    value: "on"
  - name: DISABLED_WORKFLOWS
    value: "on"
  - name: VERSION_HOLDS
    value: "on"
  - name: MERGED_AGE
    value: "on"
  - name: AGE_EXCEPTIONS
    value: "on"
  - name: CONFIG_PRESETS
    value: owner/.github:renovate-config.json
  - name: OWN_NAMES
    value: owner/**,ghcr.io/owner/**
  - name: GITHUB_TOKEN
    valueFrom:
      secretKeyRef: {name: renovate-alert, key: GITHUB_TOKEN}
  - name: GITLAB_TOKEN
    valueFrom:
      secretKeyRef: {name: renovate-alert, key: GITLAB_TOKEN}
  - name: FORGEJO_TOKEN
    valueFrom:
      secretKeyRef: {name: renovate-alert, key: FORGEJO_TOKEN}
```
