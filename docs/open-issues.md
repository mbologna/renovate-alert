# Open issues reminder

With `OPEN_ISSUES=on` the first run on a Monday sends one Apprise message, type
`info`, to `OPEN_ISSUES_URL` (default `APPRISE_URL`) listing every open issue on
the forges the needs-you check reads, so none is forgotten. The code is in
`src/renovate_alert/open_issues.py`.

## Forges

The forge settings and tokens are the needs-you check's
([needs-you.md](needs-you.md#forges)); a forge is read when its token and what it
needs are set, and `OPEN_ISSUES` with none stops the run with `OPEN_ISSUES needs
a forge: ...`. It runs whatever `NEEDS_YOU` is set to.

- GitHub: the search `is:issue is:open user:<GITHUB_OWNER> archived:false`,
  private repositories included.
- GitLab: the open issues of the group `GITLAB_NAMESPACE`, subgroups included;
  for a user namespace, of each of its unarchived projects.
- Forgejo or Gitea: the open issues, not pull requests, of each of
  `FORGEJO_REPOS`.

An issue titled exactly `DASHBOARD_TITLE`, Renovate's Dependency Dashboard, is
left out. The tokens need issue read access: Issues (GitHub fine-grained),
`read_api` (GitLab), `read:issue` (Forgejo).

## The message

The title is `Open issues: <N> in <M> repositories (weekly reminder)`. Issues are
grouped by forge and repository, oldest first, each with its number, title, age
in days and URL. No open issue: nothing is sent.

It is a message of its own also with `REPORT=on`: an open issue is no failure,
so it stays out of the report's list of what went bad.

## When

The first run on a Monday, once; the first run after `OPEN_ISSUES` is switched
on, whatever the day; and the run after one whose message Apprise didn't accept
or that couldn't read a forge (the error is added to the message, and the run
exits non-zero). `STATE_DIR/OPEN_ISSUES_STATE_FILE` (default
`open-issues-state.json`) keeps the date it was last sent.
